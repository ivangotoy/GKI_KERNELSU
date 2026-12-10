"""Public upstream prerequisite setup, rejection, and import behavior."""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import nomount_fixture
from tools import nomount_contract as tool

ROOT = pathlib.Path(__file__).resolve().parents[1]


class PublicNoMountCacheTests(unittest.TestCase):
    def test_explicit_fetch_verifies_exact_bytes_and_never_replaces_corruption(self):
        artifact = nomount_fixture.required_asset(
            'GKI_TEST_NOMOUNT_ASSET', tool.load_contract(ROOT / '.github/config/nomount.json'))
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, GKI_NOMOUNT_CACHE_DIR=directory):
            root = pathlib.Path(directory)
            contract = tool.load_contract(ROOT / '.github/config/nomount.json')
            with self.assertRaises(tool.ContractError):
                tool.cached_asset(contract)
            real_run = subprocess.run
            def download(argv, **kwargs):
                if argv[0] != 'curl':
                    return real_run(argv, **kwargs)
                self.assertEqual(argv[-1], contract['module_asset_url'])
                for flag in ('--proto', '--proto-redir'):
                    self.assertEqual(argv[argv.index(flag) + 1], '=https')
                shutil.copyfile(artifact, argv[argv.index('--output') + 1])
                return subprocess.CompletedProcess(argv, 0)
            with mock.patch.object(tool.subprocess, 'run', side_effect=download) as run:
                result = tool.fetch_asset(contract)
                self.assertEqual(result.read_bytes(), artifact.read_bytes())
                self.assertEqual(tool.fetch_asset(contract), result)
                self.assertEqual(sum(call.args[0][0] == 'curl' for call in run.call_args_list), 1)
                result.write_bytes(b'corruption')
                with self.assertRaises(tool.ContractError):
                    tool.fetch_asset(contract)
                self.assertEqual(sum(call.args[0][0] == 'curl' for call in run.call_args_list), 1)
                self.assertEqual(result.read_bytes(), b'corruption')
            self.assertEqual(list(root.iterdir()), [result])

    def test_invalid_download_is_not_installed(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, GKI_NOMOUNT_CACHE_DIR=directory):
            real_run = subprocess.run
            def download(argv, **kwargs):
                if argv[0] != 'curl':
                    return real_run(argv, **kwargs)
                pathlib.Path(argv[argv.index('--output') + 1]).write_bytes(b'invalid')
            with mock.patch.object(tool.subprocess, 'run', side_effect=download):
                with self.assertRaises(tool.ContractError):
                    tool.fetch_asset(tool.load_contract(ROOT / '.github/config/nomount.json'))
            self.assertEqual(list(pathlib.Path(directory).iterdir()), [])

    def test_ram_storage_and_symlinked_roots_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            alias = root / 'alias'
            alias.symlink_to(root, target_is_directory=True)
            with mock.patch.dict(os.environ, GKI_NOMOUNT_CACHE_DIR=str(alias)):
                with self.assertRaises(tool.ContractError):
                    tool.cache_root()
            with mock.patch.dict(os.environ, GKI_NOMOUNT_CACHE_DIR=directory):
                for fs in ('tmpfs', 'ramfs', 'nfs'):
                    with self.subTest(fs=fs), mock.patch.object(tool.subprocess, 'check_output', side_effect=[fs, '/dev/sda1']):
                        with self.assertRaises(tool.ContractError):
                            tool.cache_root()

    def test_import_graph_needs_no_module_bytes_or_download(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            env = dict(os.environ, GKI_NOMOUNT_CACHE_DIR=str(root / 'absent'))
            code = ('from tools import nomount_contract, refresh_android12_components, '
                    'refresh_android15_6_6_components, gki_6_6_contract, '
                    'gki_archive_provenance, susfs_patch_contract, ccache_contract, '
                    'resolve_android15_source_cache, verify_manifest_source')
            result = subprocess.run(['python3', '-c', code], cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(list(root.iterdir()), [])


class TestArtifactGuidanceTests(unittest.TestCase):
    """A missing test artifact names the exact upstream file instead of a bare variable."""

    def test_missing_artifacts_name_the_file_and_its_source(self):
        pair = tool.load_contract(ROOT / '.github/config/nomount.json')
        name = pathlib.PurePosixPath(pair['module_asset_path']).name
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as empty:
            for value in (None, empty):
                with self.subTest(directory=value), mock.patch.dict(os.environ):
                    os.environ.pop('GKI_TEST_NOMOUNT_ASSET_DIR', None)
                    if value is not None:
                        os.environ['GKI_TEST_NOMOUNT_ASSET_DIR'] = value
                    with self.assertRaises(Exception) as caught:
                        nomount_fixture.module_asset(pair)
                    message = str(caught.exception)
                    for part in ('GKI_TEST_NOMOUNT_ASSET_DIR', name, pair['module_asset_url'],
                                 pair['module_asset_sha256'], 'BUILDING.md'):
                        self.assertIn(part, message)


if __name__ == '__main__':
    unittest.main()
