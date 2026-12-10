"""Offline regressions for build and refresh failure paths."""
import json
import os
import pathlib
import re
import resource
import shutil
import signal
import subprocess
import tempfile
import unittest

from tests import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SECRET = 'c3ludGhldGljLWZpeHR1cmUtdG9rZW4='


def function(text, name):
    """Exact shell function definition, skipping here-document bodies."""
    lines = text.split('\n' + name + '() {\n', 1)[1].split('\n')
    body, terminator = [], None
    for line in lines:
        if terminator is None and line == '}':
            return name + '() {\n' + '\n'.join(body) + '\n}\n'
        body.append(line)
        if terminator is not None:
            terminator = None if line == terminator else terminator
        else:
            heredoc = re.search(r"<<-?\s*['\"]?([A-Za-z_]+)['\"]?", line)
            terminator = heredoc.group(1) if heredoc else None
    raise ValueError(f'unterminated shell function: {name}')


def tool_dir(root, tools, stubs=None):
    """PATH holding only symlinks to the named local tools plus explicit stubs."""
    directory = root / 'bin'
    directory.mkdir()
    for tool in tools:
        target = shutil.which(tool)
        if target is None:
            raise unittest.SkipTest(f'{tool} is unavailable')
        (directory / tool).symlink_to(target)
    for name, body in (stubs or {}).items():
        path = directory / name
        path.write_text('#!' + shutil.which('bash') + '\n' + body)
        path.chmod(0o700)
    return directory


def clean_env(root, path):
    home = root / 'home'
    home.mkdir(exist_ok=True)
    return {'PATH': str(path), 'HOME': str(home), 'XDG_CONFIG_HOME': str(home / '.config'),
            'GIT_CONFIG_NOSYSTEM': '1', 'LC_ALL': 'C', 'TMPDIR': os.environ['TMPDIR']}


class CredentialRedactionTests(unittest.TestCase):
    """Rejected credential configuration is named, never printed with its value."""

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.scratch.cleanup)
        self.root = pathlib.Path(self.scratch.name)
        self.env = clean_env(self.root, tool_dir(self.root, ('bash', 'git', 'grep')))
        self.repo = self.root / 'repo'
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True, env=self.env)
        subprocess.run(['git', '-C', str(self.repo), 'config', 'http.https://example.com/.extraheader',
                        'AUTHORIZATION: basic ' + SECRET], check=True, env=self.env)

    def run_bash(self, script):
        return subprocess.run(['bash', '-c', script], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, timeout=30)

    def assert_redacted(self, result, status):
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertIn('http.https://example.com/.extraheader', result.stdout + result.stderr)

    def test_android15_build_rejection_omits_values(self):
        text = (ROOT / 'build-gki-6.6.sh').read_text()
        result = self.run_bash('set -Eeuo pipefail\n' + function(text, 'reject_git_credentials')
                               + 'reject_git_credentials\n')
        self.assert_redacted(result, 1)

    def test_android15_sandbox_host_rejection_omits_values(self):
        text = (ROOT / 'tools/run-gki-6.6-sandbox.sh').read_text()
        script = ('set -Eeuo pipefail\nfail() { printf "ERROR: %s\\n" "$*" >&2; exit 1; }\n'
                  f'WORKSPACE={self.repo}\nSANDBOX_HOME={self.root / "home"}\n'
                  + function(text, 'reject_credentials') + 'reject_credentials\n')
        self.assert_redacted(self.run_bash(script), 1)

    def test_sandbox_inner_rejection_omits_values(self):
        for name, build in (('tools/run-gki-5.10-sandbox.sh', 'build-gki-5.10.sh'),
                            ('tools/run-gki-6.6-sandbox.sh', 'build-gki-6.6.sh')):
            with self.subTest(name=name):
                text = (ROOT / name).read_text()
                inner = re.search(r"/usr/bin/bash -c '([^']*)'", text).group(1)
                self.assertEqual(inner.count('/usr/bin/bash ./' + build), 1)
                self.assert_redacted(self.run_bash(inner.replace('/usr/bin/bash ./' + build, 'false')), 97)

    def test_sandbox_inner_rejection_fails_closed_on_unreadable_config(self):
        (self.repo / '.git/config').write_text('[core\n')
        for name, build in (('tools/run-gki-5.10-sandbox.sh', 'build-gki-5.10.sh'),
                            ('tools/run-gki-6.6-sandbox.sh', 'build-gki-6.6.sh')):
            with self.subTest(name=name):
                inner = re.search(r"/usr/bin/bash -c '([^']*)'", (ROOT / name).read_text()).group(1)
                for placement, status in (('true', 97), ('false', 97)):
                    result = self.run_bash(inner.replace('/usr/bin/bash ./' + build, placement))
                    self.assertEqual(result.returncode, status, result.stderr)
                (self.repo / '.git/config').write_text('[core]\n')
                result = self.run_bash(inner.replace('/usr/bin/bash ./' + build, 'git config core.bare true'))
                self.assertEqual(result.returncode, 0, result.stderr)
                result = self.run_bash(inner.replace('/usr/bin/bash ./' + build, 'printf "[core\\n" > .git/config'))
                self.assertEqual(result.returncode, 98, result.stderr)
                (self.repo / '.git/config').write_text('[core\n')


class Android12ManifestInitializationTests(unittest.TestCase):
    """A failed repo init or manifest identity check never counts as initialized."""

    COMMON = 'a' * 40

    def run_initialize(self, repo_status, common_revision):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            stubs = {'repo': f'exit {repo_status}\n'}
            env = clean_env(root, tool_dir(root, ('bash', 'python3', 'timeout', 'sha256sum', 'awk', 'cp', 'cmp'), stubs))
            manifest = root / 'pinned.xml'
            manifest.write_text(
                '<manifest><superproject name="kernel/superproject" revision="common-android12-5.10"/>'
                f'<project name="kernel/common" path="common" revision="{common_revision}" '
                'upstream="android12-5.10-lts" dest-branch="android12-5.10-lts"/></manifest>\n')
            (root / 'kernel/.repo/manifests').mkdir(parents=True)
            text = (ROOT / 'build-gki-5.10.sh').read_text()
            digest = subprocess.run(['sha256sum', str(manifest)], capture_output=True, text=True,
                                    check=True).stdout.split()[0]
            script = '\n'.join((
                'set -Eeuo pipefail',
                f'REPO_BIN={root}/bin/repo INIT_TIMEOUT=10s MANIFEST_URL=https://example.org/manifest',
                'MANIFEST_BRANCH=common-android12-5.10 MANIFEST_HEAD=unused',
                f'KERNEL_DIR={root}/kernel PINNED_MANIFEST={manifest} RESOLVED_MANIFEST_SHA256={digest}',
                f'RESOLVED_MANIFEST_PROJECT_COUNT=1 SELECTED_HEAD_COMMIT={self.COMMON}',
                'SOURCE_BRANCH_REF=refs/heads/android12-5.10-lts',
                function(text, 'die'), function(text, 'require_file'),
                'assert_git_head() { :; }',
                function(text, 'install_pinned_manifest'), function(text, 'initialize_manifest'),
                f'cd {root}/kernel',
                'if initialize_manifest; then echo INITIALIZED; else echo "NOT-INITIALIZED $?"; fi',
            ))
            return subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=30)

    def test_valid_initialization_is_accepted(self):
        result = self.run_initialize(0, self.COMMON)
        self.assertEqual((result.returncode, result.stdout), (0, 'INITIALIZED\n'), result.stderr)

    def test_failed_repo_init_is_retryable_failure(self):
        result = self.run_initialize(1, self.COMMON)
        self.assertEqual((result.returncode, result.stdout), (0, 'NOT-INITIALIZED 1\n'), result.stderr)

    def test_manifest_identity_mismatch_stops_the_build(self):
        result = self.run_initialize(0, 'b' * 40)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(result.stdout, '')
        self.assertIn('kernel/common resolved manifest identity mismatch', result.stderr)
        self.assertIn('ERROR: pinned resolved manifest identity check failed', result.stderr)


