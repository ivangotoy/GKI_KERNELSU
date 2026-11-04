"""Public direct-build boundaries, immutable evidence and shared import identities."""
import hashlib
import json
import pathlib
import unittest

from tools import gki_archive_provenance as archive
from tools import gki_6_6_contract as android15
from tools import bakasu_contract as official
from tools import nomount_refresh
from tools import nomount_contract
from tools import refresh_android12_components as refresh12
from tools import refresh_android15_6_6_components as refresh15

ROOT = pathlib.Path(__file__).resolve().parents[1]


class PublicProjectionTests(unittest.TestCase):
    def test_consumers_share_validator_instances(self):
        self.assertIs(refresh12.bakasu_contract, official)
        self.assertIs(refresh15.bakasu_contract, official)
        self.assertIs(archive.bakasu_contract, official)
        self.assertIs(nomount_refresh.contract, nomount_contract)
        self.assertIs(android15._load_refresh_tool(), refresh15)

    def test_direct_provenance_rejects_missing_and_snapshot_authority(self):
        with self.assertRaisesRegex(ValueError, 'three freshness phases'):
            archive.provenance('android12', ROOT, ROOT / 'absent-Image')
        for family in ('android12', 'android15'):
            with self.subTest(family=family), self.assertRaises(ValueError):
                official.validate_artifact_phases({'mode': 'snapshot'}, ROOT, family)

    def test_public_direct_paths_keep_guards_and_have_no_freeze_dependency(self):
        for name in ('build-gki-5.10.sh', 'build-gki-6.6.sh'):
            text = (ROOT / name).read_text()
            with self.subTest(name=name):
                self.assertIn('HOST_CACHE_ROOT', text)
                self.assertIn('GKI_BUILD_ROOT', text)
                self.assertIn('SOURCE_ONLY', text)
                self.assertIn('bakasu-pin-integrity.json', text)
                self.assertNotIn('release_freeze', text)
                self.assertNotIn('GKI_RELEASE_', text)
        self.assertEqual(refresh12.source_derived_contract(
            (ROOT / 'build-gki-5.10.sh').read_text())['cleanup_allowlist'], '$BUILD_DIR')
        profile = json.loads((ROOT / '.github/config/android15-6.6.json').read_text())
        self.assertEqual(profile['official_toolchain']['name'], 'zyc-clang-18.0.0git-20240124')
        self.assertEqual(profile['official_toolchain']['selection'], 'frozen-overlay-at-common-clang-r510928-path')
        self.assertEqual(profile['build_profile']['lto_mode'], 'full')

    def test_historical_approvals_bind_exact_reports_and_original_candidates(self):
        for prefix, candidate in (
            ('latest', '3ad3ca508561ab0c7bdf87a4525ccb1c9adc5e96'),
            ('android15-6.6', '3349fe651f1ae452dd66e0054832cf19de460265'),
        ):
            with self.subTest(prefix=prefix):
                report = ROOT / f'reproducibility/{prefix}-component-refresh.json'
                approval = json.loads(report.with_name(report.stem + '-approval.json').read_text())
                self.assertEqual(approval['refresh_plan_sha256'], hashlib.sha256(report.read_bytes()).hexdigest())
                self.assertEqual(approval['candidate_repository_commit'], candidate)


class SnapshotClosureTests(unittest.TestCase):
    def test_frozen_build_input_closure_and_versions(self):
        record = json.loads((ROOT / 'reproducibility/public-source-snapshot.json').read_text())
        self.assertEqual(record['versions'], {'android12': '5.10.272', 'android15': '6.6.144'})
        self.assertEqual(refresh12.one_assignment((ROOT / 'build-gki-5.10.sh').read_text(), 'SELECTED_KERNEL_VERSION'), record['versions']['android12'])
        self.assertEqual(json.loads((ROOT / '.github/config/android15-6.6.json').read_text())['kernel_version'], record['versions']['android15'])
        for name, expected in record['files'].items():
            with self.subTest(path=name):
                self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), expected)
