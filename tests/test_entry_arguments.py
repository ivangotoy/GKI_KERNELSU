"""Command-line arguments of the direct build entry points and sandbox launchers."""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from tests import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
BUILDERS = ('build-gki-5.10.sh', 'build-gki-6.6.sh')
LAUNCHERS = ('tools/run-gki-5.10-sandbox.sh', 'tools/run-gki-6.6-sandbox.sh')


class EntryArgumentTests(unittest.TestCase):
    """Help and usage errors are answered before any host, cache or network step."""

    def run_entry(self, script, *arguments):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            home = root / 'home'
            home.mkdir()
            tools = root / 'bin'
            tools.mkdir()
            (tools / 'bash').symlink_to(shutil.which('bash'))
            env = {'PATH': str(tools), 'HOME': str(home), 'LC_ALL': 'C', 'TMPDIR': os.environ['TMPDIR']}
            result = subprocess.run([shutil.which('bash'), str(ROOT / script), *arguments], cwd=ROOT,
                                    env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(sorted(home.iterdir()), [], 'entry point created state before argument checks')
            return result

    def test_help_prints_usage_and_succeeds(self):
        for script in BUILDERS + LAUNCHERS:
            for flag in ('--help', '-h'):
                with self.subTest(script=script, flag=flag):
                    result = self.run_entry(script, flag)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(result.stdout.startswith('Usage: '), result.stdout)
                    self.assertIn('BUILDING.md', result.stdout)
                    self.assertEqual(result.stderr, '')

    def test_unknown_arguments_are_usage_errors(self):
        cases = [(script, args) for script in BUILDERS + LAUNCHERS
                 for args in (('--bogus',), ('',), ('--help', 'extra'), ('x:--source-only', 'dir'))]
        cases += [(script, ('--source-only',)) for script in LAUNCHERS]
        for script, arguments in cases:
            with self.subTest(script=script, arguments=arguments):
                result = self.run_entry(script, *arguments)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertTrue(result.stderr.startswith('Usage: '), result.stderr)
                self.assertEqual(result.stdout, '')

    def test_no_arguments_keep_the_normal_startup_path(self):
        for script in BUILDERS + LAUNCHERS:
            with self.subTest(script=script):
                result = self.run_entry(script)
                # Without the host prerequisites the normal path stops at its first check.
                self.assertNotIn(result.returncode, (0, 2), result.stderr)
                self.assertNotIn('Usage:', result.stdout + result.stderr)
                self.assertNotIn(': 1: unbound variable', result.stderr)

    def test_source_only_still_requires_its_directory(self):
        for script in BUILDERS:
            for arguments in (('--source-only',), ('--source-only', 'a', 'b')):
                with self.subTest(script=script, arguments=arguments):
                    result = self.run_entry(script, *arguments)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn('--source-only requires a new disk directory', result.stderr)


if __name__ == '__main__':
    unittest.main()
