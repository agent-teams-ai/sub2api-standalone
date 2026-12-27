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
        Path('trusted-templates').mkdir()
        for name in ('.goreleaser.yaml', '.goreleaser.simple.yaml'):
            shutil.copyfile(ROOT / name, Path('trusted-templates') / name.removeprefix('.'))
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
                release.generate_config(argparse.Namespace(mode='publish', simple=simple, templates='trusted-templates', output='publisher.yaml'))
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

    def test_publisher_uses_captured_templates_instead_of_selected_source(self):
        for simple in (False, True):
            with self.subTest(simple=simple):
                original = yaml.safe_load((Path('trusted-templates') / (release.SIMPLE_CONFIG if simple else release.FULL_CONFIG).name.removeprefix('.')).read_text())
                (release.SIMPLE_CONFIG if simple else release.FULL_CONFIG).write_text('selected-source: [invalid yaml')
                release.generate_config(argparse.Namespace(mode='publish', simple=simple, templates='trusted-templates', output='publisher.yaml'))
                publisher = yaml.safe_load(Path('publisher.yaml').read_text())
                self.assertEqual(publisher['release']['footer'], original['release']['footer'])
                self.assertEqual(publisher['release']['header'], original['release']['header'])

    def test_publisher_refuses_missing_or_malformed_captured_templates(self):
        for simple in (False, True):
            template = Path('trusted-templates') / (release.SIMPLE_CONFIG if simple else release.FULL_CONFIG).name.removeprefix('.')
            original = template.read_text()
            template.unlink()
            with self.subTest(simple=simple, invalid='missing'):
                with self.assertRaises(FileNotFoundError):
                    release.generate_config(argparse.Namespace(mode='publish', simple=simple, templates='trusted-templates', output='publisher.yaml'))
            template.write_text('invalid: [yaml')
            with self.subTest(simple=simple, invalid='malformed'):
                with self.assertRaises(yaml.YAMLError):
                    release.generate_config(argparse.Namespace(mode='publish', simple=simple, templates='trusted-templates', output='publisher.yaml'))
            for invalid in ({}, {'release': {}}, {'release': {'header': [], 'footer': '', 'github': {}}}):
                template.write_text(yaml.safe_dump(invalid))
                with self.subTest(simple=simple, invalid=invalid):
                    with self.assertRaisesRegex(ValueError, 'invalid release section'):
                        release.generate_config(argparse.Namespace(mode='publish', simple=simple, templates='trusted-templates', output='publisher.yaml'))
            template.write_text(original)
        with self.assertRaisesRegex(ValueError, 'requires captured workflow templates'):
            release.generate_config(argparse.Namespace(mode='publish', simple=False, templates=None, output='publisher.yaml'))
        self.assertFalse(Path('publisher.yaml').exists())

    def test_workflow_captures_nonhidden_template_bytes_for_artifact_transport(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/release.yml').read_text())
        preserve = next(step for step in workflow['jobs']['prepare']['steps']
                        if step.get('name') == 'Capture release tooling')
        tools = Path('.github/release-tools')
        tools.mkdir(parents=True)
        (tools / 'tool.txt').write_text('fixture')
        runner_temp = Path('runner-temp').resolve()
        runner_temp.mkdir()
        subprocess.run(['bash', '-c', preserve['run']],
                       env={**os.environ, 'RUNNER_TEMP': str(runner_temp)}, check=True)
        captured = runner_temp / 'release-tools'
        for source in (release.FULL_CONFIG, release.SIMPLE_CONFIG):
            transported = captured / source.name.removeprefix('.')
            self.assertFalse(transported.name.startswith('.'))
            self.assertEqual(transported.read_bytes(), source.read_bytes())
            self.assertFalse((captured / source).exists())
            source.write_text('selected source is not publisher authority')
        for simple in (False, True):
            release.generate_config(argparse.Namespace(mode='publish', simple=simple,
                                                       templates=str(captured), output='publisher.yaml'))
            self.assertIn('release', yaml.safe_load(Path('publisher.yaml').read_text()))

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

    def docker_version_fixture(self, failure=None, remaining=False):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            phase = argv[1]
            if phase == failure:
                if phase in ('start', 'rm'):
                    raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
                raise subprocess.CalledProcessError(1, argv)
            if phase == 'start':
                kwargs['stdout'].write(f'2026/12/26 16:00:00 Sub2API 9.8.7 (commit: {"a" * 40}, built: TEST)\n'.encode())
            return subprocess.CompletedProcess(argv, 0, stdout=b'container-id\n' if phase == 'container' and remaining else b'')

        return calls, run

    def test_contained_binary_has_only_readonly_binary_mount_and_resource_limits(self):
        args = self.version_binary('not executed directly')
        args.container = True
        calls, docker = self.docker_version_fixture()
        with patch.object(subprocess, 'run', side_effect=docker):
            release.verify_binary_version(args)
        create = calls[0][0]
        name = create[create.index('--name') + 1]
        self.assertTrue(name.startswith('sub2api-version-test-'))
        self.assertEqual(create, ['docker', 'create', '--name', name, '--platform', 'linux/amd64',
                                 '--user', '65534:65534', '--network', 'none', '--read-only', '--log-driver', 'none',
                                 '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                                 '--pids-limit', '64', '--memory', '256m', '--memory-swap', '256m', '--cpus', '1',
                                 '--mount', f'type=bind,src={Path(args.path).resolve()},dst=/sub2api,readonly',
                                 '--tmpfs', '/data:ro,nosuid,nodev,noexec,size=1m', '--entrypoint', '/sub2api',
                                 'redis:8.10.2-alpine@sha256:3811787313eba226a2ef38658c6ccb91cd5e110edc89c37767de373120a0e5a0', '--version'])
        self.assertEqual([argv[:2] for argv, _ in calls], [['docker', 'create'], ['docker', 'start'], ['docker', 'rm'], ['docker', 'container']])
        self.assertEqual(calls[1][0], ['docker', 'start', '--attach', name])
        self.assertEqual(calls[2][0], ['docker', 'rm', '--force', '--volumes', name])
        self.assertEqual(calls[3][0], ['docker', 'container', 'ls', '--all', '--quiet', '--filter', f'name={name}'])
        self.assertEqual([kwargs['timeout'] for _, kwargs in calls], [60, 10, 20, 10])
        self.assertTrue(all(kwargs['stdin'] == subprocess.DEVNULL for _, kwargs in calls))
        import resource
        with patch.object(resource, 'setrlimit') as limit:
            calls[1][1]['preexec_fn']()
            limit.assert_called_once_with(resource.RLIMIT_FSIZE, (8192, 8192))

    def test_contained_binary_always_attempts_cleanup_and_verifies_absence(self):
        args = self.version_binary('not executed directly')
        args.container = True
        for failure in ('create', 'start', 'rm', 'container'):
            with self.subTest(failure=failure):
                calls, docker = self.docker_version_fixture(failure=failure)
                with patch.object(subprocess, 'run', side_effect=docker):
                    with self.assertRaises((subprocess.CalledProcessError, subprocess.TimeoutExpired)):
                        release.verify_binary_version(args)
                self.assertEqual(calls[-2][0][1], 'rm')
                self.assertEqual(calls[-1][0][1:3], ['container', 'ls'])
        calls, docker = self.docker_version_fixture(remaining=True)
        with patch.object(subprocess, 'run', side_effect=docker):
            with self.assertRaisesRegex(ValueError, 'cleanup is not confirmed'):
                release.verify_binary_version(args)

    def collected_executable(self, version='9.8.7', sha='a' * 40):
        args = self.fixture_artifacts(True)
        metadata = f'Sub2API {version} (commit: {sha}, built: 2026-12-26T16:00:00Z)'
        binary_args = self.version_binary(metadata, stderr=True)
        binary_bytes = Path(binary_args.path).read_bytes()
        archive = Path(args.input) / release.archive_name(args.version, {'goos': 'linux', 'goarch': 'amd64'})
        with tarfile.open(archive, 'w:gz') as out:
            info = tarfile.TarInfo('sub2api')
            info.size = len(binary_bytes)
            info.mode = 0o755
            out.addfile(info, io.BytesIO(binary_bytes))
        manifest_path = Path(args.input) / 'manifest-linux-amd64.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['sha256'] = release.sha256(archive)
        manifest_path.write_text(json.dumps(manifest))
        return args, archive, manifest_path

    def test_collected_binary_verification_uses_the_archive_publisher_verifies(self):
        args, archive, _ = self.collected_executable()
        digest = release.sha256(archive)
        release.verify_collected_binary(args)
        self.assertEqual(release.sha256(archive), digest)
        release.verify(args)
        archive.write_bytes(b'changed after metadata verification')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            release.verify(args)

    def test_collected_binary_rejects_wrong_source_and_changed_bytes(self):
        args, archive, manifest_path = self.collected_executable()
        manifest = json.loads(manifest_path.read_text())
        manifest['sha'] = 'b' * 40
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'provenance or checksum mismatch'):
            release.verify_collected_binary(args)
        manifest['sha'] = args.sha
        manifest_path.write_text(json.dumps(manifest))
        archive.write_bytes(b'not the collected archive')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            release.verify_collected_binary(args)

    def test_collected_binary_rejects_matching_manifest_with_wrong_executable_metadata(self):
        args, _, _ = self.collected_executable(version='9.8.6')
        with self.assertRaisesRegex(ValueError, 'does not match preparation'):
            release.verify_collected_binary(args)

    def test_collected_binary_container_mode_preserves_archive_binding(self):
        args, archive, _ = self.collected_executable()
        args.container = True
        digest = release.sha256(archive)
        calls, docker = self.docker_version_fixture()
        with patch.object(subprocess, 'run', side_effect=docker):
            release.verify_collected_binary(args)
        self.assertEqual(release.sha256(archive), digest)
        self.assertIn('dst=/sub2api,readonly', calls[0][0][calls[0][0].index('--mount') + 1])
        release.verify(args)

    def test_plan_requires_a_tag_for_publication(self):
        args = argparse.Namespace(ref='main', dry_run=False, simple=False, immutable_only=True, notify=False, sync_version_file=False)
        self.enterContext(patch.dict(os.environ, {'GITHUB_REPOSITORY': 'agent-teams-ai/sub2api-standalone', 'GITHUB_SHA': 'a' * 40}))
        with patch.object(subprocess, 'check_output', return_value='a' * 40 + '\n'):
            with self.assertRaisesRegex(ValueError, 'version tag'):
                release.plan(args)
        args.ref = 'v9.8.7'
        with patch.object(subprocess, 'check_output', side_effect=['a' * 40 + '\n', 'b' * 40 + '\n']):
            with self.assertRaisesRegex(ValueError, 'does not match'):
                release.plan(args)

    def test_dry_run_plan_resolves_matrix_without_a_new_tag(self):
        with patch.dict(os.environ, {'GITHUB_OUTPUT': 'outputs', 'GITHUB_REPOSITORY': 'agent-teams-ai/sub2api-standalone', 'GITHUB_SHA': 'a' * 40}), patch.object(subprocess, 'check_output', return_value='a' * 40 + '\n'), patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            release.plan(argparse.Namespace(ref='a' * 40, dry_run=True, simple=False, immutable_only=True, notify=False, sync_version_file=False))
        output = dict(line.split('=', 1) for line in Path('outputs').read_text().splitlines())
        self.assertEqual(output['dry_run'], 'true')
        self.assertEqual(output['immutable_only'], 'true')
        self.assertEqual(output['image'], 'ghcr.io/agent-teams-ai/sub2api')
        self.assertEqual(output['repository'], 'agent-teams-ai/sub2api-standalone')
        self.assertEqual(output['owner'], 'agent-teams-ai')
        self.assertEqual(output['name'], 'sub2api-standalone')
        self.assertEqual(len(json.loads(output['matrix'])['include']), 5)

    def test_dry_run_refuses_a_different_source_commit(self):
        args = argparse.Namespace(ref='b' * 40, dry_run=True, simple=False,
                                  immutable_only=True, notify=False, sync_version_file=False)
        with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'agent-teams-ai/sub2api-standalone',
                                     'GITHUB_SHA': 'a' * 40}), \
                patch.object(subprocess, 'check_output', return_value='a' * 40 + '\n'):
            with self.assertRaisesRegex(ValueError, 'full dispatched commit SHA'):
                release.plan(args)

    def test_plan_refuses_source_outside_or_unavailable_origin_main_history(self):
        for status, error in ((1, 'outside accepted'), (128, 'could not verify accepted')):
            with self.subTest(status=status):
                args = argparse.Namespace(ref='a' * 40, dry_run=True, simple=False,
                                          immutable_only=True, notify=False, sync_version_file=False)
                with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'agent-teams-ai/sub2api-standalone', 'GITHUB_SHA': 'a' * 40}), \
                        patch.object(subprocess, 'check_output', return_value='a' * 40 + '\n'), \
                        patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], status)) as git:
                    with self.assertRaisesRegex(ValueError, error):
                        release.plan(args)
                    self.assertEqual(git.call_args.args[0], ['git', 'merge-base', '--is-ancestor', 'a' * 40, 'refs/remotes/origin/main'])
        self.assertFalse(Path('outputs').exists())
        self.assertEqual(release.VERSION_FILE.read_text(), '9.8.7\n')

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
        with patch.dict(os.environ, {'GITHUB_OUTPUT': 'outputs', 'GITHUB_REPOSITORY': 'agent-teams-ai/sub2api-standalone', 'GITHUB_SHA': 'a' * 40}), patch.object(subprocess, 'check_output', return_value='a' * 40 + '\n'), patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            release.plan(argparse.Namespace(ref='a' * 40, dry_run=True, simple=False, immutable_only=True, notify=False, sync_version_file=False))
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
        for name in ('prepare', 'build-frontend', 'build-binaries', 'release'):
            checkouts = [step for step in jobs[name]['steps']
                         if step.get('uses', '').startswith('actions/checkout@')]
            self.assertEqual([step['with']['ref'] for step in checkouts], ['${{ github.sha }}'])
        release_job = jobs['release']
        self.assertFalse(any('verify-binary-version' in step.get('run', '') or 'verify-collected-binary' in step.get('run', '')
                             for step in release_job['steps']))
        build_job = jobs['build-binaries']
        self.assertEqual(build_job['permissions'], {'contents': 'read'})
        build_steps = build_job['steps']
        cache_steps = [step for step in build_steps if step.get('uses', '').startswith('actions/cache')]
        self.assertFalse(cache_steps)
        setup_go = next(step for step in build_steps if step.get('uses', '').startswith('actions/setup-go@'))
        self.assertFalse(setup_go['with']['cache'])
        checkout = next(step for step in build_steps if step.get('uses', '').startswith('actions/checkout@'))
        self.assertFalse(checkout['with']['persist-credentials'])
        collect = next(i for i, step in enumerate(build_steps) if step.get('name') == 'Verify and collect the target archive')
        verification = next(i for i, step in enumerate(build_steps) if step.get('name') == 'Verify collected release binary version and source commit')
        upload = next(i for i, step in enumerate(build_steps) if step.get('uses', '').startswith('actions/upload-artifact@'))
        self.assertLess(collect, verification)
        self.assertLess(verification, upload)
        self.assertEqual(build_steps[verification]['if'], "${{ matrix.goos == 'linux' && matrix.goarch == 'amd64' }}")
        self.assertIn('verify-collected-binary --input matrix-output --sha "$RELEASE_SHA" --version "$RELEASE_VERSION" --container', build_steps[verification]['run'])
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
        publication_config = next(step for step in release_job['steps'] if step.get('name') == 'Prepare publication-only GoReleaser config')
        self.assertIn('--templates "$RUNNER_TEMP/release-tools"', publication_config['run'])

if __name__ == '__main__':
    unittest.main()
