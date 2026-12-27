#!/usr/bin/env python3
"""Split GoReleaser builds across runners without requiring GoReleaser Pro."""
import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import uuid
from datetime import datetime, timezone

import yaml

FULL_CONFIG = Path('.goreleaser.yaml')
SIMPLE_CONFIG = Path('.goreleaser.simple.yaml')
VERSION_FILE = Path('backend/cmd/server/VERSION')
VERSION_RE = re.compile(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?')
VERSION_TEST_IMAGE = 'redis:8.10.2-alpine@sha256:3811787313eba226a2ef38658c6ccb91cd5e110edc89c37767de373120a0e5a0'


def config(simple=False, *, captured_directory=None):
    path = SIMPLE_CONFIG if simple else FULL_CONFIG
    if captured_directory is not None:
        path = captured_directory / path.name.removeprefix('.')
    return yaml.safe_load(path.read_text())


def targets(simple=False):
    build = config()['builds'][0]
    result = []
    for goos, goarch in itertools.product(build['goos'], build['goarch']):
        item = {'goos': goos, 'goarch': goarch}
        if any(all(item.get(k) == v for k, v in rule.items()) for rule in build.get('ignore', [])):
            continue
        if not simple or item == {'goos': 'linux', 'goarch': 'amd64'}:
            result.append(item)
    if not result:
        raise ValueError('empty release target matrix')
    return result


def archive_name(version, target):
    if not VERSION_RE.fullmatch(version) or target not in targets():
        raise ValueError('invalid release version or target')
    suffix = 'zip' if target['goos'] == 'windows' else 'tar.gz'
    return f"sub2api_{version}_{target['goos']}_{target['goarch']}.{suffix}"


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def plan(args):
    if (args.immutable_only or args.dry_run) and (args.notify or args.sync_version_file):
        raise ValueError('notifications and VERSION synchronization require a non-dry release with --no-immutable-only')
    repository = os.environ['GITHUB_REPOSITORY']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        raise ValueError('invalid release repository')
    owner, name = repository.split('/')
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if sha != os.environ['GITHUB_SHA']:
        raise ValueError('checkout does not match the workflow commit')
    if args.dry_run:
        if args.ref != sha:
            raise ValueError('dry run requires the full dispatched commit SHA')
        version = VERSION_FILE.read_text().strip()
        tag = 'v' + version
    else:
        tag = args.ref
        version = tag.removeprefix('v')
        if not tag.startswith('v') or not VERSION_RE.fullmatch(version):
            raise ValueError('publishing requires a v-prefixed release version tag')
        tagged_sha = subprocess.check_output(['git', 'rev-parse', '--verify', f'refs/tags/{tag}^{{commit}}'], text=True).strip()
        if sha != tagged_sha:
            raise ValueError('checkout does not match the selected release tag')
    if not VERSION_RE.fullmatch(version):
        raise ValueError('invalid VERSION')
    ancestry = subprocess.run(['git', 'merge-base', '--is-ancestor', sha, 'refs/remotes/origin/main'],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=False)
    if ancestry.returncode == 1:
        raise ValueError('selected source is outside accepted origin/main history')
    if ancestry.returncode != 0:
        raise ValueError('could not verify accepted origin/main history')
    VERSION_FILE.write_text(version + '\n')
    result = {'sha': sha, 'tag': tag, 'version': version,
              'owner': owner, 'owner_lower': owner.lower(), 'name': name, 'repository': repository,
              'image': f'ghcr.io/{owner.lower()}/sub2api',
              'simple': str(args.simple).lower(), 'dry_run': str(args.dry_run).lower(),
              'immutable_only': str(args.immutable_only).lower(),
              'date': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
              'matrix': json.dumps({'include': targets(args.simple)}, separators=(',', ':'))}
    print(json.dumps(result, sort_keys=True))
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        for key, value in result.items():
            output.write(f'{key}={value}\n')


def generate_config(args):
    if args.mode == 'publish':
        if not args.templates:
            raise ValueError('publication requires captured workflow templates')
        data = config(args.simple, captured_directory=Path(args.templates))
        release = data.get('release') if isinstance(data, dict) else None
        if (not isinstance(release, dict)
                or not all(isinstance(release.get(key), str) for key in ('header', 'footer'))
                or not isinstance(release.get('github'), dict)
                or not all(isinstance(release['github'].get(key), str) for key in ('owner', 'name'))):
            raise ValueError('captured workflow template has an invalid release section')
    else:
        data = config()
    data['snapshot'] = {'version_template': '{{ .Env.RELEASE_VERSION }}'}
    data['dockers'] = []
    data['docker_manifests'] = []
    if args.mode == 'build':
        target = {'goos': args.goos, 'goarch': args.goarch}
        if target not in targets():
            raise ValueError('unsupported build target')
        for build in data['builds']:
            build['goos'], build['goarch'], build['ignore'] = [args.goos], [args.goarch], []
            build['ldflags'] = [re.sub(r'{{\s*\.Date\s*}}', '{{ .Env.RELEASE_DATE }}', flag)
                                for flag in build.get('ldflags', [])]
    else:
        # Artifacts are supplied through the OSS extra_files mechanism. No build
        # is repeated on the publishing runner, and release templates stay intact.
        data['before'] = {'hooks': []}
        data['builds'] = [{'id': 'sub2api', 'skip': True}]
        data['archives'] = []
        extra = [{'glob': 'release-input/sub2api_*.tar.gz'}, {'glob': 'release-input/sub2api_*.zip'}]
        if args.simple:
            data['checksum'] = {'disable': True}
        else:
            data['release']['extra_files'] = extra
            data['checksum'] = {'name_template': 'checksums.txt', 'algorithm': 'sha256', 'extra_files': extra}
    Path(args.output).write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def collect(args):
    target = {'goos': args.goos, 'goarch': args.goarch}
    name = archive_name(args.version, target)
    source = Path('dist') / name
    checksums = {line.split()[1].lstrip('*'): line.split()[0] for line in Path('dist/checksums.txt').read_text().splitlines()}
    digest = sha256(source)
    if checksums.get(name) != digest:
        raise ValueError('archive does not match the build checksum')
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, output / name)
    manifest = {'sha': args.sha, 'version': args.version, 'target': target, 'archive': name, 'sha256': digest}
    (output / f"manifest-{args.goos}-{args.goarch}.json").write_text(json.dumps(manifest) + '\n')


