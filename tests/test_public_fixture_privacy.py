"""Exercise the host validator's actual privacy scanner with synthetic inputs."""
import gzip
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

from tests import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCANNER = (ROOT / 'tests/validate-host-build.sh').read_text().split(
    '  python3 - "$ROOT" <<\'PY\'\n', 1)[1].split('\nPY\n', 1)[0]


class PublicFixturePrivacyTests(unittest.TestCase):
    def scan(self, files):
        with tempfile.TemporaryDirectory(prefix='fixture-privacy-') as directory:
            root = pathlib.Path(directory)
            for name, data in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            return subprocess.run([sys.executable, '-B', '-', str(root)], input=SCANNER,
                                  text=True, capture_output=True, timeout=10)

    def test_public_text_and_gzip_pass(self):
        raw = b'{"public_fixture_adaptation": "host removed", "path": "/home/public-builder/build"}'
        result = self.scan({'fixture.json': raw, 'fixture.json.gz': gzip.compress(raw)})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_private_identity_rejected_in_text_and_gzip(self):
        # Synthetic device marker assembled to keep the scanner's own source public.
        raw = ('synthetic ' + 'phone' + '3').encode()
        for name, data in (('fixture.json', raw), ('fixture.json.gz', gzip.compress(raw)),
                           ('fixture.dat', gzip.compress(raw)), ('fixture.bin.gz', gzip.compress(b'\xff' + raw))):
            with self.subTest(name=name):
                result = self.scan({name: data})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('forbidden private/device identity', result.stderr)
                self.assertNotIn(raw.decode(), result.stderr)

    def test_formerly_exempt_fixture_names_are_scanned(self):
        for name in ('android12-run701-refresh-plan.json', 'droidspaces-kernel-configuration.json'):
            with self.subTest(name=name):
                result = self.scan({'tests/fixtures/' + name: ('phone' + '3').encode()})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('forbidden private/device identity', result.stderr)

    def test_corrupt_gzip_fails_closed(self):
        result = self.scan({'fixture.json.gz': b'not gzip'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('invalid gzip fixture', result.stderr)

    def test_public_adaptations_and_all_compressed_fixtures_pass(self):
        names = ('android12-run701-refresh-plan.json', 'droidspaces-kernel-configuration.json')
        paths = [ROOT / 'tests/fixtures' / name for name in names]
        self.assertIn('public_fixture_adaptation', json.loads(paths[0].read_text()))
        self.assertIn('Public fixture adaptation:', paths[1].read_text())
        paths += list((ROOT / 'tests/fixtures').rglob('*.gz'))
        result = self.scan({path.relative_to(ROOT).as_posix(): path.read_bytes() for path in paths})
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
