"""Offline regressions for build and refresh failure paths."""
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

from tests import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SECRET = 'c3ludGhldGljLWZpeHR1cmUtdG9rZW4='


def function(text, name):
    return name + '() {\n' + text.split('\n' + name + '() {\n', 1)[1].split('\n}\n', 1)[0] + '\n}\n'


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


if __name__ == '__main__':
    unittest.main()