def verify(args):
    directory = Path(args.input)
    expected = set()
    for target in targets(args.simple):
        name = archive_name(args.version, target)
        manifest_name = f"manifest-{target['goos']}-{target['goarch']}.json"
        expected.update((name, manifest_name))
        manifest = json.loads((directory / manifest_name).read_text())
        if manifest != {'sha': args.sha, 'version': args.version, 'target': target,
                        'archive': name, 'sha256': sha256(directory / name)}:
            raise ValueError(f'build provenance or checksum mismatch: {name}')
    if {p.name for p in directory.iterdir()} != expected:
        raise ValueError('missing or unexpected release artifacts')


def extract_binary(archive_path, binary_path):
    with tarfile.open(archive_path, 'r:gz') as archive:
        members = [member for member in archive.getmembers() if member.name in ('sub2api', './sub2api')]
        if len(members) != 1 or not members[0].isfile():
            raise ValueError('archive must contain one regular sub2api binary')
        with archive.extractfile(members[0]) as source, binary_path.open('wb') as output:
            shutil.copyfileobj(source, output)
    binary_path.chmod(0o755)


def contexts(args):
    verify(args)
    for target in targets(args.simple):
        if target['goos'] != 'linux':
            continue
        dest = Path(args.output) / target['goarch']
        dest.mkdir(parents=True, exist_ok=True)
        extract_binary(Path(args.input) / archive_name(args.version, target), dest / 'sub2api')
        shutil.copy2('Dockerfile.goreleaser', dest / 'Dockerfile')
        (dest / 'deploy').mkdir(exist_ok=True)
        shutil.copy2('deploy/docker-entrypoint.sh', dest / 'deploy/docker-entrypoint.sh')
        shutil.copytree('backend/resources', dest / 'backend/resources', dirs_exist_ok=True)


def contained_binary_output(path):
    if os.name != 'posix':
        raise ValueError('contained binary verification requires a POSIX Docker host')
    import resource

    binary = Path(path).resolve()
    if not binary.is_file() or any(char in str(binary) for char in ',\r\n'):
        raise ValueError('contained binary verification requires one regular binary path')
    name = 'sub2api-version-test-' + uuid.uuid4().hex
    create = ['docker', 'create', '--name', name, '--platform', 'linux/amd64',
              '--user', '65534:65534', '--network', 'none', '--read-only', '--log-driver', 'none',
              '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
              '--pids-limit', '64', '--memory', '256m', '--memory-swap', '256m', '--cpus', '1',
              '--mount', f'type=bind,src={binary},dst=/sub2api,readonly',
              '--tmpfs', '/data:ro,nosuid,nodev,noexec,size=1m',
              '--entrypoint', '/sub2api', VERSION_TEST_IMAGE, '--version']

    def bound_output():
        resource.setrlimit(resource.RLIMIT_FSIZE, (8192, 8192))

    try:
        subprocess.run(create, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       check=True, timeout=60)
        with tempfile.TemporaryFile() as output:
            subprocess.run(['docker', 'start', '--attach', name], stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                           check=True, timeout=10, preexec_fn=bound_output)
            output.seek(0)
            return output.read(8192).decode('utf-8')
    finally:
        try:
            subprocess.run(['docker', 'rm', '--force', '--volumes', name], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, check=False, timeout=20)
        finally:
            remaining = subprocess.run(['docker', 'container', 'ls', '--all', '--quiet', '--filter', f'name={name}'],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=10)
            if remaining.stdout.strip():
                raise ValueError('version verification container cleanup is not confirmed')


