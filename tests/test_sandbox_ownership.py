#!/usr/bin/env python3
"""Harmless real wrapper entry probes: no kernel entry point is reached."""
import hashlib
import os
import pathlib
import subprocess
import tempfile
import unittest

try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]


class SandboxOwnershipTest(unittest.TestCase):
    def test_explicit_github_file_binding(self):
        for name in ('run-gki-5.10-sandbox.sh', 'run-gki-6.6-sandbox.sh'):
            source = (ROOT / 'tools' / name).read_text()
            block = source.split('# Explicit public-API credential:', 1)[1].split('PATCH_REJECT_ARGS=()', 1)[0]
            block = block[block.index('GITHUB_CREDENTIAL_ARGS=()'):]
            self.assertIn('"${GITHUB_CREDENTIAL_ARGS[@]}"', source)
            self.assertGreater(source.index('"${GITHUB_CREDENTIAL_ENV_ARGS[@]}"'), source.index('--clearenv'))
            self.assertIn('--unshare-all', source)
            self.assertIn('--setenv GITHUB_TOKEN ""', source)
            with tempfile.TemporaryDirectory() as directory:
                path = pathlib.Path(directory) / 'synthetic-token'
                path.write_text('synthetic_token_123')
                path.chmod(0o600)
                env = dict(os.environ)
                env.pop('GKI_GITHUB_TOKEN_FILE', None)
                script = 'set -eu; fail(){ echo "invalid" >&2; exit 1; };\n' + block
                show = '\nprintf "%s\n" "${GITHUB_CREDENTIAL_ARGS[@]}" "${GITHUB_CREDENTIAL_ENV_ARGS[@]}"'
                def run():
                    return subprocess.run(['bash', '-c', script + show], env=env, capture_output=True, text=True)
                result = run()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), '')
                env['GKI_GITHUB_TOKEN_FILE'] = str(path)
                result = run()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ['--ro-bind', str(path), '/run/gki-github-token',
                    '--setenv', 'GKI_GITHUB_TOKEN_FILE', '/run/gki-github-token'])
                self.assertNotIn('synthetic_token_123', result.stdout + result.stderr)
                path.chmod(0o644)
                self.assertNotEqual(run().returncode, 0)
                env['GKI_GITHUB_TOKEN_FILE'] = ''
                self.assertNotEqual(run().returncode, 0)

    def test_calibration_result_lands_at_the_requested_path(self):
        for name, bind, env_args in (('run-gki-5.10-sandbox.sh', 'RESULT_BIND_ARGS', 'CALIBRATION_ENV_ARGS'),
                                     ('run-gki-6.6-sandbox.sh', 'RESULT_ARGS', 'CALIBRATION_ARGS')):
            with self.subTest(launcher=name), tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
                text = (ROOT / 'tools' / name).read_text()
                constants = ''.join(line + '\n' for line in text.splitlines()
                                    if line.startswith('readonly SANDBOX_RESULT'))
                start = text.index('if [[ -n "${GKI_CALIBRATION_RESULT_FILE:-}" ]]; then')
                block = text[start:text.index('\nfi\n', start) + 4]
                root = pathlib.Path(directory)
                plan = root / 'plan.json'
                plan.write_text('{}')
                requested = root / 'out' / 'android15-review.json'
                requested.parent.mkdir()
                script = ('set -Eeuo pipefail\nfail() { echo "ERROR: $*" >&2; exit 1; }\n'
                          'disk() { :; }\nreject_ram_backed() { :; }\n' + constants
                          + f'BOUND_PLAN_COPY={root}/bound-plan\nSANDBOX_PLAN=/review/plan.json\n' + block
                          + f'printf "%s\\n" "${{{bind}[@]}}" "${{{env_args}[@]}}"\n')
                env = dict(os.environ, GKI_CALIBRATION_RESULT_FILE=str(requested), GKI_REFRESH_PLAN_FILE=str(plan),
                           GKI_REFRESH_PLAN_SHA256=hashlib.sha256(b'{}').hexdigest())
                result = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                args = result.stdout.splitlines()
                source, target = args[args.index('--bind') + 1:args.index('--bind') + 3]
                inner = args[args.index('GKI_CALIBRATION_RESULT_FILE') + 1]
                self.assertTrue(inner.startswith(target + '/'), inner)
                self.assertEqual(pathlib.Path(source) / inner[len(target) + 1:], requested)

    def test_synthetic_bwrap_readonly_access(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'synthetic-token'
            path.write_text('synthetic_token_123')
            path.chmod(0o600)
            probe = """import os
p = os.environ['GKI_GITHUB_TOKEN_FILE']
assert open(p).read() == 'synthetic_token_123'
assert 'GH_TOKEN' not in os.environ and 'GITHUB_TOKEN' not in os.environ
try:
    open(p, 'w')
except OSError as error:
    assert error.errno == 30
else:
    raise AssertionError('credential binding writable')
"""
            result = subprocess.run(['bwrap', '--die-with-parent', '--unshare-all', '--share-net',
                '--ro-bind', '/usr', '/usr', '--symlink', 'usr/lib', '/lib',
                '--symlink', 'usr/lib', '/lib64', '--dir', '/run',
                '--ro-bind', str(path), '/run/gki-github-token', '--clearenv',
                '--setenv', 'GKI_GITHUB_TOKEN_FILE', '/run/gki-github-token',
                '/usr/bin/python3', '-c', probe], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, '')

    pass

    def test_existing_roots_and_partial_setup(self):
        sources = [ROOT / p for p in ('tools/run-gki-5.10-sandbox.sh',
                   'tools/run-gki-6.6-sandbox.sh', 'build-gki-5.10.sh', 'build-gki-6.6.sh')]
        snapshot = lambda: [(p.stat().st_mode, hashlib.sha256(p.read_bytes()).hexdigest()) for p in sources]
        before = snapshot()
        for family, wrapper in ((12, sources[0]), (15, sources[1])):
            for kind in ('directory', 'symlink', 'partial'):
                with self.subTest(family=family, kind=kind), tempfile.TemporaryDirectory() as directory:
                    root = pathlib.Path(directory)
                    sandbox = root / 'sandbox'
                    cache = root / 'cache'
                    cache.mkdir()
                    victim = root / 'existing'
                    victim.mkdir()
                    sentinel = victim / 'keep'
                    sentinel.write_bytes(b'pre-existing user bytes\x00\n')
                    sentinel.chmod(0o640)
                    original = (sentinel.read_bytes(), sentinel.stat().st_mode)
                    if kind == 'directory':
                        victim.rename(sandbox)
                        sentinel = sandbox / 'keep'
                    elif kind == 'symlink':
                        sandbox.symlink_to(victim, target_is_directory=True)
                    env = dict(os.environ, GITHUB_WORKSPACE=str(ROOT), GKI_SANDBOX_ROOT=str(sandbox),
                               GKI_BUILD_OUTPUT_DIR=str(root / 'output'), GKI_CCACHE_DIR=str(cache),
                               GKI_CCACHE_EXPECT_EMPTY='true', GKI_CALIBRATION_RESULT_FILE=str(root / 'result'),
                               GKI_REFRESH_PLAN_SHA256='invalid')
                    text = wrapper.read_text()
                    if family == 12:
                        start = text.index('cleanup() {')
                        end = text.index('reject_credentials\n', start)
                    else:
                        start = text.index('mkdir -- "$SANDBOX_ROOT"')
                        end = text.index('reject_credentials\n', start)
                    command = 'set -Eeuo pipefail; fail(){ echo "ERROR: $*" >&2; exit 1; }; reject_ram_backed(){ :; }; disk(){ :; };\n'
                    command += 'SANDBOX_ROOT="$GKI_SANDBOX_ROOT"; SANDBOX_HOMES="$SANDBOX_ROOT/homes"; SANDBOX_HOME="$SANDBOX_HOMES/gki"; SANDBOX_TMP="$SANDBOX_ROOT/tmp"; TRUST_ROOT="$SANDBOX_ROOT/trust"; SANDBOX_TOOLCHAIN_UPPER="$SANDBOX_ROOT/upper"; SANDBOX_TOOLCHAIN_WORK="$SANDBOX_ROOT/work"; WORKSPACE="$GITHUB_WORKSPACE";\n'
                    command += text[start:end] + '\nfail "refresh plan hash fixture stop"\n'
                    result = subprocess.run(['bash', '-c', command], cwd=ROOT, env=env, capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    if kind == 'partial':
                        self.assertRegex(result.stderr, 'refresh.?plan hash')
                        self.assertFalse(sandbox.exists())
                    else:
                        self.assertIn('sandbox root already exists', result.stderr)
                        self.assertEqual((sentinel.read_bytes(), sentinel.stat().st_mode), original)
                        self.assertEqual(sandbox.is_symlink(), kind == 'symlink')
        self.assertEqual(snapshot(), before)


if __name__ == '__main__':
    unittest.main()