def shell_commands(text, word):
    """Logical shell commands (continuations joined) that invoke word."""
    logical = text.replace('\\\n', ' ').splitlines()
    return [line for line in logical if re.search(r'(^|[\s(|;&])' + word + r'\s+-', line)
            and not line.lstrip().startswith('#')]


class Android12NetworkBoundTests(unittest.TestCase):
    """Every network transfer in the 5.10 builder has a deadline."""

    def run_hanging(self, name, extra):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            env = clean_env(root, tool_dir(root, ('bash', 'sleep', 'timeout'), {'git': 'exec sleep 30\n'}))
            (root / 'hang.sh').write_text('exec sleep 30\n')
            text = (ROOT / 'build-gki-5.10.sh').read_text()
            script = '\n'.join(('set -Eeuo pipefail', 'SYNC_TIMEOUT=1s', f'KERNEL_DIR={root}',
                                 f'BASEBAND_GUARD_SETUP_SCRIPT={root}/hang.sh',
                                 'safe_remove_tree() { :; }', function(text, name),
                                 f'if {name} {extra}; then echo DONE; else echo "FAILED $?"; fi'))
            return subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True,
                                  timeout=20)

    def test_stalled_clone_times_out(self):
        result = self.run_hanging('git_clone_once', 'target https://example.org/repo.git')
        self.assertEqual(result.stdout, 'FAILED 124\n', result.stderr)

    def test_stalled_baseband_guard_setup_times_out(self):
        result = self.run_hanging('baseband_guard_setup_once', '')
        self.assertEqual(result.stdout, 'FAILED 124\n', result.stderr)

    def test_baseband_guard_setup_never_runs_outside_the_kernel_tree(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            env = clean_env(root, tool_dir(root, ('bash', 'pwd', 'timeout')))
            (root / 'setup.sh').write_text('pwd >> ' + str(root / 'ran-in') + '\n')
            text = (ROOT / 'build-gki-5.10.sh').read_text()
            script = '\n'.join(('set -Eeuo pipefail', 'SYNC_TIMEOUT=10s', f'KERNEL_DIR={root}/absent',
                                 f'BASEBAND_GUARD_SETUP_SCRIPT={root}/setup.sh',
                                 function(text, 'baseband_guard_setup_once'),
                                 'if baseband_guard_setup_once; then echo DONE; else echo FAILED; fi'))
            result = subprocess.run(['bash', '-c', script], cwd=root, env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.stdout, 'FAILED\n', result.stderr)
            self.assertFalse((root / 'ran-in').exists())

    def test_every_curl_transfer_is_bounded(self):
        for name in ('build-gki-5.10.sh', 'build-gki-6.6.sh'):
            commands = shell_commands((ROOT / name).read_text(), 'curl')
            self.assertTrue(commands, name)
            for command in commands:
                with self.subTest(name=name, command=command.strip()[:80]):
                    self.assertTrue('--max-time' in command or re.search(r'timeout \S+ curl', command))


class RefreshCommandTimeoutTests(unittest.TestCase):
    """A stalled refresh command fails as RefreshError instead of hanging."""

    def test_stalled_command_raises_refresh_error(self):
        from unittest import mock
        from tools import refresh_android12_components as android12
        from tools import refresh_android15_6_6_components as android15
        sleep = shutil.which('sleep')
        for module in (android12, android15):
            with self.subTest(module=module.__name__):
                with mock.patch.object(module, 'COMMAND_TIMEOUT', 0.2, create=True), \
                        self.assertRaisesRegex(module.RefreshError, 'timed out'):
                    module.run([sleep, '5'])


class Android12CcacheEvidenceTests(unittest.TestCase):
    """The 5.10 compiler-cache record is published whole or not at all."""

    def run_writer(self, size_limit=None):
        directory = tempfile.mkdtemp(dir=os.environ['TMPDIR'])
        self.addCleanup(shutil.rmtree, directory)
        root = pathlib.Path(directory)
        ccache = root / 'ccache'
        ccache.write_text('#!' + shutil.which('bash') + '\ncase "$1" in\n'
                          '--version) echo "ccache version 4.0";;\n'
                          '--print-stats) printf "cache_miss\\t7\\ndirect_cache_hit\\t0\\npreprocessed_cache_hit\\t0\\n";;\n'
                          '--show-config) printf "(environment) cache_dir = %s\\n(environment) temporary_dir = %s\\n'
                          '(environment) base_dir = %s\\n(default) compiler_check = content\\n(default) hash_dir = false\\n" '
                          '"$CCACHE_DIR" "$EXPECTED_TEMP" "$HOME";;\nesac\n')
        ccache.chmod(0o700)
        for name in ('build', 'cache', 'cache-tmp', 'workspace'):
            (root / name).mkdir()
        env = clean_env(root, tool_dir(root, ('bash', 'python3')))
        env.update(CCACHE_DIR=str(root / 'cache'), EXPECTED_TEMP=str(root / 'cache-tmp'))
        output = root / 'workspace/gki-a12-test.ccache.json'
        text = (ROOT / 'build-gki-5.10.sh').read_text()
        writer = function(text, 'write_ccache_evidence').replace('/usr/bin/ccache', str(ccache))
        script = '\n'.join(('set -Eeuo pipefail', f'GKI_CCACHE_DIR={root}/cache BUILD_DIR={root}/build',
                             f'WORKSPACE={ROOT} CLANG_BIN={root}/clang CCACHE_INITIAL_STATE=empty',
                             f'CCACHE_EVIDENCE_OUTPUT={output}', function(text, 'die'),
                             function(text, 'publish_file_no_clobber'), 'CREATED_OUTPUTS=()',
                             function(text, 'claim_output'), writer,
                             f'write_ccache_evidence {root}/cache-tmp'))

        def limit():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (size_limit, size_limit))

        result = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=60,
                                preexec_fn=limit if size_limit else None)
        return result, output

    def test_complete_record_is_published(self):
        result, output = self.run_writer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(output.read_text())['stats']['cache_miss'], 7)

    def test_failed_write_leaves_no_final_record(self):
        result, output = self.run_writer(size_limit=512)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(output.exists(), 'a truncated record was left under the final name')


def heredoc(text, opener):
    return text.split(opener + " <<'PY'\n", 1)[1].split('\nPY\n', 1)[0] + '\n'


