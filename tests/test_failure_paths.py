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
                             function(text, 'publish_file_no_clobber'), writer,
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
                                env={'OUTPUT_ZIP': str(output), 'SOURCE_DATE_EPOCH': '1787585936'},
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


if __name__ == '__main__':
    unittest.main()
