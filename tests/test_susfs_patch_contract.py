import copy
import hashlib
import importlib.util
import os
import pathlib
import subprocess
import tempfile
import sys
import unittest
from unittest import mock

try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))


import json
from tools import bakasu_contract as baka, bakasu_source
from tools import susfs_patch_contract as tool
from tests.test_bakasu_root_core import copy_fixture


class SusfsPatchContractTest(unittest.TestCase):
    def test_loaded_configuration_matches_producer(self):
        contract = tool.load_contract(ROOT)
        self.assertEqual(contract, baka.SUSFS_PATCHES)
        self.assertIs(tool.validate_contract(baka.SUSFS_PATCHES, ROOT), baka.SUSFS_PATCHES)
        self.assertEqual(contract['root_identity'], baka.identity())
        self.assertEqual(contract['root_identity']['commit'], '9097b1a1c6c889756201bbc5713a84a9b23f7908')
        self.assertEqual(contract['root_identity']['version'], 35224)
        self.assertEqual(contract['patches'], [])

    def test_schema_root_feature_and_patch_changes_rejected(self):
        for key, value in (
                ('schema_version', 1), ('schema_version', True), ('schema_version', 2.0),
                ('root_implementation', 'next'), ('open_redirect', 'n'),
                ('patches', [{}]), ('patches', ['50_add_susfs_in_gki-android15-6.6.patch']),
                ('patches', None), ('patches', ()), ('unknown', None),
                ('repository', 'https://gitlab.com/pershoot/susfs4ksu.git'),
                ('commit', '0' * 40)):
            bad = copy.deepcopy(baka.SUSFS_PATCHES)
            bad[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(tool.ContractError):
                tool.validate_contract(bad, ROOT)
        for key in baka.SUSFS_PATCHES:
            bad = copy.deepcopy(baka.SUSFS_PATCHES)
            del bad[key]
            with self.subTest(missing=key), self.assertRaises(tool.ContractError):
                tool.validate_contract(bad, ROOT)

    def test_every_root_identity_field_is_exact(self):
        for key, value in baka.SUSFS_PATCHES['root_identity'].items():
            for replacement in (None, str(value) + 'changed',
                                float(value) if type(value) is int else 0):
                bad = copy.deepcopy(baka.SUSFS_PATCHES)
                bad['root_identity'][key] = replacement
                with self.subTest(key=key, replacement=replacement), self.assertRaises(tool.ContractError):
                    tool.validate_contract(bad, ROOT)
            bad = copy.deepcopy(baka.SUSFS_PATCHES)
            del bad['root_identity'][key]
            with self.assertRaises(tool.ContractError):
                tool.validate_contract(bad, ROOT)
        bad = copy.deepcopy(baka.SUSFS_PATCHES)
        bad['root_identity']['unknown'] = True
        with self.assertRaises(tool.ContractError):
            tool.validate_contract(bad, ROOT)

    def test_loaded_json_rejects_duplicate_and_unknown_keys(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            root = pathlib.Path(directory)
            path = root / tool.CONTRACT_PATH
            path.parent.mkdir(parents=True)
            raw = json.dumps(baka.SUSFS_PATCHES)
            for suffix in (', "open_redirect": "y"}', ', "unknown": null}'):
                path.write_text(raw[:-1] + suffix)
                with self.assertRaises(tool.ContractError):
                    tool.load_contract(root)

    def test_plan_identity_remains_exact(self):
        for family in ('android12', 'android15'):
            root = baka.workspace_profile(ROOT, family)['kernelsu_identity']
            valid = {'kernelsu': copy.deepcopy(root),
                     'susfs_patches': copy.deepcopy(baka.patches(root))}
            with self.subTest(family=family):
                tool.validate_plan_identity(valid, ROOT)
                for historical in (False, True):
                    plan = copy.deepcopy(valid)
                    plan['susfs_patches']['patches'] = ['unauthorized.patch']
                    with self.assertRaises(tool.ContractError):
                        tool.validate_plan_identity(plan, ROOT, historical=historical)
                    plan = copy.deepcopy(valid)
                    plan['susfs_patches']['root_identity']['commit'] = '0' * 40
                    with self.assertRaises(tool.ContractError):
                        tool.validate_plan_identity(plan, ROOT, historical=historical)
                with self.assertRaisesRegex(ValueError, 'BakaSU root identity missing'):
                    tool.validate_plan_identity({}, ROOT)
                with self.assertRaises(tool.ContractError):
                    tool.validate_plan_identity({'kernelsu': copy.deepcopy(root)}, ROOT)
                for version in (float(root['version']), True, str(root['version'])):
                    plan = copy.deepcopy(valid)
                    plan['susfs_patches']['root_identity']['version'] = version
                    with self.subTest(version=version), self.assertRaises(tool.ContractError):
                        tool.validate_plan_identity(plan, ROOT)

    def test_actual_baka_source_attestation_rejects_drift(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            checkout = copy_fixture(pathlib.Path(directory) / 'BakaSU')
            evidence = bakasu_source.apply(checkout)
            self.assertEqual(bakasu_source.verify(checkout), evidence)
            for relative in bakasu_source.IMMUTABLE:
                path = checkout / relative
                original = path.read_bytes()
                path.write_bytes(original + b'\n')
                with self.subTest(path=relative), self.assertRaisesRegex(ValueError, 'immutable BakaSU source changed'):
                    bakasu_source.verify(checkout)
                path.write_bytes(original)

    def test_historical_deletion_freshness_still_checks_exact_bytes(self):
        from tools import kernel_patches_semantic_freshness as freshness
        changes = sorted([freshness.SEMANTIC_CHANGED_PATH, *freshness.MIGRATED_SUSFS_PATHS])
        statuses = [f'A\t{freshness.SEMANTIC_CHANGED_PATH}',
                    *[f'D\t{path}' for path in freshness.MIGRATED_SUSFS_PATHS]]
        patches = []
        for commit, expected in (('4f438ef502a64188a0c84cf1e86caa277583c4b9', '4dd0511d5b764a085dd139ed26e4b3580da842c93e49133e577d0a35c906b666'), ('4719dc0a051a7a3adaedeb59f95b841727be0b67', '6e869f87d76338e7790a3f66c06abd4455996704f2e140b4ad0bd2482f118f69')):
            record = json.loads((ROOT / "tests/fixtures/historical-susfs-patches" /
                                 (commit + ".patch.json")).read_text())
            raw = record["text"].encode("utf-8")
            self.assertEqual(hashlib.sha256(raw).hexdigest(), expected)
            self.assertEqual(record["sha256"], expected)
            patches.append(raw)
        for mutation in (None, 'status', 'patch', 'consumed_blob'):
            raw = patches if mutation != 'patch' else list(reversed(patches))
            with self.subTest(mutation=mutation), \
                    mock.patch.object(freshness, 'git_text', side_effect=[
                        '\n'.join(changes), '\n'.join(statuses if mutation != 'status' else statuses[:-1])]), \
                    mock.patch.object(freshness, '_run', side_effect=[
                        subprocess.CompletedProcess([], 0, stdout=value) for value in raw]), \
                    mock.patch.object(freshness, 'pinned_commits', return_value={'android12-5.10': 'a' * 40}), \
                    mock.patch.object(freshness, 'consumed_paths', return_value={'android12-5.10': ['retained.patch']}), \
                    mock.patch.object(freshness, '_blob_identity', side_effect=[
                        ('100644', 'b' * 40), ('100644', ('c' if mutation == 'consumed_blob' else 'b') * 40)]):
                if mutation is None:
                    result = freshness.assert_semantically_current(ROOT, 'd' * 40, ROOT, 'android12-5.10')
                    self.assertEqual(result['consumed_blobs'], {'android12-5.10': {'retained.patch': 'b' * 40}})
                else:
                    with self.assertRaises(freshness.SemanticFreshnessError):
                        freshness.assert_semantically_current(ROOT, 'd' * 40, ROOT, 'android12-5.10')

    def test_open_redirect_is_required_with_nomount(self):
        spec = importlib.util.spec_from_file_location("inventory", ROOT / "tools/compiled-config-inventory.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertIn("CONFIG_KSU_SUSFS_OPEN_REDIRECT", module.WILD_FULL_BUILTIN_SYMBOLS)
        self.assertNotIn("CONFIG_KSU_SUSFS_OPEN_REDIRECT", module.WILD_FULL_DISABLED_SYMBOLS)
