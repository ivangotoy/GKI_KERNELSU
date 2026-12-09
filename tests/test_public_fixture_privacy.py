"""Exercise the host validator's actual privacy scanner with synthetic inputs."""
import gzip
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from tests import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCANNER = (ROOT / 'tests/validate-host-build.sh').read_text().split(
    '  python3 - "$ROOT" <<\'PY\'\n', 1)[1].split('\nPY\n', 1)[0]


# Synthetic owner term; real owner terms live only in a private file outside the repo.
TERM = 'example' + '-handset'


class PublicFixturePrivacyTests(unittest.TestCase):
    def setUp(self):
        self.private = tempfile.TemporaryDirectory(prefix='privacy-terms-')
        self.addCleanup(self.private.cleanup)
        self.terms = pathlib.Path(self.private.name) / 'terms'
        self.terms.write_text(TERM + '\n')
        self.terms.chmod(0o600)

    def scan(self, files, terms_file=True):
        env = {key: value for key, value in os.environ.items() if key != 'GKI_PRIVACY_TERMS_FILE'}
        if terms_file:
            env['GKI_PRIVACY_TERMS_FILE'] = str(self.terms)
        with tempfile.TemporaryDirectory(prefix='fixture-privacy-') as directory:
            root = pathlib.Path(directory)
            for name, data in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            return subprocess.run([sys.executable, '-B', '-', str(root)], input=SCANNER, env=env,
                                  text=True, capture_output=True, timeout=10)

    def test_public_text_and_gzip_pass(self):
        raw = b'{"public_fixture_adaptation": "host removed", "path": "/home/public-builder/build"}'
        result = self.scan({'fixture.json': raw, 'fixture.json.gz': gzip.compress(raw)})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_private_identity_rejected_in_text_and_gzip(self):
        raw = ('synthetic ' + TERM).encode()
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
                result = self.scan({'tests/fixtures/' + name: TERM.encode()})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('forbidden private/device identity', result.stderr)

    def test_owner_terms_match_whole_words_only(self):
        self.assertEqual(self.scan({'notes.txt': ('pre' + TERM + 'x').encode()}).returncode, 0)
        self.assertNotEqual(self.scan({'notes.txt': (TERM + '_build').encode()}).returncode, 0)

    def test_without_terms_file_owner_terms_are_not_known(self):
        result = self.scan({'notes.txt': TERM.encode()}, terms_file=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_terms_file_readable_by_others_is_refused(self):
        self.terms.chmod(0o644)
        result = self.scan({'notes.txt': b'public'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('GKI_PRIVACY_TERMS_FILE is not a private readable file', result.stderr)
        self.assertNotIn(TERM, result.stderr)

    def test_home_paths_and_routable_ipv4_rejected_without_terms_file(self):
        for raw in ('/home/' + 'someone/build', 'host ' + '10.20.30' + '.40'):
            with self.subTest(raw=raw):
                result = self.scan({'notes.txt': raw.encode()}, terms_file=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('forbidden private/device identity', result.stderr)
        public = '/home/gki /home/public-builder 192.0.2.1 198.51.100.2 203.0.113.3 5.10.272'
        self.assertEqual(self.scan({'notes.txt': public.encode()}, terms_file=False).returncode, 0)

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