def verify_binary_version(args):
    if not re.fullmatch(r'[0-9a-fA-F]{40}', args.sha) or not VERSION_RE.fullmatch(args.version):
        raise ValueError('binary verification requires a full source SHA and release version')
    if getattr(args, 'container', False):
        output = contained_binary_output(args.path)
    else:
        output = subprocess.run([str(Path(args.path).resolve()), '--version'],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, check=True, timeout=10).stdout
    # Go's standard logger writes to stderr with an optional date/time prefix.
    pattern = (r'(?:\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)? )?'
               r'Sub2API ' + re.escape(args.version) + r' \(commit: '
               + re.escape(args.sha) + r', built: [^\r\n()]+\)')
    if not re.fullmatch(pattern, output.strip()):
        raise ValueError('release binary version or full source commit does not match preparation')
    print(json.dumps({'verified_binary': str(Path(args.path)), 'sha': args.sha, 'version': args.version}))


def verify_collected_binary(args):
    # This runs in the read-only Linux/amd64 build lane before its artifact is
    # uploaded. The publisher later re-verifies these same archive/manifest bytes.
    verify(argparse.Namespace(input=args.input, version=args.version, sha=args.sha, simple=True))
    archive = Path(args.input) / archive_name(args.version, {'goos': 'linux', 'goarch': 'amd64'})
    digest = sha256(archive)
    with tempfile.TemporaryDirectory(prefix='release-binary-version-') as directory:
        binary = Path(directory) / 'sub2api'
        extract_binary(archive, binary)
        verify_binary_version(argparse.Namespace(path=str(binary), version=args.version, sha=args.sha,
                                                container=getattr(args, 'container', False)))
    verify(argparse.Namespace(input=args.input, version=args.version, sha=args.sha, simple=True))
    if sha256(archive) != digest:
        raise ValueError('collected archive changed during binary verification')
    print(json.dumps({'verified_archive': str(archive), 'sha256': digest,
                      'sha': args.sha, 'version': args.version}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('plan')
    p.add_argument('--ref', required=True)
    p.add_argument('--simple', action='store_true')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--immutable-only', action=argparse.BooleanOptionalAction, default=True)
    p.add_argument('--notify', action='store_true')
    p.add_argument('--sync-version-file', action='store_true')
    p.set_defaults(run=plan)
    p = commands.add_parser('config')
    p.add_argument('mode', choices=['build', 'publish'])
    p.add_argument('--goos')
    p.add_argument('--goarch')
    p.add_argument('--simple', action='store_true')
    p.add_argument('--templates', help='Captured workflow templates; required for publication')
    p.add_argument('--output', required=True)
    p.set_defaults(run=generate_config)
    p = commands.add_parser('collect')
    for arg in ('version', 'sha', 'goos', 'goarch', 'output'):
        p.add_argument('--' + arg, required=True)
    p.set_defaults(run=collect)
    p = commands.add_parser('verify-binary-version')
    for arg in ('path', 'sha', 'version'):
        p.add_argument('--' + arg, required=True)
    p.add_argument('--container', action='store_true')
    p.set_defaults(run=verify_binary_version)
    p = commands.add_parser('verify-collected-binary')
    for arg in ('input', 'sha', 'version'):
        p.add_argument('--' + arg, required=True)
    p.add_argument('--container', action='store_true')
    p.set_defaults(run=verify_collected_binary)
    for command, handler in [('verify', verify), ('contexts', contexts)]:
        p = commands.add_parser(command)
        for arg in ('version', 'sha', 'input'):
            p.add_argument('--' + arg, required=True)
        p.add_argument('--simple', action='store_true')
        if command == 'contexts':
            p.add_argument('--output', required=True)
        p.set_defaults(run=handler)
    args = parser.parse_args()
    args.run(args)


if __name__ == '__main__':
    main()