class Android15OutputPublicationTests(unittest.TestCase):
    """The 6.6 archive and provenance never appear partially written under their final names."""

    BUILD = (ROOT / 'build-gki-6.6.sh').read_text()

    def package(self, size_limit=None):
        directory = tempfile.mkdtemp(dir=os.environ['TMPDIR'])
        self.addCleanup(shutil.rmtree, directory)
        root = pathlib.Path(directory)
        (root / 'package').mkdir()
        (root / 'package/Image').write_bytes(os.urandom(256 * 1024))
        (root / 'package/anykernel.sh').write_text('# synthetic\n')
        output = root / 'gki-a15-test.zip'
        writer = root / 'writer.py'
        writer.write_text(heredoc(self.BUILD, 'python3 - "$ANYKERNEL_DIR"'))

        def limit():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (size_limit, size_limit))

        result = subprocess.run([shutil.which('python3'), '-I', str(writer), str(root / 'package')],
                                env={'PACKAGE_ZIP': str(output), 'SOURCE_DATE_EPOCH': '1787585936'},
                                capture_output=True, text=True, timeout=60,
                                preexec_fn=limit if size_limit else None)
        return result, root, output

    def test_complete_archive_is_published(self):
        import zipfile
        result, root, output = self.package()
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(output) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.namelist(), ['Image', 'anykernel.sh'])
        self.assertEqual(sorted(p.name for p in root.iterdir()), ['gki-a15-test.zip', 'package', 'writer.py'])

    def test_failed_archive_write_leaves_nothing_under_output_names(self):
        result, root, output = self.package(size_limit=64 * 1024)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sorted(p.name for p in root.iterdir()), ['package', 'writer.py'])

    def test_provenance_is_written_through_the_same_replacement(self):
        body = heredoc(self.BUILD, 'python3 - "$REPO_ROOT/tools" "$BUILD_ROOT" "$ANYKERNEL_DIR/gki-provenance.json"')
        self.assertNotIn('out.write_text', body)
        self.assertNotIn('out.open', body)
        self.assertIn('with replacing(out) as stream:', body)
        end = 'partial.unlink(missing_ok=True)'
        helper = body[body.index('@contextlib.contextmanager'):body.index(end) + len(end)]
        namespace = {}
        exec('import contextlib, os\n' + helper, namespace)
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            target = pathlib.Path(directory) / 'record.json'
            with self.assertRaises(OSError):
                with namespace['replacing'](target) as stream:
                    stream.write(b'{"partial":')
                    raise OSError('synthetic write failure')
            self.assertEqual(list(pathlib.Path(directory).iterdir()), [])
            with namespace['replacing'](target) as stream:
                stream.write(b'{}\n')
            self.assertEqual(target.read_bytes(), b'{}\n')
            self.assertEqual(list(pathlib.Path(directory).iterdir()), [target])


class NoMountDiscoveryCleanupTests(unittest.TestCase):
    """A failed NoMount review removes the module ZIP it downloaded."""

    def setUp(self):
        import copy
        import hashlib
        from unittest import mock
        from tools import nomount_contract as contract
        from tools import nomount_refresh as refresh
        from tests.test_nomount_contract import write_module_zip
        self.contract, self.refresh, self.mock = contract, refresh, mock
        patch = mock.patch.object(refresh, 'APPROVED_COMMIT', 'e' * 40)
        patch.start()
        self.addCleanup(patch.stop)
        scratch = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(scratch.cleanup)
        self.root = pathlib.Path(scratch.name)
        new = copy.deepcopy(contract.reviewed_source_rewrite()['old'])
        new['schema_version'] = 3
        module = self.root / 'synthetic-module.zip'
        write_module_zip(module, '\n'.join(f'{k}={v}' for k, v in new['module_properties'].items()))
        self.payload = module.read_bytes()
        digest = hashlib.sha256(self.payload).hexdigest()
        new.update(module_asset_sha256=digest, module_asset_size=len(self.payload))
        new['module_build'].update(workflow_path='.github/workflows/build.yml', workflow_name='build module',
                                   artifact_digest='sha256:' + digest)
        old = copy.deepcopy(new)
        old['commit'] = ('0' if new['commit'][0] != '0' else '1') + new['commit'][1:]
        old['kernel_source_tree'] = ('0' if new['kernel_source_tree'][0] != '0' else '1') + new['kernel_source_tree'][1:]
        code = str(int(new['module_properties']['versionCode']) - 1)
        version = new['module_properties']['version'].split(' ')[0]
        name = f"NoMount-{version}-dev-{old['commit'][:7]}-{code}"
        old['module_properties'].update(version=f"{version} ({code}-{old['commit'][:7]}-dev)", versionCode=code)
        old['module_build'].update(head_sha=old['commit'], head_branch='dev', run_id=new['module_build']['run_id'] - 1,
                                   run_url=f"https://github.com/maxsteeel/nomount/actions/runs/{new['module_build']['run_id'] - 1}")
        old['module_artifact_name'] = name
        old['module_asset_path'] = f'resources/nomount/{name}.zip'
        old['module_asset_url'] = f"https://nightly.link/maxsteeel/nomount/actions/runs/{old['module_build']['run_id']}/{name}.zip"
        self.old, self.new = old, new
        self.run = {'id': new['module_build']['run_id'], 'head_sha': new['commit'], 'head_branch': new['module_build']['head_branch'],
                    'event': 'push', 'status': 'completed', 'conclusion': 'success', 'name': 'build module',
                    'path': '.github/workflows/build.yml', 'repository': {'full_name': 'maxsteeel/nomount'},
                    'head_repository': {'full_name': 'maxsteeel/nomount'}}
        self.artifact = {'id': new['module_build']['artifact_id'], 'name': new['module_artifact_name'], 'expired': False,
                         'digest': 'sha256:' + digest, 'size_in_bytes': len(self.payload),
                         'workflow_run': {'id': self.run['id'], 'head_sha': new['commit'], 'head_branch': self.run['head_branch']}}
        self.comparison = {'status': 'ahead', 'ahead_by': 1, 'behind_by': 0, 'total_commits': 1,
                           'base_commit': {'sha': old['commit']}, 'merge_base_commit': {'sha': old['commit']},
                           'commits': [{'sha': new['commit']}], 'files': [{'filename': 'kernel/src/main.c'}]}
        self.output = self.root / 'plan'

    def api(self, path):
        if path.startswith('compare/'):
            return self.comparison
        if path.startswith('actions/workflows/'):
            return {'total_count': 1, 'workflow_runs': [self.run]}
        if '/artifacts?' in path:
            return {'total_count': 1, 'artifacts': [self.artifact]}
        if path == f"actions/runs/{self.run['id']}":
            return self.run
        raise AssertionError(path)

    def discover(self, live):
        mock, contract, refresh = self.mock, self.contract, self.refresh
        with mock.patch.object(contract, 'load_contract', return_value=self.old), \
                mock.patch.object(contract, 'cached_asset'), \
                mock.patch.object(refresh, 'api', side_effect=self.api), \
                mock.patch.object(refresh, 'kernel_tree', side_effect=[self.old['kernel_source_tree'], self.new['kernel_source_tree']]), \
                mock.patch.object(refresh, 'request_bytes', return_value=self.payload):
            return refresh.discover(ROOT, self.output, mock.Mock(side_effect=live))

    def test_reviewed_asset_is_kept_for_the_returned_transition(self):
        transition = self.discover([self.new['commit']] * 2)
        self.assertEqual(transition['new'], self.new)
        self.assertEqual(self.refresh.asset_bytes(transition, self.output), self.payload)

    def test_source_movement_after_download_removes_the_asset(self):
        with self.assertRaises(self.contract.ContractError):
            self.discover([self.new['commit'], self.old['commit']])
        self.assertEqual(list(self.output.iterdir()), [])
        transition = self.discover([self.new['commit']] * 2)
        self.assertEqual(self.refresh.asset_bytes(transition, self.output), self.payload)


