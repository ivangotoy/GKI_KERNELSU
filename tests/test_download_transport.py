"""Every 5.10 build download refuses non-HTTPS protocols and redirects."""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from tests import _disk_scratch  # noqa: F401  (validates TMPDIR)
from tests.test_failure_paths import function

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / 'build-gki-5.10.sh').read_text()

CURL_STUB = r'''
printf '%s\n' "$@" > "$CURL_ARGV"
while (($#)); do
  if [[ "$1" == --output ]]; then : > "$2"; shift; fi
  shift
done
'''


class BuildDownloadTransportTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.scratch.cleanup)
        self.root = pathlib.Path(self.scratch.name)
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        for tool in ('bash', 'mkdir', 'rm', 'df', 'flock'):
            target = shutil.which(tool)
            if target is None:
                raise unittest.SkipTest(f'{tool} is unavailable')
            (bin_dir / tool).symlink_to(target)
        curl = bin_dir / 'curl'
        curl.write_text('#!' + shutil.which('bash') + '\n' + CURL_STUB)
        curl.chmod(0o700)
        self.argv = self.root / 'curl.argv'
        self.env = {'PATH': str(bin_dir), 'HOME': str(self.root), 'LC_ALL': 'C',
                    'CURL_ARGV': str(self.argv), 'TMPDIR': os.environ['TMPDIR']}

    def run_download(self, name, setup):
        # Stop right after the download: the sha256 check is the first call that follows it.
        program = ('set -euo pipefail\n'
                   'stage() { :; }\n'
                   'die() { echo "$*" >&2; exit 1; }\n'
                   'retry_network() { shift; "$@"; }\n'
                   'verify_file_sha256() { exit 0; }\n'
                   + setup + function(SCRIPT, name) + name + '\n')
        result = subprocess.run(['bash', '-c', program], env=self.env, cwd=self.root,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.argv.read_text().split('\n')

    def assert_https_only(self, argv):
        pairs = list(zip(argv, argv[1:]))
        self.assertIn(('--proto', '=https'), pairs, argv)
        self.assertIn(('--proto-redir', '=https'), pairs, argv)

    def test_baseband_guard_setup_download_is_https_only(self):
        argv = self.run_download('setup_bbg', (
            f'BASEBAND_GUARD_COMMIT=0123456789abcdef0123456789abcdef01234567\n'
            f'BASEBAND_GUARD_SETUP_SCRIPT={self.root}/setup.sh\n'
            'BASEBAND_GUARD_SETUP_SHA256=' + '0' * 64 + '\n'))
        self.assertTrue(any('/Baseband-guard/' in item for item in argv), argv)
        self.assert_https_only(argv)

    def test_toolchain_archive_download_is_https_only(self):
        argv = self.run_download('prepare_experimental_toolchain', (
            f'TOOLCHAIN_CACHE_DIR={self.root}/cache\n'
            'TOOLCHAIN_ARCHIVE_NAME=clang.tar.gz\n'
            'TOOLCHAIN_NAME=clang-test\n'
            'TOOLCHAIN_ARCHIVE_URL=https://example.invalid/clang.tar.gz\n'
            'TOOLCHAIN_ARCHIVE_SHA256=' + '0' * 64 + '\n'
            f'BUILD_DIR={self.root}/build\n'
            f'KERNEL_DIR={self.root}/kernel\n'))
        self.assertIn('https://example.invalid/clang.tar.gz', argv)
        self.assert_https_only(argv)


if __name__ == '__main__':
    unittest.main()
