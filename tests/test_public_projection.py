"""Public direct-build boundaries, immutable evidence and shared import identities."""
import hashlib
import json
import pathlib
import unittest

from tools import gki_archive_provenance as archive
from tools import gki_6_6_contract as android15
from tools import kernelsu_official_freshness as official
from tools import nomount_refresh
from tools import nomount_contract
from tools import refresh_android12_components as refresh12
from tools import refresh_android15_6_6_components as refresh15

ROOT = pathlib.Path(__file__).resolve().parents[1]


class PublicProjectionTests(unittest.TestCase):
    def test_consumers_share_validator_instances(self):
        self.assertIs(refresh12.official_freshness, official)
        self.assertIs(refresh15.official_freshness, official)
        self.assertIs(archive.official_freshness, official)
        self.assertIs(nomount_refresh.contract, nomount_contract)
        self.assertIs(android15._load_refresh_tool(), refresh15)

    def test_direct_provenance_rejects_missing_and_snapshot_authority(self):
        with self.assertRaisesRegex(ValueError, 'three freshness phases'):
            archive.provenance('android12', ROOT, ROOT / 'absent-Image')
        for family in ('android12', 'android15'):
            with self.subTest(family=family), self.assertRaises(official.FreshnessError):
                official.validate_phases({'mode': 'snapshot'},
                    *official.workspace_tuple(ROOT, family), workspace=ROOT, family=family)

    def test_public_direct_paths_keep_guards_and_have_no_freeze_dependency(self):
        for name in ('build-gki-5.10.sh', 'build-gki-6.6.sh'):
            text = (ROOT / name).read_text()
            with self.subTest(name=name):
                self.assertIn('HOST_CACHE_ROOT', text)
                self.assertIn('GKI_BUILD_ROOT', text)
                self.assertIn('SOURCE_ONLY', text)
                self.assertIn('kernelsu-official-freshness.json', text)
                self.assertNotIn('release_freeze', text)
                self.assertNotIn('GKI_RELEASE_', text)
        self.assertEqual(refresh12.source_derived_contract(
            (ROOT / 'build-gki-5.10.sh').read_text())['cleanup_allowlist'], '$BUILD_DIR')
        profile = json.loads((ROOT / '.github/config/android15-6.6.json').read_text())
        self.assertEqual(profile['official_toolchain']['name'], 'clang-r510928')
        self.assertEqual(profile['official_toolchain']['selection'], 'manifest-prebuilt')
        self.assertEqual(profile['build_profile']['lto_mode'], 'full')

    def test_historical_approvals_bind_exact_reports_and_original_candidates(self):
        for prefix, candidate in (
            ('latest', 'bd810fb914f7bb7beb6210f66414d049df80b000'),
            ('android15-6.6', '9ed8aad23614c1aeb18fde1cda29178ed5660aed'),
        ):
            with self.subTest(prefix=prefix):
                report = ROOT / f'reproducibility/{prefix}-component-refresh.json'
                approval = json.loads(report.with_name(report.stem + '-approval.json').read_text())
                self.assertEqual(approval['refresh_plan_sha256'], hashlib.sha256(report.read_bytes()).hexdigest())
                self.assertEqual(approval['candidate_repository_commit'], candidate)