class SourceRewriteAtomicityTests(unittest.TestCase):
    """The SUSFS source rewrite helpers never leave a truncated kernel source file."""

    PADDING = '/* synthetic padding */\n' * 8192

    def rewrite(self, script, source, mode, size_limit):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            path = pathlib.Path(directory) / 'source.c'
            path.write_text(source)

            def limit():
                signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
                resource.setrlimit(resource.RLIMIT_FSIZE, (size_limit, size_limit))

            result = subprocess.run([shutil.which('python3'), '-I', str(ROOT / '.github/scripts' / script), str(path)] + mode,
                                    capture_output=True, text=True, timeout=60, preexec_fn=limit)
            return result, path.read_text(), sorted(p.name for p in pathlib.Path(directory).iterdir())

    def test_failed_rewrite_keeps_the_original(self):
        cases = (
            ('susfs_fake_66_smaps.py', '\t\tif (vma->vm_end > last_vma_end)\n\t\t\tsmap_gather_stats(vma, &mss, last_vma_end);\n', ['apply']),
            ('susfs_idmap_compat.py', 'i_uid_into_mnt(i_user_ns(inode), inode);\n', []),
        )
        for script, body, mode in cases:
            with self.subTest(script=script):
                source = self.PADDING + body
                result, after, names = self.rewrite(script, source, mode, 64 * 1024)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(after, source)
                self.assertEqual(names, ['source.c'])

    def test_old_rollup_guard_uses_the_same_replacement(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('apply_susfs_compat', ROOT / '.github/scripts/apply_susfs_compat.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        main = (ROOT / '.github/scripts/apply_susfs_compat.py').read_text().split('def main():', 1)[1]
        self.assertNotIn('write_text', main)
        self.assertIn('replace_text(mmu_file, guard_old_rollup(mmu_file.read_text()))', main)
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            path = pathlib.Path(directory) / 'task_mmu.c'
            path.write_text('original\n')
            path.chmod(0o640)
            from unittest import mock
            with mock.patch.object(module.os, 'replace', side_effect=OSError('synthetic failure')), \
                    self.assertRaises(OSError):
                module.replace_text(path, 'rewritten\n')
            self.assertEqual((path.read_text(), [p.name for p in pathlib.Path(directory).iterdir()]),
                             ('original\n', ['task_mmu.c']))
            module.replace_text(path, 'rewritten\n')
            self.assertEqual((path.read_text(), path.stat().st_mode & 0o777), ('rewritten\n', 0o640))


class Android12FileScanTests(unittest.TestCase):
    """A failed find never reads as "no reject" or "no residue" in the 5.10 gates."""

    TEXT = (ROOT / 'build-gki-5.10.sh').read_text()

    def run_gate(self, body, quit_status):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            find = shutil.which('find')
            fail = f'{{ echo "find: synthetic failure" >&2; exit {quit_status}; }}' if quit_status else ':'
            stubs = {'find': f'for a in "$@"; do [[ "$a" == -quit ]] && {fail}; done\nexec {find} "$@"\n',
                     'python3': 'exit 0\n', 'zip': 'exit 0\n'}
            env = clean_env(root, tool_dir(root, ('bash', 'cp', 'sort', 'touch'), stubs))
            for name in ('build', 'anykernel'):
                (root / name).mkdir()
            (root / 'Image').write_bytes(b'synthetic')
            script = '\n'.join(('set -Eeuo pipefail', f'BUILD_DIR={root}/build ANYKERNEL_DIR={root}/anykernel',
                                 f'NORMAL_IMAGE={root}/Image WORKSPACE={root} OUTPUT_ZIP={root}/out.zip OUTPUT_NAME=out.zip',
                                 'SOURCE_DATE_EPOCH=1', 'stage() { :; }', 'require_file() { :; }',
                                 'safe_remove_tree() { :; }', 'mv() { :; }', function(self.TEXT, 'die'), body))
            return subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=30)

    def test_reject_gate(self):
        gate = function(self.TEXT, 'assert_no_rejects') + 'assert_no_rejects\necho PASSED\n'
        self.assertEqual(self.run_gate(gate, 0).stdout, 'PASSED\n')
        result = self.run_gate(gate, 1)
        self.assertEqual((result.returncode, result.stdout), (1, ''))
        self.assertIn('ERROR: patch reject scan failed', result.stderr)

    def test_reject_preserver_reports_a_failed_scan(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            (root / 'tree/fs').mkdir(parents=True)
            (root / 'tree/fs/exec.c.rej').write_text('synthetic reject\n')
            find = shutil.which('find')
            for status, expected in ((0, (0, '1\n')), (1, (1, ''))):
                with self.subTest(status=status):
                    case = root / f'case-{status}'
                    case.mkdir()
                    fail = 'echo "find: synthetic failure" >&2; exit 1' if status else ':'
                    path = tool_dir(case, ('bash', 'sort', 'install', 'dirname', 'basename'),
                                    {'find': f'[[ "$*" == *-print0* ]] && {{ {fail}; }}\nexec {find} "$@"\n'})
                    output = case / 'out'
                    result = subprocess.run(['bash', str(ROOT / '.github/actions/scan-patch-rejects/scan.sh'),
                                             str(root / 'tree'), str(output)], env=clean_env(root, path),
                                            capture_output=True, text=True, timeout=30)
                    self.assertEqual((result.returncode, result.stdout), expected, result.stderr)

    def test_packaging_residue_gate(self):
        gate = function(self.TEXT, 'package_anykernel') + 'package_anykernel\necho PASSED\n'
        self.assertEqual(self.run_gate(gate, 0).stdout, 'PASSED\n')
        result = self.run_gate(gate, 1)
        self.assertEqual((result.returncode, result.stdout), (1, ''))
        self.assertIn('ERROR: packaging residue scan failed', result.stderr)


class VerifiedPublicationTests(unittest.TestCase):
    """Archives are verified before publication; a failed run removes only what it created."""

    def scratch(self):
        directory = tempfile.mkdtemp(dir=os.environ['TMPDIR'])
        self.addCleanup(shutil.rmtree, directory)
        return pathlib.Path(directory)

    def android12(self, image_bytes):
        root = self.scratch()
        tree = root / 'anykernel'
        for name in ('anykernel.sh', 'tools/ak3-core.sh'):
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_text('# synthetic\n')
        (root / 'build').mkdir()
        (root / 'workspace').mkdir()
        (root / 'Image').write_bytes(b'synthetic kernel image')
        text = (ROOT / 'build-gki-5.10.sh').read_text()
        main = function(text, 'main')
        sequence = main[main.index('  package_anykernel\n'):main.index('  write_provenance_manifest\n')]
        names = [n for n in ('claim_output', 'publish_flash_archive') if '\n' + n + '() {' in text]
        script = '\n'.join(['set -Eeuo pipefail', 'CREATED_OUTPUTS=()',
                             f'BUILD_DIR={root}/build ANYKERNEL_DIR={tree} NORMAL_IMAGE={root}/Image WORKSPACE={root}/workspace',
                             f'OUTPUT_NAME=gki-a12-test.zip OUTPUT_ZIP={root}/workspace/gki-a12-test.zip',
                             'SOURCE_DATE_EPOCH=1787585936', 'stage() { :; }',
                             'safe_remove_tree() { rm -rf -- "$1"; }', 'python3() { if [[ "$1" == */gki_archive_provenance.py ]]; then return 0; fi; command python3 "$@"; }',
                             function(text, 'die'), function(text, 'require_file'),
                             function(text, 'package_anykernel'), function(text, 'verify_flash_archive')]
                            + [function(text, n) for n in names] + [sequence, 'echo PUBLISHED'])
        # Replace the image after packaging so the archive payload check fails.
        script = script.replace('verify_flash_archive "${BUILD_DIR}/${OUTPUT_NAME}"',
                                f'printf %s {image_bytes!r} > {root}/Image\n  verify_flash_archive "${{BUILD_DIR}}/${{OUTPUT_NAME}}"')
        script = script.replace('  verify_flash_archive\n', f'  printf %s {image_bytes!r} > {root}/Image\n  verify_flash_archive\n')
        env = clean_env(root, tool_dir(root, ('bash', 'cp', 'find', 'sort', 'touch', 'zip', 'mv', 'rm', 'python3')))
        result = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=60)
        return result, root / 'workspace/gki-a12-test.zip'

    def test_android12_publishes_only_a_verified_archive(self):
        result, output = self.android12('synthetic kernel image')
        self.assertEqual(result.stdout, 'PUBLISHED\n', result.stderr)
        self.assertTrue(output.is_file())
        result, output = self.android12('changed after packaging')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ZIP payload differs', result.stderr)
        self.assertFalse(output.exists(), 'an unverified archive was published')

    def android15(self, complete):
        root = self.scratch()
        tree = root / 'anykernel'
        names = ['Image', 'anykernel.sh', 'META-INF/com/google/android/update-binary',
                 'META-INF/com/google/android/updater-script', 'tools/ak3-core.sh', 'tools/busybox', 'tools/magiskboot']
        for name in names if complete else names[:2]:
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_text('# synthetic\n')
        (root / 'build').mkdir()
        (root / 'out').mkdir()
        text = (ROOT / 'build-gki-6.6.sh').read_text()
        segment = text[text.index('export OUTPUT_ZIP'):text.index('\nPACKAGE_SHA256=')]
        claim = function(text, 'claim_output') if '\nclaim_output() {' in text else ''
        script = '\n'.join(('set -Eeuo pipefail', 'CREATED_OUTPUTS=()', claim,
                             f'ANYKERNEL_DIR={tree} REPO_ROOT={root} SOURCE_DATE_EPOCH=1787585936',
                             f'OUTPUT_ZIP={root}/out/gki-a15-test.zip PACKAGE_ZIP={root}/build/gki-a15-test.zip',
                             'export SOURCE_DATE_EPOCH', segment, 'echo PUBLISHED'))
        env = clean_env(root, tool_dir(root, ('bash', 'python3', 'unzip')))
        result = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=60)
        return result, root / 'out/gki-a15-test.zip'

    def test_android15_publishes_only_a_verified_archive(self):
        result, output = self.android15(True)
        self.assertEqual(result.stdout.splitlines()[-1], 'PUBLISHED', result.stderr)
        self.assertTrue(output.is_file())
        result, output = self.android15(False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('package entries missing', result.stderr)
        self.assertFalse(output.exists(), 'an unverified archive was published')

    def run_cleanup(self, script_name, cleanup_name, extra):
        root = self.scratch()
        (root / 'pre-existing.json').write_text('kept\n')
        text = (ROOT / script_name).read_text()
        script = '\n'.join(('set -Eeuo pipefail', 'BUILD_OWNED=0 BUILD_DIR_OWNED=0 BUILD_DIR= BUILD_ROOT=',
                             'CREATED_OUTPUTS=()', function(text, 'die') if 'die() {' in text else '',
                             function(text, 'claim_output'), function(text, cleanup_name),
                             f'trap {cleanup_name} EXIT',
                             f'claim_output {root}/created.zip', f'echo partial > {root}/created.zip',
                             f'claim_output {root}/created.json', extra))
        result = subprocess.run(['bash', '-c', script], env=clean_env(root, tool_dir(root, ('bash', 'rm'))),
                                cwd=root, capture_output=True, text=True, timeout=30)
        return result, root

    def test_failed_run_removes_only_its_own_outputs(self):
        for script_name, cleanup_name in (('build-gki-5.10.sh', 'cleanup_build_dir'), ('build-gki-6.6.sh', 'cleanup')):
            with self.subTest(script=script_name):
                result, root = self.run_cleanup(script_name, cleanup_name, 'false')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(sorted(p.name for p in root.iterdir() if p.is_file()), ['pre-existing.json'])
                result, root = self.run_cleanup(script_name, cleanup_name, 'claim_output "${PWD}/pre-existing.json"')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('refusing to overwrite existing output', result.stderr)
                self.assertEqual((root / 'pre-existing.json').read_text(), 'kept\n')
                result, root = self.run_cleanup(script_name, cleanup_name, 'true')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((root / 'created.zip').exists())


class Android15RepeatBuildTests(unittest.TestCase):
    """A second direct 6.6 build into the same output directory is not blocked by the first one's outputs."""

    OUTPUTS = ('gki-a15-6.6.144.zip', 'gki-a15-6.6.144.provenance.json', 'gki-a15-6.6.144.compiled-config.json',
               'gki-a15-6.6.144.resolved-manifest.xml', 'gki-a15-6.6.144.cache-correctness.json',
               'gki-a15-6.6.144.zip.partial', 'source-integration/bakasu-source.json')

    def test_previous_outputs_are_ignored_by_git(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            env = clean_env(root, tool_dir(root, ('git',)))
            subprocess.run(['git', 'init', '-q', str(root / 'repo')], check=True, env=env)
            shutil.copyfile(ROOT / '.gitignore', root / 'repo/.gitignore')
            for name in self.OUTPUTS:
                (root / 'repo' / name).parent.mkdir(parents=True, exist_ok=True)
                (root / 'repo' / name).write_text('previous run\n')
            status = subprocess.run(['git', '-C', str(root / 'repo'), 'status', '--porcelain', '--untracked-files=all'],
                                    check=True, env=env, capture_output=True, text=True).stdout
            self.assertEqual(status, '?? .gitignore\n')

    def test_previous_outputs_are_removed_before_a_new_build(self):
        text = (ROOT / 'build-gki-6.6.sh').read_text()
        start = text.index('rm -f -- "$OUTPUT_ZIP"')
        block = text[start:text.index('\n[[ -f "$CACHE_CORRECTNESS_TOOL"', start)]
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            out = root / 'out'
            for name in self.OUTPUTS[:5] + ('gki-a15-6.6.144.cache-correctness.comparison.json',
                                            'source-integration/bakasu-source.json', 'unrelated.txt'):
                (out / name).parent.mkdir(parents=True, exist_ok=True)
                (out / name).write_text('previous run\n')
            names = {'OUTPUT_ZIP': 'zip', 'OUTPUT_PROVENANCE': 'provenance.json', 'OUTPUT_CONFIG': 'compiled-config.json',
                     'OUTPUT_MANIFEST': 'resolved-manifest.xml', 'CACHE_CORRECTNESS_OUTPUT': 'cache-correctness.json',
                     'RUNTIME_VALIDATION_TEMPLATE': 'runtime-validation-template.json',
                     'PSTORE_AUDIT_TEMPLATE': 'pstore-audit-template.json', 'BBG_SOURCE_CONTRACT': 'bbg-source-contract.json',
                     'BBG_RUNTIME_TEMPLATE': 'bbg-runtime-template.json'}
            assignments = ' '.join(f'{k}={out}/gki-a15-6.6.144.{v}' for k, v in names.items())
            script = f'set -Eeuo pipefail\nOUTPUT_DIR={out} {assignments}\n{block}\nmkdir -m 700 "$OUTPUT_DIR/source-integration"\n'
            result = subprocess.run(['bash', '-c', script], env=clean_env(root, tool_dir(root, ('bash', 'rm', 'mkdir'))),
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(sorted(p.relative_to(out).as_posix() for p in out.rglob('*')),
                             ['source-integration', 'unrelated.txt'])


class SourceIntegrationRecordTests(unittest.TestCase):
    """The source-integration record covers files the integration added without changing diff_sha256."""

    def test_untracked_sources_are_recorded_beside_the_unchanged_diff(self):
        from tools import refresh_source_contract as contract
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_AUTHOR_NAME='Fixture',
                       GIT_AUTHOR_EMAIL='fixture@example.org', GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.org')
            repo = root / 'common'
            subprocess.run(['git', 'init', '-q', str(repo)], check=True, env=env)
            (repo / 'Makefile').write_text('all:\n')
            subprocess.run(['git', '-C', str(repo), 'add', 'Makefile'], check=True, env=env)
            subprocess.run(['git', '-C', str(repo), 'commit', '-q', '-m', 'base'], check=True, env=env)
            from unittest import mock
            with mock.patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}):
                clean = contract.repository_state(repo)
                (repo / 'fs').mkdir()
                (repo / 'fs/susfs.c').write_text('/* synthetic */\n')
                added = contract.repository_state(repo)
                (repo / 'fs/susfs.c').write_text('/* synthetic, changed */\n')
                changed = contract.repository_state(repo)
            self.assertEqual(clean['diff_sha256'], added['diff_sha256'])
            self.assertEqual(added['diff_sha256'], changed['diff_sha256'])
            self.assertEqual(len({clean['untracked_sha256'], added['untracked_sha256'], changed['untracked_sha256']}), 3)
            self.assertEqual(set(changed), {'commit', 'diff_sha256', 'untracked_sha256'})


class Android12RepoLauncherTests(unittest.TestCase):
    """5.10 runs only the pinned repo launcher that the 6.6 profile pins."""

    TEXT = (ROOT / 'build-gki-5.10.sh').read_text()

    def test_pin_matches_the_android15_profile(self):
        from tools import refresh_android12_components as android12
        profile = json.loads((ROOT / '.github/config/android15-6.6.json').read_text())['repo_launcher']
        self.assertEqual(android12.one_assignment(self.TEXT, 'REPO_LAUNCHER_COMMIT'), profile['commit'])
        self.assertEqual(android12.one_assignment(self.TEXT, 'REPO_LAUNCHER_SHA256'), profile['sha256'])
        self.assertIn('retry_network "repo launcher download" download_repo_launcher\n', function(self.TEXT, 'setup_build_environment'))
        self.assertNotIn('git-repo-downloads', self.TEXT)

    def download(self, payload, pinned):
        import base64
        import hashlib
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            encoded = base64.b64encode(payload).decode()
            env = clean_env(root, tool_dir(root, ('bash', 'base64', 'sha256sum', 'awk', 'chmod', 'mv', 'rm', 'timeout'),
                                           {'curl': f'printf %s {encoded}\n'}))
            digest = hashlib.sha256(payload).hexdigest() if pinned else 'f' * 64
            script = '\n'.join(('set -Eeuo pipefail', f'REPO_BIN={root}/repo REPO_LAUNCHER_COMMIT={"a" * 40}',
                                 f'REPO_LAUNCHER_SHA256={digest}', function(self.TEXT, 'download_repo_launcher'),
                                 'if download_repo_launcher; then echo VERIFIED; else echo "REJECTED $?"; fi'))
            result = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=30)
            repo = root / 'repo'
            return result.stdout, repo.exists() and repo.read_bytes(), sorted(p.name for p in root.iterdir())

    def test_only_a_launcher_matching_the_pin_is_installed(self):
        stdout, installed, names = self.download(b'#!/bin/sh\n# synthetic launcher\n', True)
        self.assertEqual((stdout, installed), ('VERIFIED\n', b'#!/bin/sh\n# synthetic launcher\n'))
        stdout, installed, names = self.download(b'#!/bin/sh\n# substituted launcher\n', False)
        self.assertEqual((stdout, installed), ('REJECTED 1\n', False))
        self.assertNotIn('repo.download', names)


