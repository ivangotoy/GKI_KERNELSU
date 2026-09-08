#!/usr/bin/env python3
"""Harmless real wrapper entry probes: no kernel entry point is reached."""
import hashlib
import os
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class SandboxOwnershipTest(unittest.TestCase):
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
