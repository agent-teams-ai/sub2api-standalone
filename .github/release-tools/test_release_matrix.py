import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('release_matrix', Path(__file__).with_name('release_matrix.py'))
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseMatrixTest(unittest.TestCase):
    def setUp(self):
        self.previous = Path.cwd()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        os.chdir(self.temp.name)
        self.addCleanup(os.chdir, self.previous)
        for name in ('.goreleaser.yaml', '.goreleaser.simple.yaml'):
            shutil.copyfile(ROOT / name, name)
        Path('backend/cmd/server').mkdir(parents=True)
        release.VERSION_FILE.write_text('9.8.7\n')

    def fixture_artifacts(self, simple=False):
        directory = Path('release-input')
        directory.mkdir()
        for target in release.targets(simple):
            name = release.archive_name('9.8.7', target)
            archive = directory / name
            if target['goos'] == 'linux':
                with tarfile.open(archive, 'w:gz') as out:
                    info = tarfile.TarInfo('sub2api')
                    info.size = 7
                    info.mode = 0o755
                    out.addfile(info, io.BytesIO(b'fixture'))
            else:
                archive.write_bytes(b'fixture archive')
            metadata = {'version': '9.8.7', 'sha': 'a' * 40, 'target': target,
                        'archive': name, 'sha256': release.sha256(archive)}
            (directory / f"manifest-{target['goos']}-{target['goarch']}.json").write_text(json.dumps(metadata))
        return argparse.Namespace(input='release-input', version='9.8.7', sha='a' * 40, simple=simple, output='contexts')

    def test_full_and_simple_matrix_match_existing_targets(self):
        full = release.targets()
        self.assertEqual(len(full), 5)
        self.assertNotIn({'goos': 'windows', 'goarch': 'arm64'}, full)
        self.assertEqual(release.targets(True), [{'goos': 'linux', 'goarch': 'amd64'}])

    def test_leaf_keeps_packaging_and_selects_only_one_target(self):
        original = release.config()
        release.generate_config(argparse.Namespace(mode='build', simple=False, goos='darwin', goarch='arm64', output='leaf.yaml'))
        leaf = yaml.safe_load(Path('leaf.yaml').read_text())
        self.assertEqual(leaf['builds'][0]['goos'], ['darwin'])
        self.assertEqual(leaf['builds'][0]['goarch'], ['arm64'])
        self.assertEqual(leaf['builds'][0]['ignore'], [])
        self.assertEqual(leaf['archives'], original['archives'])
        self.assertEqual(leaf['release'], original['release'])
        self.assertFalse(leaf['dockers'])
        self.assertIn('{{ .Env.RELEASE_DATE }}', '\n'.join(leaf['builds'][0]['ldflags']))

    def test_publication_config_has_no_compilation_or_docker_work(self):
        for simple in (False, True):
            with self.subTest(simple=simple):
                original = release.config(simple)
                release.generate_config(argparse.Namespace(mode='publish', simple=simple, output='publisher.yaml'))
                data = yaml.safe_load(Path('publisher.yaml').read_text())
                self.assertTrue(data['builds'][0]['skip'])
                self.assertFalse(data['archives'])
                self.assertFalse(data['dockers'])
                self.assertEqual(data['release']['header'], original['release']['header'])
                self.assertEqual(data['release']['footer'], original['release']['footer'])
                if simple:
                    self.assertTrue(data['checksum']['disable'])
                    self.assertTrue(data['release']['skip_upload'])
                else:
                    self.assertEqual(data['checksum']['extra_files'], data['release']['extra_files'])

    def test_collect_and_verify_hash_and_source_binding(self):
        args = self.fixture_artifacts()
        release.verify(args)
        file = next(Path(args.input).glob('*.tar.gz'))
        file.write_bytes(b'corrupted')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            release.verify(args)

    def test_missing_extra_and_wrong_commit_artifacts_are_rejected(self):
        args = self.fixture_artifacts(True)
        args.sha = 'b' * 40
        with self.assertRaises(ValueError):
            release.verify(args)
        args.sha = 'a' * 40
        Path('release-input/unexpected').write_text('not an asset')
        with self.assertRaises(ValueError):
            release.verify(args)
        Path('release-input/unexpected').unlink()
        next(Path('release-input').glob('*.tar.gz')).unlink()
        with self.assertRaises(FileNotFoundError):
            release.verify(args)

    def test_linux_context_preserves_binary_executable_mode(self):
        args = self.fixture_artifacts()
        Path('Dockerfile.goreleaser').write_text('FROM scratch\nCOPY sub2api /sub2api\n')
        Path('deploy').mkdir()
        Path('deploy/docker-entrypoint.sh').write_text('#!/bin/sh\nexec /app/sub2api\n')
        Path('backend/resources').mkdir()
        Path('backend/resources/data').write_text('fixture')
        release.contexts(args)
        for arch in ('amd64', 'arm64'):
            binary = Path('contexts') / arch / 'sub2api'
            self.assertEqual(binary.read_bytes(), b'fixture')
            self.assertEqual(binary.stat().st_mode & 0o777, 0o755)

    def version_binary(self, output, *, stderr=False, exit_code=0):
        binary = Path('sub2api-fixture')
        quoted_output = "'" + output.replace("'", "'\"'\"'") + "'"
        redirect = ' >&2' if stderr else ''
        binary.write_text(f'#!/bin/sh\nprintf "%s\\n" {quoted_output}{redirect}\nexit {exit_code}\n')
        binary.chmod(0o755)
        return argparse.Namespace(path=str(binary), sha='a' * 40, version='9.8.7')

    def test_binary_version_accepts_actual_dated_stderr_and_plain_stdout(self):
        metadata = f'Sub2API 9.8.7 (commit: {"a" * 40}, built: 2026-12-26T16:00:00Z)'
        for prefix, stderr in (('', False), ('2026/12/26 16:00:00 ', True)):
            with self.subTest(prefix=prefix, stderr=stderr):
                args = self.version_binary(prefix + metadata, stderr=stderr)
                release.verify_binary_version(args)
        # Exercise the supported command-line entrypoint and its argument wiring.
        subprocess.run([os.sys.executable, str(ROOT / '.github/release-tools/release_matrix.py'),
                        'verify-binary-version', '--path', args.path, '--sha', args.sha,
                        '--version', args.version], check=True, capture_output=True, text=True)

    def test_binary_version_rejects_wrong_or_truncated_source_and_wrong_version(self):
        for version, sha in (('9.8.6', 'a' * 40), ('9.8.7', 'b' * 40), ('9.8.7', 'a' * 12)):
            with self.subTest(version=version, sha=sha):
                args = self.version_binary(f'Sub2API {version} (commit: {sha}, built: 2026-12-26T16:00:00Z)')
                with self.assertRaisesRegex(ValueError, 'does not match preparation'):
                    release.verify_binary_version(args)

    def test_binary_version_requires_exact_output_and_success(self):
        metadata = f'Sub2API 9.8.7 (commit: {"a" * 40}, built: 2026-12-26T16:00:00Z)'
        for output in ('prefix ' + metadata, metadata + '\nunexpected output'):
            with self.subTest(output=output):
                with self.assertRaisesRegex(ValueError, 'does not match preparation'):
                    release.verify_binary_version(self.version_binary(output))
        with self.assertRaises(subprocess.CalledProcessError):
            release.verify_binary_version(self.version_binary(metadata, exit_code=7))
        args = self.version_binary(metadata)
        args.sha = 'a' * 12
        with self.assertRaisesRegex(ValueError, 'requires a full source SHA'):
            release.verify_binary_version(args)

    def test_plan_requires_a_tag_for_publication(self):
        args = argparse.Namespace(ref='main', dry_run=False, simple=False, immutable_only=True, notify=False, sync_version_file=False)
        self.enterContext(patch.dict(os.environ, {'GITHUB_REPOSITORY': 'agent-teams-ai/sub2api-standalone'}))
        with patch.object(subprocess, 'check_output', return_value='a' * 40 + '\n'):
            with self.assertRaisesRegex(ValueError, 'version tag'):
                release.plan(args)
        args.ref = 'v9.8.7'
        with patch.object(subprocess, 'check_output', side_effect=['a' * 40 + '\n', 'b' * 40 + '\n']):
            with self.assertRaisesRegex(ValueError, 'does not match'):
                release.plan(args)

    def test_dry_run_plan_resolves_matrix_without_a_new_tag(self):
        with patch.dict(os.environ, {'GITHUB_OUTPUT': 'outputs', 'GITHUB_REPOSITORY': 'agent-teams-ai/sub2api-standalone'}), patch.object(subprocess, 'check_output', return_value='a' * 40 + '\n'):
            release.plan(argparse.Namespace(ref='feature/matrix', dry_run=True, simple=False, immutable_only=True, notify=False, sync_version_file=False))
        output = dict(line.split('=', 1) for line in Path('outputs').read_text().splitlines())
        self.assertEqual(output['dry_run'], 'true')
        self.assertEqual(output['immutable_only'], 'true')
        self.assertEqual(output['image'], 'ghcr.io/agent-teams-ai/sub2api')
        self.assertEqual(output['repository'], 'agent-teams-ai/sub2api-standalone')
        self.assertEqual(output['owner'], 'agent-teams-ai')
        self.assertEqual(output['name'], 'sub2api-standalone')
        self.assertEqual(len(json.loads(output['matrix'])['include']), 5)

    def test_docker_commands_do_not_publish_during_dry_run(self):
        fake_bin = Path('bin')
        fake_bin.mkdir()
        docker = fake_bin / 'docker'
        docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$DOCKER_LOG"\n')
        docker.chmod(0o755)
        env = {**os.environ, 'PATH': str(fake_bin.resolve()) + os.pathsep + os.environ['PATH'],
               'DOCKER_LOG': str(Path('docker.log').resolve()), 'RUNNER_TEMP': self.temp.name,
               'RELEASE_VERSION': '9.8.7', 'RELEASE_SHA': 'a' * 40, 'RELEASE_REPOSITORY': 'agent-teams-ai/sub2api-standalone',
               'RELEASE_IMAGE': 'ghcr.io/agent-teams-ai/sub2api',
               'DRY_RUN': 'true', 'SIMPLE_RELEASE': 'false', 'DOCKERHUB_USERNAME': 'skip'}
        subprocess.run(['bash', str(ROOT / '.github/release-tools/release-images.sh')], env=env, check=True)
        log = Path('docker.log').read_text()
        self.assertEqual(log.count('buildx build'), 2)
        self.assertIn('linux/arm64', log)
        self.assertNotIn('--push', log)
        self.assertNotIn('imagetools', log)
        self.assertNotIn('skip/sub2api', log)
        self.assertIn('ghcr.io/agent-teams-ai/sub2api', log)
        self.assertIn('--label org.opencontainers.image.source=https://github.com/agent-teams-ai/sub2api-standalone', log)
        self.assertNotIn('ghcr.io/agent-teams-ai/sub2api-standalone', log)


    def test_published_full_and_simple_image_tags(self):
        fake_bin = Path('bin')
        fake_bin.mkdir()
        docker = fake_bin / 'docker'
        docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$DOCKER_LOG"\n')
        docker.chmod(0o755)
        for simple in (False, True):
            with self.subTest(simple=simple):
                log_path = Path(f'docker-{simple}.log').resolve()
                env = {**os.environ, 'PATH': str(fake_bin.resolve()) + os.pathsep + os.environ['PATH'],
                       'DOCKER_LOG': str(log_path), 'RUNNER_TEMP': self.temp.name,
                       'RELEASE_VERSION': '9.8.7', 'RELEASE_SHA': 'a' * 40, 'RELEASE_REPOSITORY': 'agent-teams-ai/sub2api-standalone',
                       'RELEASE_IMAGE': 'ghcr.io/agent-teams-ai/sub2api',
                       'DRY_RUN': 'false', 'IMMUTABLE_ONLY': 'false', 'SIMPLE_RELEASE': str(simple).lower(), 'DOCKERHUB_USERNAME': 'fixturehub'}
                subprocess.run(['bash', str(ROOT / '.github/release-tools/release-images.sh')], env=env, check=True)
                log = log_path.read_text()
                self.assertIn('--push', log)
                self.assertEqual(log.count('buildx build'), 1 if simple else 2)
                if simple:
                    self.assertNotIn('fixturehub', log)
                    self.assertNotIn('imagetools', log)
                    self.assertIn('ghcr.io/agent-teams-ai/sub2api:latest', log)
                else:
                    self.assertEqual(log.count('imagetools create'), 2)
                    self.assertIn('fixturehub/sub2api:9.8', log)
                    self.assertIn('ghcr.io/agent-teams-ai/sub2api:9', log)



    def test_immutable_or_dry_release_rejects_requested_external_effects(self):
        for immutable_only, dry_run in ((True, False), (True, True), (False, True)):
            for effect in ('notify', 'sync_version_file'):
                with self.subTest(immutable_only=immutable_only, dry_run=dry_run, effect=effect):
                    args = argparse.Namespace(ref='v9.8.7', simple=False, immutable_only=immutable_only,
                                              dry_run=dry_run, notify=False, sync_version_file=False)
                    setattr(args, effect, True)
                    with self.assertRaisesRegex(ValueError, 'require a non-dry release'):
                        release.plan(args)
        self.assertFalse(Path('outputs').exists())
        self.assertEqual(release.VERSION_FILE.read_text(), '9.8.7\n')

    def test_immutable_release_keeps_versioned_tags_and_ignores_dockerhub_credentials(self):
        fake_bin = Path('bin')
        fake_bin.mkdir()
        docker = fake_bin / 'docker'
        docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$DOCKER_LOG"\n')
        docker.chmod(0o755)
        for simple in (False, True):
            with self.subTest(simple=simple):
                log_path = Path(f'immutable-{simple}.log').resolve()
                env = {**os.environ, 'PATH': str(fake_bin.resolve()) + os.pathsep + os.environ['PATH'],
                       'DOCKER_LOG': str(log_path), 'RUNNER_TEMP': self.temp.name,
                       'RELEASE_VERSION': '9.8.7', 'RELEASE_SHA': 'a' * 40,
                       'RELEASE_REPOSITORY': 'agent-teams-ai/sub2api-standalone',
                       'RELEASE_IMAGE': 'ghcr.io/agent-teams-ai/sub2api',
                       'DRY_RUN': 'false', 'IMMUTABLE_ONLY': 'true',
                       'SIMPLE_RELEASE': str(simple).lower(), 'DOCKERHUB_USERNAME': 'fixturehub'}
                subprocess.run(['bash', str(ROOT / '.github/release-tools/release-images.sh')], env=env, check=True)
                lines = log_path.read_text().splitlines()
                self.assertEqual(len(lines), 1 if simple else 3)
                self.assertNotIn('fixturehub', '\n'.join(lines))
                tags = [line.split()[i + 1] for line in lines for i, arg in enumerate(line.split()) if arg == '--tag']
                expected = {'ghcr.io/agent-teams-ai/sub2api:9.8.7', 'ghcr.io/agent-teams-ai/sub2api:9.8.7-amd64'}
                if not simple:
                    expected.add('ghcr.io/agent-teams-ai/sub2api:9.8.7-arm64')
                self.assertEqual(set(tags), expected)
                env['IMMUTABLE_ONLY'] = 'invalid'
                refused = subprocess.run(['bash', str(ROOT / '.github/release-tools/release-images.sh')], env=env, capture_output=True, text=True)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn('IMMUTABLE_ONLY must be true or false', refused.stderr)
                self.assertEqual(log_path.read_text().splitlines(), lines)

    def test_one_image_reaches_both_release_templates_and_message(self):
        expected_image = 'ghcr.io/agent-teams-ai/sub2api'
        with patch.dict(os.environ, {'GITHUB_OUTPUT': 'outputs', 'GITHUB_REPOSITORY': 'agent-teams-ai/sub2api-standalone'}), patch.object(subprocess, 'check_output', return_value='a' * 40 + '\n'):
            release.plan(argparse.Namespace(ref='feature/matrix', dry_run=True, simple=False, immutable_only=True, notify=False, sync_version_file=False))
        output = dict(line.split('=', 1) for line in Path('outputs').read_text().splitlines())
        for simple in (False, True):
            data = release.config(simple)
            ghcr = [item for item in data['dockers'] if item['id'].startswith('ghcr-')]
            self.assertTrue(ghcr)
            for image in ghcr:
                self.assertTrue(all(item.startswith('{{ .Env.RELEASE_IMAGE }}:') for item in image['image_templates']))
                self.assertIn('--label=org.opencontainers.image.source=https://github.com/{{ .Env.RELEASE_REPOSITORY }}', image['build_flag_templates'])
            self.assertIn('docker pull {{ .Env.RELEASE_IMAGE }}:{{ .Version }}', data['release']['footer'])
        env = {**os.environ, 'RELEASE_IMAGE': output['image'],
               'RELEASE_REPOSITORY': output['repository'],
               'RELEASE_TAG': output['tag'], 'RELEASE_VERSION': output['version'], 'DOCKERHUB_USERNAME': 'skip'}
        message = subprocess.check_output(['bash', str(ROOT / '.github/release-tools/release-message.sh')], env=env, text=True)
        self.assertIn(f'docker pull {expected_image}:9.8.7', message)
        self.assertIn('https://github.com/agent-teams-ai/sub2api-standalone/releases/tag/v9.8.7', message)
        self.assertNotIn('ghcr.io/agent-teams-ai/sub2api-standalone', message)
        self.assertNotIn('skip/sub2api', message)

    def test_workflow_keeps_external_side_effects_explicit_and_dry_run_closed(self):
        # These are executable workflow inputs and guards, not a simulated publish.
        workflow = yaml.safe_load((ROOT / '.github/workflows/release.yml').read_text())
        inputs = workflow[True]['workflow_dispatch']['inputs']
        self.assertTrue(inputs['immutable_only']['default'])
        for name in ('notify', 'sync_version_file'):
            self.assertFalse(inputs[name]['default'])
        jobs = workflow['jobs']
        release_job = jobs['release']
        steps = release_job['steps']
        verification = next(i for i, step in enumerate(steps) if step.get('name') == 'Verify actual release binary version and source commit')
        for i, step in enumerate(steps):
            if step.get('name') in ('Login to GitHub Container Registry', 'Login to DockerHub', 'Build images and publish manifests'):
                self.assertLess(verification, i)
        self.assertIn('--path .release-context/amd64/sub2api --sha "$RELEASE_SHA" --version "$RELEASE_VERSION"', steps[verification]['run'])
        self.assertEqual(release_job['env']['RELEASE_IMAGE'], '${{ needs.prepare.outputs.image }}')
        notification = next(step for step in release_job['steps'] if step.get('name') == 'Send Telegram Notification')
        self.assertIn("env.DRY_RUN != 'true'", notification['if'])
        self.assertIn('inputs.notify == true', notification['if'])
        self.assertIn("env.IMMUTABLE_ONLY != 'true'", notification['if'])
        self.assertIn("needs.prepare.outputs.dry_run != 'true'", jobs['sync-version-file']['if'])
        self.assertIn('inputs.sync_version_file == true', jobs['sync-version-file']['if'])
        self.assertIn("needs.prepare.outputs.immutable_only != 'true'", jobs['sync-version-file']['if'])
        for step in release_job['steps']:
            if step.get('name') in ('Login to GitHub Container Registry', 'Login to DockerHub', 'Update DockerHub description'):
                self.assertIn("env.DRY_RUN != 'true'", step['if'])
        publisher = next(step for step in release_job['steps'] if step.get('name') == 'Publish existing archives and release notes')
        self.assertIn("env.DRY_RUN == 'true' && '--snapshot --skip=publish,announce'", publisher['with']['args'])

if __name__ == '__main__':
    unittest.main()