class Android15CacheSeedTests(unittest.TestCase):
    """Seeding from the kernel cache keeps the repo tool revision chosen by repo init."""

    def test_cache_seed_keeps_the_pinned_repo_tool(self):
        text = (ROOT / 'build-gki-6.6.sh').read_text()
        start = text.index('if [[ -d "$KERNEL_CACHE/.repo"')
        block = text[start:text.index('\nfi\n', start) + 4]
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            cache, kernel = root / 'cache', root / 'kernel'
            for base, marker in ((cache, 'cache'), (kernel, 'pinned')):
                (base / '.repo/repo').mkdir(parents=True)
                (base / '.repo/repo/repo').write_text(marker + ' repo tool\n')
                (base / '.repo/manifests').mkdir(parents=True)
            (cache / '.repo/manifests/default.xml').write_text('<manifest/>\n')
            (cache / 'common').mkdir()
            (cache / 'common/Makefile').write_text('cached\n')
            (kernel / 'stale.txt').write_text('stale\n')
            script = f'set -Eeuo pipefail\nKERNEL_CACHE={cache} KERNEL_DIR={kernel}\n{block}'
            result = subprocess.run(['bash', '-c', script], env=clean_env(root, tool_dir(root, ('bash', 'rsync'))),
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((kernel / '.repo/repo/repo').read_text(), 'pinned repo tool\n')
            self.assertEqual((kernel / 'common/Makefile').read_text(), 'cached\n')
            self.assertEqual((kernel / '.repo/manifests/default.xml').read_text(), '<manifest/>\n')
            self.assertFalse((kernel / 'stale.txt').exists())


class Android15PreflightTests(unittest.TestCase):
    """Every host tool the 6.6 builder runs before compiling is required at preflight."""

    def test_missing_tools_fail_at_preflight(self):
        text = (ROOT / 'build-gki-6.6.sh').read_text()
        loop = re.search(r'\nfor tool in ([a-z0-9 ]+); do\n  require_command "\$tool"\ndone\n', text)
        # rsync is needed late; cat, date, find and sleep run after the source sync.
        for missing in ('rsync', 'cat', 'date', 'find', 'sleep'):
            with self.subTest(tool=missing), tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
                root = pathlib.Path(directory)
                stubs = {name: 'exit 0\n' for name in loop.group(1).split() if name != missing}
                stubs.pop('bash', None)
                env = clean_env(root, tool_dir(root, ('bash',), stubs))
                script = ('set -Eeuo pipefail\n' + function(text, 'require_command') + loop.group(0)
                          + 'echo PREFLIGHT-PASSED\n')
                result = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f'required command is missing: {missing}', result.stderr)

    def test_frozen_calibration_from_another_month_fails_before_sources(self):
        text = (ROOT / 'build-gki-6.6.sh').read_text()
        start = text.index('CALIBRATION_STATE="$(json_value candidate_calibration.status)"')
        block = text[start:text.index('\nesac\n', start) + 6]
        stub = ('json_value() { case "$1" in candidate_calibration.status) echo frozen ;; '
                'candidate_calibration.build_epoch) echo 1793852400 ;; esac; }\n')
        for epoch, status in (('1796444400', 1), ('1793852400', 0)):
            with self.subTest(epoch=epoch):
                result = subprocess.run(['bash', '-c', 'set -Eeuo pipefail\n' + stub + block + 'echo CASE-PASSED\n'],
                                        env=dict(os.environ, SOURCE_DATE_EPOCH=epoch),
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, status, result.stderr)
                if status:
                    self.assertIn('Wild build month requires recalibration', result.stderr)
                    self.assertNotIn('CASE-PASSED', result.stdout)

    def test_unreadable_target_config_reaches_the_identity_guard(self):
        text = (ROOT / 'build-gki-6.6.sh').read_text()
        block = text[text.index('readarray -t CONFIG_IDENTITY'):text.index('PINNED_MANIFEST="$REPO_ROOT/')]
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            config = pathlib.Path(directory) / 'config.json'
            for content in ('{}', 'not json'):
                with self.subTest(content=content):
                    config.write_text(content)
                    result = subprocess.run(['bash', '-c', 'set -Eeuo pipefail\n' + block],
                                            env=dict(os.environ, TARGET_CONFIG=str(config)),
                                            capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn('malformed selected source/version/manifest identity', result.stderr)
                    self.assertNotIn('unbound variable', result.stderr)

    def test_missing_cache_reference_snapshot_fails_before_validation(self):
        text = (ROOT / 'build-gki-6.6.sh').read_text()
        start = text.index('\nfor tool in ')
        end = text.index('python3 "$REPO_ROOT/tools/gki_6_6_contract.py" "${SOURCE_CONTRACT_ARGS[@]}" validate')
        loop = re.search(r'\nfor tool in ([a-z0-9 ]+); do\n', text)
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            stubs = {name: 'exit 0\n' for name in loop.group(1).split()}
            stubs['python3'] = 'echo 1700000000\n'
            stubs['git'] = 'exit 0\n'
            env = clean_env(root, tool_dir(root, ('bash',), stubs))
            files = {name: root / name for name in ('TARGET_CONFIG', 'PINNED_MANIFEST', 'NOMOUNT_CONTRACT',
                                                    'NOMOUNT_CONTRACT_TOOL')}
            for path in files.values():
                path.write_text('{}')
            variables = {name: str(path) for name, path in files.items()}
            variables.update(REPO_ROOT=str(ROOT), SOURCE_ONLY='0',
                             GKI_CACHE_REFERENCE_SNAPSHOT=str(root / 'absent.json'))
            script = ('set -Eeuo pipefail\n' + function(text, 'require_command')
                      + 'reject_git_credentials() { :; }\n' + text[start:end] + 'echo VALIDATION-REACHED\nfi\n')
            result = subprocess.run(['bash', '-c', script], env=dict(env, **variables),
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn('cache reference snapshot is missing', result.stderr)
            self.assertNotIn('VALIDATION-REACHED', result.stdout)


class CalibrationEmitTests(unittest.TestCase):
    """A calibration result that fails validation is not left at the output path."""

    def test_rejected_result_is_removed(self):
        from unittest import mock
        from tools import bakasu_workflow as workflow
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            profile = root / workflow.PROFILE
            profile.parent.mkdir(parents=True)
            profile.write_text(json.dumps({key: {} for key in (
                'build_identity', 'dependencies', 'droidspaces_contract', 'kernelsu_identity',
                'official_toolchain', 'resolved_manifest')} | {'build_profile': {'nomount_requested_value': 'y'}}))
            source = root / 'source'
            source.mkdir()
            (source / 'bakasu-pin-integrity.json').write_text('{}')
            inventory = root / 'inventory.json'
            inventory.write_text(json.dumps({'build_identity': {}, 'config_sha256': '0' * 64}))
            image = root / 'Image'
            image.write_bytes(b'image')
            output = root / 'calibration.json'
            stubs = dict(load_bound_plan=mock.Mock(return_value={'base_repository_commit': 'b' * 40,
                                                                 'susfs_patches': []}),
                         validate_plan=mock.Mock(), calibration_state=mock.Mock(return_value='pending'),
                         nomount_identity=mock.Mock(return_value={}),
                         selected_source_identity=mock.Mock(return_value={}),
                         parse_calibration=mock.Mock(side_effect=ValueError('rejected calibration')))
            environment = dict(GKI_REFRESH_PLAN_FILE=str(root / 'plan.json'),
                               GKI_REFRESH_PLAN_SHA256='0' * 64, GITHUB_RUN_ID='1')
            with mock.patch.multiple(workflow.refresh, **stubs), \
                    mock.patch.multiple(workflow.bakasu_contract, load_source_evidence=mock.Mock(return_value={}),
                                        selected_source=mock.Mock(return_value={})), \
                    mock.patch.object(workflow.subprocess, 'check_output', return_value='a' * 40), \
                    mock.patch.dict(os.environ, environment), \
                    self.assertRaisesRegex(ValueError, 'rejected calibration'):
                workflow.emit(root, source, inventory, image, output)
            self.assertFalse(output.exists())


class RefreshDiscoverAssetTests(unittest.TestCase):
    """A failed refresh review removes the NoMount ZIP it downloaded and keeps older ones."""

    def test_failed_review_removes_only_its_own_zip(self):
        from unittest import mock
        from tools import refresh_android12_components as a12
        from tools import refresh_android15_6_6_components as a15
        cases = ((a15, '.github/config/android15-6.6.json', {'validate_config': mock.Mock()},
                  'load_contract', a15.susfs_patch_contract),
                 (a12, 'build-gki-5.10.sh', {'validate_root': mock.Mock()}, 'assert_resolved_manifest_exact', a12))
        for tool, first, stubs, failing, owner in cases:
            with self.subTest(tool=tool.__name__), tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
                root = pathlib.Path(directory)
                (root / first).parent.mkdir(parents=True, exist_ok=True)
                (root / first).write_text('{}')
                output = root / 'review' / 'plan.json'
                output.parent.mkdir()
                older = output.parent / 'NoMount-older.zip'
                older.write_bytes(b'older')
                reviewed = output.parent / 'NoMount-reviewed.zip'

                def nomount(*args):
                    reviewed.write_bytes(b'reviewed')
                    return {'old': {'commit': 'a'}, 'new': {'commit': 'b'}}

                patches = [mock.patch.object(tool, 'ensure_disk_backed'),
                           mock.patch.object(tool.nomount_refresh, 'discover', side_effect=nomount),
                           mock.patch.object(owner, failing, side_effect=tool.RefreshError('injected later failure'))]
                patches += [mock.patch.object(tool, name, value) for name, value in stubs.items()]
                if tool is a12:
                    patches += [mock.patch.object(a12.bakasu_contract, 'active_selection'),
                                mock.patch.object(a12.susfs_patch_contract, 'load_contract')]
                for patch in patches:
                    patch.start()
                    self.addCleanup(patch.stop)
                with self.assertRaisesRegex(tool.RefreshError, 'injected later failure'):
                    tool.discover(root / first, root / 'audit', output)
                self.assertFalse(reviewed.exists())
                self.assertEqual(older.read_bytes(), b'older')


class Android15StorageParentTests(unittest.TestCase):
    """The 6.6 storage checks measure the nearest existing parent of a path that does not exist yet."""

    def run_check(self, name, path):
        text = (ROOT / 'build-gki-6.6.sh').read_text()
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            seen = root / 'seen'
            df = (f'printf "%s\\n" "${{@: -1}}" >> {seen}\n'
                  'printf "Filesystem Type 1K-blocks Used Available Capacity Mounted\\n'
                  '/dev/vda1 ext4 9 9 999999999 1%% /\\n"\n')
            stubs = {'df': df, 'findmnt': 'echo /dev/vda1 ext4\n', 'realpath': 'echo /dev/vda1\n'}
            env = clean_env(root, tool_dir(root, ('bash', 'awk'), stubs))
            script = ('set -Eeuo pipefail\n' + function(text, name)
                      + f'{name} "$1" 1\necho CHECK-DONE\n')
            try:
                result = subprocess.run(['bash', '-c', script, 'check', path], cwd=root, env=env,
                                        capture_output=True, text=True, timeout=10)
            except subprocess.TimeoutExpired:
                self.fail(f'{name} did not finish for {path}')
            return result, seen.read_text().split()

    def test_missing_paths_resolve_to_an_existing_parent(self):
        absent_top = '/gki-absent-' + os.urandom(8).hex()
        for name in ('require_disk_backed', 'require_free_space'):
            for path, parent in ((absent_top + '/zyc18', '/'), ('missing/zyc18', '.'), ('missing', '.')):
                with self.subTest(function=name, path=path):
                    result, seen = self.run_check(name, path)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('CHECK-DONE', result.stdout)
                    self.assertEqual(seen[0], parent)


class Android12PreflightTests(unittest.TestCase):
    """5.10 host tools needed later in the build are required before the build directory exists."""

    TOOLS = ('awk', 'base64', 'cat', 'chmod', 'cmake', 'cmp', 'cp', 'curl', 'date', 'dd', 'df', 'dirname',
             'env', 'find', 'findmnt', 'flock', 'gcc', 'git', 'grep', 'ln', 'make', 'mkdir', 'mktemp', 'mv',
             'nproc', 'patch', 'perl', 'python3', 'readlink', 'realpath', 'rm', 'rsync', 'sed', 'sh',
             'sha256sum', 'sleep', 'sort', 'tail', 'tar', 'tee', 'timeout', 'touch', 'which', 'zip')

    def run_main(self, missing, setup=None):
        text = (ROOT / 'build-gki-5.10.sh').read_text()
        defined = re.findall(r'^([a-z_][a-z0-9_]*)\(\) [{(]$', text, re.M)
        stubs = ''.join(f'{name}() {{ :; }}\n' for name in defined
                        if name not in ('die', 'require_command', 'main', 'prepare_build_dir'))
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            ccache = root / 'ccache'
            ccache.mkdir(mode=0o700)
            tools = {name: 'exit 0\n' for name in self.TOOLS if name != missing}
            tools['git'] = f'echo {ROOT}\n'
            env = clean_env(root, tool_dir(root, ('bash',), tools))
            ccache_binary = root / 'usr-bin-ccache'
            if missing != 'ccache':
                ccache_binary.write_text('#!/bin/sh\nexit 0\n')
                ccache_binary.chmod(0o755)
            script = ('set -Eeo pipefail\n' + function(text, 'die') + function(text, 'require_command')
                      + stubs + 'prepare_build_dir() { echo BUILD-DIR-REACHED; exit 0; }\n'
                      + function(text, 'main').replace('/usr/bin/ccache', str(ccache_binary)) + 'main\n')
            variables = dict(SOURCE_ONLY='0', GKI_CCACHE_DIR=str(ccache), GKI_CCACHE_EXPECT_EMPTY='true',
                             FEATURE_SET='FULL', LTO_MODE='full', WORKSPACE=str(ROOT))
            variables.update({name: str(root / name) for name in (
                'OUTPUT_ZIP', 'OUTPUT_PROVENANCE', 'CACHE_CORRECTNESS_OUTPUT', 'CCACHE_EVIDENCE_OUTPUT',
                'RUNTIME_VALIDATION_TEMPLATE', 'PSTORE_AUDIT_TEMPLATE', 'BBG_SOURCE_CONTRACT',
                'BBG_RUNTIME_TEMPLATE')})
            if setup:
                variables.update(setup(root))
            return subprocess.run(['bash', '-c', script], env=dict(env, **variables),
                                  capture_output=True, text=True, timeout=30)

    def test_complete_host_reaches_the_build_directory(self):
        result = self.run_main(None)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'BUILD-DIR-REACHED')

    def test_missing_late_tools_fail_before_the_build_directory(self):
        for tool in ('cmake', 'gcc', 'make', 'nproc', 'rsync', 'zip', 'patch', 'curl', 'dd',
                     'cat', 'perl', 'sh', 'tar', 'which'):
            with self.subTest(tool=tool):
                result = self.run_main(tool)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f'required command is missing: {tool}', result.stderr)
                self.assertNotIn('BUILD-DIR-REACHED', result.stdout)

    def test_missing_ccache_fails_before_the_build_directory(self):
        result = self.run_main('ccache')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('ccache is required; refusing uncached fallback', result.stderr)
        self.assertNotIn('BUILD-DIR-REACHED', result.stdout)

    def test_cache_reference_snapshot_is_checked_before_the_build_directory(self):
        def missing(root):
            return {'GKI_CACHE_REFERENCE_SNAPSHOT': str(root / 'absent.json')}

        def leftover(root):
            (root / 'reference.json').write_text('{}')
            (root / 'out.cache-correctness.comparison.json').write_text('{}')
            return {'GKI_CACHE_REFERENCE_SNAPSHOT': str(root / 'reference.json'),
                    'CACHE_CORRECTNESS_OUTPUT': str(root / 'out.cache-correctness.json')}

        for setup, message in ((missing, 'required file is missing: '),
                               (leftover, 'refusing to overwrite existing output: ')):
            with self.subTest(case=setup.__name__):
                result = self.run_main(None, setup)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(message, result.stderr)
                self.assertNotIn('BUILD-DIR-REACHED', result.stdout)


if __name__ == '__main__':
    unittest.main()
