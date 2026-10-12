"""Offline review fixtures use the real vendored module; no checkout or build."""
import copy
import hashlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from unittest import mock

try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from tools import nomount_contract as contract
from tools import nomount_refresh as refresh
from tools import refresh_android15_6_6_components as android15
from tests import official_freshness_fixture as freshness_fixture
from tests.nomount_fixture import approved_snapshot_pair, SnapshotFixture


def modern(value):
    value = copy.deepcopy(value)
    value["schema_version"] = 3
    value["module_build"].update(workflow_path=".github/workflows/build.yml", workflow_name="build module",
                                 artifact_digest="sha256:" + value["module_asset_sha256"])
    return value


class NoMountRefreshTests(freshness_fixture.SyntheticFreshnessMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        # Exercise generic exact-head discovery (including synthetic release
        # metadata); Snapshot* tests below cover the fixed production exception.
        patch = mock.patch.object(refresh, "APPROVED_COMMIT", "e" * 40)
        patch.start()
        self.addCleanup(patch.stop)
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"])
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        current = contract.load_contract(contract.CONTRACT_PATH)
        self.payload = (pathlib.Path(os.environ["GKI_TEST_NOMOUNT_ASSET"])).read_bytes()
        self.new = modern(current)
        self.old = copy.deepcopy(self.new)
        # A bounded, coherent predecessor fixture, never a production pin.
        self.old["commit"] = ("0" if self.new["commit"][0] != "0" else "1") + self.new["commit"][1:]
        self.old["kernel_source_tree"] = ("0" if self.new["kernel_source_tree"][0] != "0" else "1") + self.new["kernel_source_tree"][1:]
        code = str(int(self.new["module_properties"]["versionCode"]) - 1)
        version = self.new["module_properties"]["version"].split(" ")[0]
        name = f"NoMount-{version}-dev-{self.old['commit'][:7]}-{code}"
        self.old["module_properties"].update(version=f"{version} ({code}-{self.old['commit'][:7]}-dev)", versionCode=code)
        self.old["module_build"].update(head_sha=self.old["commit"], head_branch="dev")
        self.old["module_artifact_name"] = name
        self.old["module_asset_path"] = f"resources/nomount/{name}.zip"
        self.old["module_asset_url"] = f"https://nightly.link/maxsteeel/nomount/actions/runs/{self.old['module_build']['run_id']}/{name}.zip"
        self.run = {"id": self.new["module_build"]["run_id"], "head_sha": self.new["commit"], "head_branch": self.new["module_build"]["head_branch"], "event": "push",
                    "status": "completed", "conclusion": "success", "name": "build module", "path": ".github/workflows/build.yml",
                    "repository": {"full_name": "maxsteeel/nomount"}, "head_repository": {"full_name": "maxsteeel/nomount"}}
        self.artifact = {"id": self.new["module_build"]["artifact_id"], "name": self.new["module_artifact_name"], "expired": False,
                         "digest": "sha256:" + self.new["module_asset_sha256"], "size_in_bytes": len(self.payload),
                         "workflow_run": {"id": self.run["id"], "head_sha": self.new["commit"], "head_branch": self.run["head_branch"]}}
        self.comparison = {"status": "ahead", "ahead_by": 1, "behind_by": 0, "total_commits": 1,
                           "base_commit": {"sha": self.old["commit"]}, "merge_base_commit": {"sha": self.old["commit"]},
                           "commits": [{"sha": self.new["commit"]}], "files": [{"filename": "kernel/src/main.c"}]}

    def api(self, path):
        if path.startswith("compare/"):
            return self.comparison
        if path.startswith("actions/workflows/"):
            self.assertNotIn("branch=", path)
            self.assertIn("head_sha=" + self.new["commit"], path)
            return {"total_count": 1, "workflow_runs": [self.run]}
        if "/artifacts?" in path:
            return {"total_count": 1, "artifacts": [self.artifact]}
        if path == f"actions/runs/{self.run['id']}":
            return self.run
        raise AssertionError(path)

    def discover(self, *, live=None, payload=None):
        with mock.patch.object(contract, "load_contract", return_value=self.old), \
                mock.patch.object(contract, "cached_asset"), \
                mock.patch.object(refresh, "api", side_effect=self.api), \
                mock.patch.object(refresh, "kernel_tree", side_effect=[self.old["kernel_source_tree"], self.new["kernel_source_tree"]]), \
                mock.patch.object(refresh, "request_bytes", return_value=self.payload if payload is None else payload):
            return refresh.discover(ROOT, self.root, mock.Mock(side_effect=live or [self.new["commit"]] * 2))

    def test_review_binds_real_module_bytes_and_next_unchanged_refresh(self):
        transition = self.discover()
        self.assertEqual(transition["new"], self.new)
        self.assertTrue(refresh.validate_transition(transition, self.old))
        self.assertTrue(refresh.validate_transition(transition, self.new, applied=True))
        self.assertEqual(refresh.asset_bytes(transition, self.root), self.payload)
        with mock.patch.object(contract, "load_contract", return_value=self.new), mock.patch.object(contract, "cached_asset"), mock.patch.object(refresh, "api", side_effect=AssertionError("unchanged pair must use vendored evidence")):
            next_plan = refresh.discover(ROOT, self.root, lambda *_: self.new["commit"])
        self.assertFalse(refresh.validate_transition(next_plan, self.new))
        self.assertEqual(next_plan, {"old": self.new, "new": self.new, "audit": None})


    def test_corrupt_bytes_and_ref_movement_fail_closed(self):
        with self.assertRaises(contract.ContractError):
            self.discover(payload=self.payload + b"corruption")
        with self.assertRaises(contract.ContractError):
            self.discover(live=[self.new["commit"], self.old["commit"]])

    def test_run_branch_and_id_movement_fail_closed(self):
        for field, value in (("id", 1), ("head_branch", "master" if self.run["head_branch"] == "dev" else "dev")):
            original_api = self.api

            def moved(path):
                result = original_api(path)
                if path == f"actions/runs/{self.run['id']}":
                    result = {**result, field: value}
                return result

            with self.subTest(field=field), mock.patch.object(self, "api", side_effect=moved):
                with self.assertRaises(contract.ContractError):
                    self.discover()

    def test_transport_failure_is_safe_and_ambiguous_artifacts_are_rejected(self):
        with mock.patch.object(refresh.urllib.request.OpenerDirector, "open", side_effect=urllib.error.URLError("secret-canary")):
            with self.assertRaisesRegex(contract.ContractError, "^NoMount public upstream request failed$"):
                refresh.request_bytes(refresh.API + "actions/runs/1")
        for items in ([], [self.artifact, self.artifact]):
            with mock.patch.object(refresh, "api", return_value={"total_count": len(items), "artifacts": items}):
                with self.assertRaises(contract.ContractError):
                    refresh.select_artifact(self.run["id"], self.new["commit"], self.run["head_branch"])

    def test_no_legacy_or_malformed_plan_can_drop_the_pair(self):
        transition = self.discover()
        for key in ("old", "new", "audit"):
            bad = copy.deepcopy(transition)
            del bad[key]
            with self.subTest(key=key), self.assertRaises(contract.ContractError):
                refresh.validate_transition(bad, self.old)
        with self.assertRaises(contract.ContractError):
            refresh.validate_transition(transition, self.new)

    def test_android12_independently_applies_reviewed_pair_and_rolls_back(self):
        from tools import refresh_android12_components as a
        from tests.test_refresh_android12_components import source_transition_plan
        transition = self.discover()
        build = self.root / 'build-gki-5.10.sh'
        validator = self.root / 'tests/validate-host-build.sh'
        shared = self.root / '.github/config/nomount.json'
        report = self.root / 'reproducibility/latest-component-refresh.json'
        approval = report.with_name('latest-component-refresh-approval.json')
        for path in (build, validator, shared, report, approval):
            path.parent.mkdir(parents=True, exist_ok=True)
        build.write_bytes((ROOT / 'build-gki-5.10.sh').read_bytes())
        validator.write_bytes((ROOT / 'tests/validate-host-build.sh').read_bytes())
        shared.write_text(json.dumps(self.old))
        report.write_text('{}\n')
        approval.write_text('prior approval\n')
        with mock.patch.object(a, 'NOMOUNT_CONTRACT', shared):
            text = build.read_text()
            if all(a.one_assignment(text, field) == '0' * 64 for field in
                   ('EXPECTED_NORMAL_IMAGE_SHA256', 'EXPECTED_NORMALIZED_CONFIG_SHA256')):
                text = a.replace_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE',
                    a.one_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE'), a.pending_calibration_source(text))
                build.write_text(text)
            candidate = source_transition_plan(a, build.read_text(), None, modern=True)
            candidate['policy']['selected_source'] = 'pinned-live-lts-head-fail-if-branch-advances'
            candidate.update(schema_version=2, nomount=self.new, nomount_transition=transition)
            originals = {p: p.read_bytes() for p in (build, validator, shared, report, approval)}
            asset = self.root / self.new['module_asset_path']
            write = a.atomic_write
            for failure in (shared, build, report, approval):
                failed = False

                def fail_once(path, raw):
                    nonlocal failed
                    if path == failure and not failed:
                        failed = True
                        raise OSError('injected transaction failure')
                    write(path, raw)

                with self.subTest(failure=failure.name), mock.patch.object(a, 'atomic_write', side_effect=fail_once):
                    with self.assertRaises(OSError):
                        a.apply_plan(build, validator, report, approval, candidate, asset_dir=self.root)
                self.assertTrue(failed)
                self.assertEqual(originals, {p: p.read_bytes() for p in originals})
                self.assertFalse(asset.exists())
            self.assertTrue(a.apply_plan(build, validator, report, approval, candidate, asset_dir=self.root))
            self.assertEqual(contract.load_contract(shared), self.new)
            self.assertFalse(asset.exists())
            # Android12 can advance first while Android15 retains its exact review.
            from tests.test_refresh_android15_6_6_components import config, plan
            other_config = config()
            other_plan = plan(False)
            other_plan.update(nomount={'old': self.old, 'new': self.old, 'audit': None},
                              calibration_required=True,recalibration_requested=True,changes_detected=True)
            other_report = report.with_name('android15-6.6-component-refresh.json')
            other_report.write_text(json.dumps(other_plan))
            with mock.patch.object(android15, 'NOMOUNT_CONTRACT', shared):
                android15.committed_component_contract(other_plan, other_config)
                self.assertEqual(android15.calibration_state(other_config), 'stale')
                retained = copy.deepcopy(other_config)
                retained['candidate_calibration'].pop('recalibration_request', None)
                android15.committed_component_contract(other_plan, retained)
                self.assertEqual(android15.calibration_state(retained), 'stale')
                retained['candidate_calibration'].update(
                    expected_compiled_config_sha256='0' * 64, observed_normal_image_sha256='0' * 64,
                    source=android15.pending_calibration_source(retained, android15.reviewed_nomount(other_plan)))
                android15.committed_component_contract(other_plan, retained)
                self.assertEqual(android15.calibration_state(retained), 'stale')
            a.validate_plan(candidate, build.read_text(), expected_component_pins='new')
            self.assertTrue(a.calibration_is_pending(build.read_text()))
            for field in ('nomount_transition', 'nomount'):
                bad = copy.deepcopy(candidate)
                del bad[field]
                with self.subTest(field=field), self.assertRaises(a.RefreshError):
                    a.validate_plan(bad, build.read_text(), expected_component_pins='new')

    def test_pair_apply_rolls_back_contract_asset_profile_report_and_approval(self):
        from tests.test_refresh_android15_6_6_components import config, plan
        transition = self.discover()
        cfg = self.root / ".github/config/android15-6.6.json"
        shared = cfg.with_name("nomount.json")
        report = self.root / "reproducibility/android15-6.6-component-refresh.json"
        approval = report.with_name("android15-6.6-component-refresh-approval.json")
        cfg.parent.mkdir(parents=True)
        report.parent.mkdir()
        cfg.write_text(json.dumps(config()))
        shared.write_text(json.dumps(self.old))
        report.write_text("prior report\n")
        approval.write_text("prior approval\n")
        candidate = plan(False)
        prior = copy.deepcopy(candidate)
        prior['nomount'] = {'old': self.old, 'new': self.old, 'audit': None}
        report.write_text(json.dumps(prior))
        candidate.update(nomount=transition, changes_detected=True, calibration_required=True)
        originals = {p: p.read_bytes() for p in (cfg, shared, report, approval)}
        asset = self.root / self.new["module_asset_path"]
        write = android15.atomic_write
        with mock.patch.object(android15, "NOMOUNT_CONTRACT", shared), \
                mock.patch.object(android15.refresh_source_contract, "reprove_droidspaces"):
            for flag in ("changes_detected", "calibration_required"):
                bad = copy.deepcopy(candidate)
                bad[flag] = False
                with self.assertRaises(android15.RefreshError):
                    android15.apply_plan(cfg, report, bad, asset_dir=self.root)
                self.assertEqual(originals, {p: p.read_bytes() for p in originals})
            for failure in (shared, cfg, report, approval):
                failed = False

                def fail_once(path, raw):
                    nonlocal failed
                    if path == failure and not failed:
                        failed = True
                        raise OSError("injected transaction failure")
                    write(path, raw)

                with self.subTest(failure=failure.name), mock.patch.object(android15, "atomic_write", side_effect=fail_once):
                    with self.assertRaises(OSError):
                        android15.apply_plan(cfg, report, candidate, asset_dir=self.root)
                self.assertTrue(failed)
                self.assertFalse(asset.exists())
                self.assertEqual(originals, {p: p.read_bytes() for p in originals})
            self.assertTrue(android15.apply_plan(cfg, report, candidate, asset_dir=self.root))
            self.assertEqual(contract.load_contract(shared), self.new)
            self.assertFalse(asset.exists())
            self.assertEqual(android15.calibration_state(json.loads(cfg.read_text())), "pending")

class ReleaseNoMountRefreshTests(NoMountRefreshTests):
    """Run the shared discovery and both transactional consumers with release shape."""

    def setUp(self):
        super().setUp()
        version = self.new["module_properties"]["version"].split(" ")[0]
        code = self.new["module_properties"]["versionCode"]
        name = f"NoMount-{version}-release-{self.new['commit'][:7]}-{code}"
        self.new["module_build"]["head_branch"] = "master"
        self.new["module_properties"]["version"] = f"{version} ({code})"
        self.new.update(module_artifact_name=name, module_asset_path=f"resources/nomount/{name}.zip",
                        module_asset_url=f"https://nightly.link/maxsteeel/nomount/actions/runs/{self.run['id']}/{name}.zip")
        # Synthetic module metadata only; real upstream ZIP is independently audited.
        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.payload)) as source, zipfile.ZipFile(output, "w") as target:
            for member in source.infolist():
                raw = source.read(member)
                if member.filename == "module.prop":
                    raw = "".join(f"{k}={v}\n" for k, v in self.new["module_properties"].items()).encode()
                target.writestr(member, raw)
        self.payload = output.getvalue()
        digest = hashlib.sha256(self.payload).hexdigest()
        self.new.update(module_asset_sha256=digest, module_asset_size=len(self.payload))
        self.new["module_build"]["artifact_digest"] = "sha256:" + digest
        self.run["head_branch"] = "master"
        self.artifact.update(name=name, digest="sha256:" + digest, size_in_bytes=len(self.payload))
        self.artifact["workflow_run"]["head_branch"] = "master"

    def test_release_pair_rejects_coordinated_branch_flavor_version_and_source_mismatches(self):
        contract.validate_contract(self.new)
        mutations = (
            lambda p: p["module_build"].update(head_branch="dev"),
            lambda p: p["module_build"].update(head_branch="topic"),
            lambda p: p.update(source_ref="refs/heads/master"),
            lambda p: p["module_properties"].update(version=p["module_properties"]["version"].replace(
                ")", "-" + p["commit"][:7] + "-dev)")),
            lambda p: p["module_properties"].update(versionCode="999"),
            lambda p: p["module_build"].update(head_sha="f" * 40),
            lambda p: p["module_build"].update(run_id=1),
            lambda p: p["module_build"].update(artifact_digest="sha256:" + "f" * 64),
            lambda p: p.update(module_artifact_name=p["module_artifact_name"].replace("release", "dev")),
        )
        for mutate in mutations:
            bad = copy.deepcopy(self.new)
            mutate(bad)
            with self.subTest(pair=bad), self.assertRaises(contract.ContractError):
                contract.validate_contract(bad)
        for field, value in (("id", 1), ("head_sha", "f" * 40), ("head_branch", "dev")):
            saved = self.artifact["workflow_run"][field]
            self.artifact["workflow_run"][field] = value
            with self.subTest(artifact_field=field), self.assertRaises(contract.ContractError):
                self.discover()
            self.artifact["workflow_run"][field] = saved


class Android12NoMountEvidenceTests(freshness_fixture.SyntheticFreshnessMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from tools import refresh_android12_components as android12
        self.a = android12
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.shared = self.root / '.github/config/nomount.json'
        self.shared.parent.mkdir(parents=True)
        self.pair = copy.deepcopy(contract.LEGACY_CONTRACT)
        self.shared.write_text(json.dumps(self.pair))
        patch = mock.patch.object(android12, 'NOMOUNT_CONTRACT', self.shared)
        patch.start()
        self.addCleanup(patch.stop)
        self.build = self.root / 'build-gki-5.10.sh'
        self.validator = self.root / 'tests/validate-host-build.sh'
        self.validator.parent.mkdir()
        self.report = self.root / 'reproducibility/latest-component-refresh.json'
        self.report.parent.mkdir()
        self.approval = self.report.with_name('latest-component-refresh-approval.json')
        text = (ROOT / 'build-gki-5.10.sh').read_text()
        for name in ('EXPECTED_NORMAL_IMAGE_SHA256', 'EXPECTED_NORMALIZED_CONFIG_SHA256'):
            text = android12.replace_assignment(text, name, android12.one_assignment(text, name), '0' * 64)
        text = android12.replace_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE', android12.one_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE'), android12.pending_calibration_source(text))
        self.build.write_text(text)
        # Construct an unchanged legacy snapshot from current pins. Retaining a
        # modern transition's relation fields while dropping its proof is invalid.
        from tests.test_refresh_android12_components import source_transition_plan
        self.plan = source_transition_plan(android12, text, None)
        self.report.write_text(json.dumps(self.plan))
        self.validator.write_text(android12.sync_integrity_hashes(text, (ROOT / 'tests/validate-host-build.sh').read_text()))
        self.approval.write_text(json.dumps(android12.pending_refresh_approval(self.plan)))

    def freeze(self, mutate_result=None):
        a = self.a
        text = self.build.read_text()
        candidate = '8' * 40
        k = self.plan['kernelsu']
        result = {'schema_version': 1, 'kind': 'android12-gki-calibration',
                  'host_contract': a.current_host_contract(text),
                  'candidate_repository_commit': candidate, 'base_repository_commit': self.plan['base_repository_commit'],
                  'refresh_plan_sha256': a.sha256_bytes(self.report.read_bytes()), 'forgejo_run_id': 999999, 'forgejo_run_attempt': 1,
                  'freshness': dict.fromkeys(['pre_build', 'post_compile', 'pre_package'], 'passed'),
                  'kernel_release': a.one_assignment(text, 'EXPECTED_KERNEL_RELEASE'), 'nomount': self.pair,
                  'susfs_patches': a.SUSFS_PATCH_IDENTITY, 'selected_source': self.plan['selected_source'],
                  'resolved_manifest': self.plan['resolved_manifest'],
                  'kernelsu': {'version': k['expected_version'], 'tag': k['version_tag'], 'tag_object': k['version_tag_object'], 'tag_commit': k['version_tag_commit']},
                  'toolchain': {'name': a.one_assignment(text, 'TOOLCHAIN_NAME'), 'version': a.one_assignment(text, 'TOOLCHAIN_CLANG_VERSION')},
                  'hashes': {'normal_image_sha256': '1a' * 32, 'normalized_config_sha256': '3c' * 32},
                  'terminal_reason': 'calibration-sentinel', 'publishable': False}
        result.update(freshness_fixture.calibration_phases(self.plan))
        if mutate_result is not None:
            mutate_result(result)
        path = self.root / 'SYNTHETIC-NO-BUILD-calibration.json'
        path.write_text(json.dumps(result))
        a.freeze_calibration(self.build, self.validator, path, f'forgejo-refresh-run-999999-commit-{candidate}',
                             plan_path=self.report, approval_path=self.approval, approving_actor='fixture-only',
                             repository_commit=candidate, run_id='999999', run_attempt='1', expected_plan_sha256=result['refresh_plan_sha256'])
        return json.loads(self.approval.read_text())

    def validate(self, approval=None):
        self.a.validate_refresh_approval_evidence(
            json.loads(self.approval.read_text()) if approval is None else approval, self.plan,
            plan_path=self.report, build_text=self.build.read_text(), pending_approval=self.a.pending_refresh_approval(self.plan))
        evidence = json.loads(self.approval.read_text()) if approval is None else approval
        if evidence != self.a.pending_refresh_approval(self.plan):
            self.a.validate_calibration_binding(evidence, self.build.read_text(), self.a.calibration_bindings(self.validator.read_text()))

    def validate_host_evidence(self, environment=None, *, expected_host_rejection=False):
        from tests.test_refresh_android12_components import run_refresh_source_evidence_validator
        result = run_refresh_source_evidence_validator(
            self.validator, self.build, self.report, self.approval,
            environment={} if environment is None else environment, nomount_contract_path=self.shared,
        )
        if expected_host_rejection:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('binding host contract is absent or changed', result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)

    def advance(self, marker):
        pair = modern(self.pair)
        pair['commit'] = marker * 40
        pair['kernel_source_tree'] = marker * 40
        code = str(412 + ord(marker) - ord('b'))
        name = f"NoMount-v2.0.0-dev-{marker * 7}-{code}"
        pair['module_properties'].update(version=f"v2.0.0 ({code}-{marker * 7}-dev)", versionCode=code)
        pair['module_build'].update(head_sha=pair['commit'], head_branch='dev')
        pair['module_artifact_name'] = name
        pair['module_asset_path'] = f'resources/nomount/{name}.zip'
        pair['module_asset_url'] = f"https://nightly.link/maxsteeel/nomount/actions/runs/{pair['module_build']['run_id']}/{name}.zip"
        contract.validate_contract(pair)
        self.shared.write_text(json.dumps(pair))
        return pair

    def assert_ordinary_build_rejects_stale(self, *, stale=True):
        # Execute the exact early Python guard used by load_nomount_contract;
        # no build setup or compilation is reached.
        guard = (ROOT / 'build-gki-5.10.sh').read_text().split("<<'PYTHON'\n", 1)[1].split('\nPYTHON', 1)[0]
        bootstrap = f"import sys, pathlib; sys.path.insert(0, {str(ROOT / 'tools')!r}); import refresh_android12_components as refresh; refresh.NOMOUNT_CONTRACT = pathlib.Path({str(self.shared)!r})\n"
        result = subprocess.run([sys.executable, '-c', bootstrap + guard, str(self.root)], capture_output=True, text=True)
        if stale:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('build-contract calibration is stale', result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_emitted_freeze_approval_passes_full_nomount_helper(self):
        from tests.test_nomount_contract import NoMountContractTests
        approval = self.freeze()
        self.validate(approval)
        NoMountContractTests().assert_android12_frozen_calibration_source(
            self.a.one_assignment(self.build.read_text(), 'CONFIG_HASH_CALIBRATION_SOURCE'), approval)

    def test_historical_frozen_and_carried_pairs_remain_valid(self):
        approval = self.freeze()
        self.advance('b')
        self.assertTrue(self.a.calibration_is_stale(self.build.read_text()))
        self.validate(approval)
        self.assert_ordinary_build_rejects_stale()
        for field, value in (("refresh_plan_sha256", "0" * 64), ("calibration_sha256", "0" * 64), ("selected_source", {}), ("resolved_manifest", {}), ("nomount", modern(self.pair))):
            with self.subTest(frozen_tamper=field), self.assertRaises(self.a.RefreshError):
                self.validate({**approval, field: value})
        for field in ("commit", "module_asset_sha256", "module_properties", "module_build"):
            bad = copy.deepcopy(approval)
            bad["nomount"][field] = "f" * 64 if field == "module_asset_sha256" else {}
            with self.subTest(module_tamper=field), self.assertRaises(self.a.RefreshError):
                self.validate(bad)
        # The family plan and approval are retained, independent of live pair B.
        for name, item in self.plan['components'].items():
            self.plan['components'][name] = {**self.a.COMPONENTS[name],
                'old': item['new'], 'new': item['new'], 'old_tree': item['new_tree'], 'new_tree': item['new_tree'],
                'new_subject': 'historical unchanged tree', 'relation': 'unchanged', 'changed_paths': [], 'forward_commit_count': 0}
        k = self.plan['kernelsu']
        self.plan['kernelsu'] = {key: k[key] for key in ('merge_base', 'expected_version', 'version_tag', 'version_tag_object', 'version_tag_commit')}
        self.plan['kernelsu'].update(current_tag='v0.0.1', current_tag_object='9' * 40, current_tag_commit='9' * 40)
        self.plan['calibration_required'] = False
        self.report.write_text(json.dumps(self.plan))
        carried = {key: approval[key] for key in ('schema_version', 'approving_actor', 'candidate_parent_commit', 'calibration_sha256', 'selected_source', 'resolved_manifest', 'nomount')}
        carried.update(status='calibration-carried-forward-unconsumed-kernel-patches', refresh_plan_sha256=self.a.sha256_bytes(self.report.read_bytes()),
                       prior_refresh_plan_sha256=approval['refresh_plan_sha256'], calibration_source=self.a.one_assignment(self.build.read_text(), 'CONFIG_HASH_CALIBRATION_SOURCE'))
        self.validate(carried)
        self.approval.write_text(json.dumps(carried))
        self.validate_host_evidence()
        from tests import test_nomount_contract as gate
        with mock.patch.object(gate, 'ROOT', self.root), mock.patch.object(gate, 'BUILD_12', self.build):
            gate.NoMountContractTests().assert_android12_frozen_calibration_source(carried['calibration_source'], carried)
        for evidence in (carried,):
            for field, value in (('refresh_plan_sha256', '0' * 64), ('calibration_sha256', 'f' * 64), ('selected_source', {}), ('resolved_manifest', {}), ('nomount', modern(self.pair))):
                with self.subTest(field=field), self.assertRaises(self.a.RefreshError):
                    self.validate({**evidence, field: value})

    def test_current_pending_label_cannot_replace_the_reviewed_family_pair(self):
        self.advance('b')
        text = self.build.read_text()
        self.build.write_text(self.a.replace_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE',
            self.a.one_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE'), self.a.pending_calibration_source(text)))
        with self.assertRaises(self.a.RefreshError):
            self.validate()

    def test_modern_pending_pair_is_owned_by_android12(self):
        self.pair = modern(self.pair)
        self.shared.write_text(json.dumps(self.pair))
        self.plan['nomount'] = self.pair
        self.report.write_text(json.dumps(self.plan))
        self.approval.write_text(json.dumps(self.a.pending_refresh_approval(self.plan)))
        text = self.build.read_text()
        self.build.write_text(self.a.replace_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE',
            self.a.one_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE'), self.a.pending_calibration_source(text)))
        self.test_pending_pair_survives_two_advances_and_unchanged_plan()

    def test_modern_plan_pending_and_frozen_bind_candidate_and_phase_evidence(self):
        # Explicit modern review, even when the checkout retains a legacy plan.
        self.plan.update(schema_version=2, nomount_transition={
            'old': self.pair, 'new': self.pair, 'audit': None})
        field = self.a.official_freshness.FIELD
        self.plan[field] = freshness_fixture.reprove(self.plan)
        # Observed official advances and symlink closure must survive calibration;
        # regenerating generic proof here would lose the reviewed consumed inputs.
        proof = self.plan[field]
        proof.update(observed_official_head='e' * 40 if proof['sync_commit'] != 'e' * 40 else 'd' * 40,
                     official_forward_count=3)
        for inventory in ('consumed_official_kernel', 'consumed_integration_kernel'):
            proof[inventory]['resolved_links'] = {'kernel/include/uapi': '040000 tree ' + '5' * 40 + '\tuapi'}
        self.report.write_text(json.dumps(self.plan, indent=2, sort_keys=True) + '\n')
        self.approval.write_text(json.dumps(self.a.pending_refresh_approval(self.plan)))
        candidate = {'GKI_REFRESH_PLAN_FILE': str(self.report),
                     'GKI_REFRESH_PLAN_SHA256': self.a.sha256_bytes(self.report.read_bytes()),
                     'SOURCE_RETARGET': 'false'}
        self.validate()
        self.validate_host_evidence(candidate)
        paths = (self.build, self.validator, self.report, self.approval)
        pending = {path: path.read_bytes() for path in paths}
        for phase in ('pre_build', 'post_compile', 'pre_package'):
            with self.subTest(missing_phase=phase), self.assertRaises(self.a.official_freshness.FreshnessError):
                self.freeze(lambda result: result[field].pop(phase))
            self.assertEqual(pending, {path: path.read_bytes() for path in paths})
        with self.assertRaises(self.a.official_freshness.FreshnessError):
            self.freeze(lambda result: result[field]['post_compile'].update(integration='0' * 40))
        self.assertEqual(pending, {path: path.read_bytes() for path in paths})
        self.freeze()
        calibration = json.loads((self.root / 'SYNTHETIC-NO-BUILD-calibration.json').read_text())
        self.assertEqual(calibration[field], dict.fromkeys(('pre_build', 'post_compile', 'pre_package'), proof))
        self.a.official_freshness.validate_phases(
            calibration[field], *self.a.official_freshness.plan_tuple(self.plan),
            recorded=self.plan[field])
        self.validate()
        self.validate_host_evidence(candidate)
        # The ordinary child has no candidate-only environment.
        self.validate_host_evidence({})

        good = self.report.read_bytes(), self.approval.read_bytes()
        for field, value in (('official_kernel_freshness', {}), ('unexpected', True)):
            with self.subTest(plan_tamper=field):
                bad = {**self.plan, field: value}
                self.report.write_text(json.dumps(bad, indent=2, sort_keys=True) + '\n')
                approval = json.loads(good[1])
                approval['refresh_plan_sha256'] = self.a.sha256_bytes(self.report.read_bytes())
                self.approval.write_text(json.dumps(approval))
                with self.assertRaises(AssertionError):
                    self.validate_host_evidence({})
        self.report.write_bytes(good[0])
        self.approval.write_bytes(good[1])

    def test_calibration_binding_rejects_coordinated_pair_and_hash_tampering(self):
        pending_build = self.build.read_text()
        approval = self.freeze()
        changed = modern(self.pair)
        self.plan['nomount'] = changed
        self.report.write_text(json.dumps(self.plan))
        bad = {**approval, 'nomount': changed, 'refresh_plan_sha256': self.a.sha256_bytes(self.report.read_bytes())}
        with self.assertRaisesRegex(self.a.RefreshError, 'binding NoMount'):
            self.validate(bad)
        self.plan['nomount'] = self.pair
        self.report.write_text(json.dumps(self.plan))
        for field in ('EXPECTED_NORMAL_IMAGE_SHA256', 'EXPECTED_NORMALIZED_CONFIG_SHA256'):
            original = self.build.read_text()
            self.build.write_text(self.a.replace_assignment(original, field, self.a.one_assignment(original, field), 'f' * 64))
            with self.subTest(field=field), self.assertRaisesRegex(self.a.RefreshError, 'binding changed'):
                self.validate(approval)
            self.build.write_text(original)

        # Reuse the real run-644 binding without adding a NoMount field to it.
        # Coordinating the plan, approval and live pair must not rebind its Image.
        binding_bytes = self.a.calibration_binding_region(self.validator.read_text())[1]
        digest, binding = next((digest, binding) for digest, binding in
            self.a.calibration_bindings(self.validator.read_text()).items()
            if binding['forgejo_run_id'] == 644)
        self.assertNotIn('nomount', binding)
        text = self.build.read_text()
        for field in ('EXPECTED_NORMAL_IMAGE_SHA256', 'EXPECTED_NORMALIZED_CONFIG_SHA256'):
            text = self.a.replace_assignment(text, field, self.a.one_assignment(text, field), binding[field])
        text = self.a.replace_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE',
            self.a.one_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE'),
            f"forgejo-refresh-run-{binding['forgejo_run_id']}-commit-{binding['candidate_repository_commit']}")
        self.build.write_text(text)
        self.plan.pop('nomount')
        self.report.write_text(json.dumps(self.plan))
        legacy = {**{field: binding[field] for field in
            ('forgejo_run_id', 'forgejo_run_attempt', 'candidate_repository_commit')},
            'schema_version': 1, 'approving_actor': 'fixture-only',
            'candidate_parent_commit': self.plan['base_repository_commit'],
            'refresh_plan_sha256': self.a.sha256_bytes(self.report.read_bytes()),
            'calibration_sha256': digest, 'selected_source': self.plan['selected_source'],
            'resolved_manifest': self.plan['resolved_manifest']}
        self.approval.write_text(json.dumps(legacy))
        historical_bytes = self.approval.read_bytes(), self.report.read_bytes()
        with self.assertRaisesRegex(self.a.RefreshError, 'binding host contract'):
            self.validate()
        self.validate_host_evidence(expected_host_rejection=True)
        self.assert_ordinary_build_rejects_stale()
        live = self.advance('b')
        with self.assertRaisesRegex(self.a.RefreshError, 'binding host contract'):
            self.validate()
        self.validate_host_evidence(expected_host_rejection=True)
        self.assert_ordinary_build_rejects_stale()
        self.assertEqual(historical_bytes, (self.approval.read_bytes(), self.report.read_bytes()))
        self.plan['nomount'] = live
        self.report.write_text(json.dumps(self.plan))
        bad = {**legacy, 'nomount': live, 'refresh_plan_sha256': self.a.sha256_bytes(self.report.read_bytes())}
        self.approval.write_text(json.dumps(bad))
        # The coordinated approval still passes the independent plan checks.
        self.a.validate_refresh_approval_evidence(bad, self.plan, plan_path=self.report,
            build_text=text, pending_approval=self.a.pending_refresh_approval(self.plan))
        with self.subTest(legacy_gate='binding'), self.assertRaisesRegex(self.a.RefreshError, 'binding NoMount'):
            self.validate()
        with self.subTest(legacy_gate='fresh-process-build-guard'):
            self.assert_ordinary_build_rejects_stale()
        self.assertEqual(binding_bytes, self.a.calibration_binding_region(self.validator.read_text())[1])

        # A newly calibrated rich binding for the live pair still builds normally.
        self.pair = live
        self.build.write_text(self.a.replace_assignment(pending_build, 'CONFIG_HASH_CALIBRATION_SOURCE',
            self.a.one_assignment(pending_build, 'CONFIG_HASH_CALIBRATION_SOURCE'), self.a.pending_calibration_source(pending_build)))
        self.freeze()
        self.validate()
        self.validate_host_evidence()
        self.assert_ordinary_build_rejects_stale(stale=False)

    def test_pending_pair_survives_two_advances_and_unchanged_plan(self):
        prior = self.pair
        other = self.report.with_name('android15-6.6-component-refresh.json')
        for marker in ('b', 'c', 'c'):
            current = self.advance(marker)
            transition = {'old': prior, 'new': current, 'audit': None if prior == current else {
                'merge_base': prior['commit'], 'commits': [current['commit']], 'changed_paths': ['kernel/src/main.c'],
                'old_kernel_source_tree': prior['kernel_source_tree'], 'new_kernel_source_tree': current['kernel_source_tree']}}
            refresh.validate_transition(transition, current, applied=True)
            other.write_text(json.dumps({'nomount': transition}))
            with self.subTest(marker=marker):
                self.assertTrue(self.a.calibration_is_stale(self.build.read_text()))
                self.assertFalse(self.a.calibration_is_pending(self.build.read_text()))
                self.validate()
                self.validate_host_evidence()
                self.assert_ordinary_build_rejects_stale()
            prior = current
        before = self.build.read_text()
        self.build.write_text(before.replace(contract.pending_identity_label(self.pair), 'nomount-unknown-pending'))
        with self.assertRaises(self.a.RefreshError):
            self.a.calibration_is_pending(self.build.read_text())
        self.build.write_text(before)
        for field, value in (('selected_source', {}), ('resolved_manifest', {}), ('nomount', contract.load_contract(self.shared))):
            bad = {**self.plan, field: value}
            self.report.write_text(json.dumps(bad))
            with self.subTest(tamper=field), self.assertRaises(self.a.RefreshError):
                self.a.calibration_is_pending(before)
        self.report.write_text(json.dumps(self.plan))


class SnapshotFreshnessTests(SnapshotFixture, unittest.TestCase):
    def test_android12_semantic_proof_controls_all_three_phases(self):
        text = (ROOT / "build-gki-5.10.sh").read_text()
        start = text.index("assert_latest_component_refs() {")
        function = text[start:text.index("\n}\n", start) + 3]
        script = '''
stage() { :; }
die() { echo "$*" >&2; exit 1; }
assert_selected_lts_head() { :; }
assert_remote_tag_identity() { :; }
assert_kernelsu_freshness() { :; }
assert_remote_ref_head() { :; }
assert_kernel_patches_freshness() { :; }
python3() {
  if [[ "$1" == */nomount_refresh.py ]]; then
    [[ "$2" == --contract && "$3" == "$NOMOUNT_CONTRACT" ]] || return 1
    echo "NoMount proof checked at $phase"
    return "$PROOF_STATUS"
  fi
}
''' + function + '\nassert_latest_component_refs "$PHASE"\necho finished\n'
        for phase in ("pre_build", "post_compile", "pre_package"):
            for status in (0, 1):
                env = dict(os.environ, RELEASE_MODE='rolling', WORKSPACE=str(ROOT), NOMOUNT_CONTRACT=str(contract.CONTRACT_PATH),
                           PHASE=phase, PROOF_STATUS=str(status))
                result = subprocess.run(["bash", "-ec", script], env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn("NoMount proof checked at " + phase, result.stdout)
                self.assertEqual("finished" in result.stdout, status == 0)

    def test_actual_crowdin_successor_preserves_exact_approved_pair(self):
        before = copy.deepcopy(self.pair)
        self.assertEqual(refresh.assert_current(self.pair, refresh.CROWDIN_HEAD), refresh.SNAPSHOT_FRESHNESS)
        self.assertEqual(self.pair, before)
        self.assertNotEqual(self.pair["module_build"]["head_sha"], refresh.CROWDIN_HEAD)
        transition = {"old": self.pair, "new": self.pair, "audit": None,
                      "freshness": copy.deepcopy(refresh.SNAPSHOT_FRESHNESS)}
        self.assertFalse(refresh.validate_transition(transition, self.pair, applied=True))
        refresh.assert_transition_live(transition, lambda *_: refresh.CROWDIN_HEAD)
        for field in transition["freshness"]:
            bad = copy.deepcopy(transition)
            bad["freshness"][field] = None
            with self.subTest(field=field), self.assertRaises(contract.ContractError):
                refresh.validate_transition(bad, self.pair)

    def test_code_build_mode_unknown_path_and_incomplete_inventory_fail(self):
        for path in ("kernel", "module", "userspace", ".github", "README.md", ".gitattributes"):
            entry = next(e for e in self.after["tree"] if e["path"] == path)
            for key, value in (("sha", "f" * 40), ("mode", "100755")):
                original = entry[key]
                entry[key] = value
                with self.subTest(path=path, key=key), self.assertRaises(contract.ContractError):
                    refresh.assert_current(self.pair, refresh.CROWDIN_HEAD)
                entry[key] = original
        self.after["tree"].append(dict(path="unknown", mode="100644", type="blob", sha="f" * 40))
        with self.assertRaises(contract.ContractError):
            refresh.assert_current(self.pair, refresh.CROWDIN_HEAD)
        self.after["tree"].pop()
        self.after["truncated"] = True
        with self.assertRaises(contract.ContractError):
            refresh.assert_current(self.pair, refresh.CROWDIN_HEAD)

    def test_only_exact_crowdin_addition_is_allowed(self):
        before = self.responses["git/trees/" + refresh.SNAPSHOT_FRESHNESS["consumed_tree"]]
        addition = self.after["tree"].pop()
        with self.assertRaises(contract.ContractError):
            refresh.assert_current(self.pair, refresh.CROWDIN_HEAD)
        self.after["tree"].append(addition)
        for field, value in (("sha", "f" * 40), ("mode", "100755")):
            with mock.patch.dict(addition, {field: value}), self.subTest(field=field), self.assertRaises(contract.ContractError):
                refresh.assert_current(self.pair, refresh.CROWDIN_HEAD)
        before["tree"].append(copy.deepcopy(addition))
        with self.assertRaises(contract.ContractError):
            refresh.assert_current(self.pair, refresh.CROWDIN_HEAD)

    def test_nonforward_rewrite_merge_and_unknown_intervening_commit_fail(self):
        obj = self.responses["git/commits/" + refresh.CROWDIN_HEAD]
        for parents in ([], [{"sha": "f" * 40}], [{"sha": refresh.APPROVED_COMMIT}, {"sha": "f" * 40}]):
            obj["parents"] = parents
            with self.subTest(parents=parents), self.assertRaises(contract.ContractError):
                refresh.assert_current(self.pair, refresh.CROWDIN_HEAD)
        for head in ("353f9f16d62661f7d56ba58d7730b80ec96c8e47", "3e477182d150661d0ec2b4b8a95e3e4c8dfb8365", "f" * 40, ""):
            with self.subTest(head=head), self.assertRaises(contract.ContractError):
                refresh.assert_current(self.pair, head)

    def test_wrong_pair_run_and_expired_or_replaced_artifact_fail(self):
        for field, value in (("head_sha", refresh.CROWDIN_HEAD), ("id", refresh.APPROVED_RUN + 1),
                             ("head_branch", "master"), ("conclusion", "failure")):
            with mock.patch.dict(self.run, {field: value}), self.subTest(field=field), self.assertRaises(contract.ContractError):
                refresh.assert_current(self.pair, refresh.CROWDIN_HEAD)
        for field, value in (("expired", True), ("id", 1), ("digest", "sha256:" + "f" * 64), ("size_in_bytes", 1)):
            with mock.patch.dict(self.artifact, {field: value}), self.subTest(field=field), self.assertRaises(contract.ContractError):
                refresh.assert_current(self.pair, refresh.CROWDIN_HEAD)
        bad = copy.deepcopy(self.pair)
        bad["module_build"]["head_sha"] = refresh.CROWDIN_HEAD
        with self.assertRaises(contract.ContractError):
            refresh.assert_current(bad, refresh.CROWDIN_HEAD)
        bad = copy.deepcopy(self.pair)
        bad["module_build"]["artifact_id"] += 1
        with self.assertRaises(contract.ContractError):
            refresh.assert_current(bad, refresh.CROWDIN_HEAD)

    def test_final_gate_rejects_tip_drift_including_during_proof(self):
        transition = {"old": self.pair, "new": self.pair, "audit": None, "freshness": refresh.SNAPSHOT_FRESHNESS}
        for tips in (["f" * 40], [refresh.CROWDIN_HEAD, "f" * 40]):
            with self.subTest(tips=tips), self.assertRaises(contract.ContractError):
                refresh.assert_transition_live(transition, mock.Mock(side_effect=tips))
        from tools import kernelsu_semantic_freshness as remote
        with mock.patch.object(sys, "argv", ["nomount_refresh.py", "--contract", "unused", "--live", refresh.CROWDIN_HEAD]), \
                mock.patch.object(contract, "load_contract", return_value=self.pair), \
                mock.patch.object(remote, "exact_remote_branch", return_value="f" * 40):
            with self.assertRaises(contract.ContractError):
                refresh.main()


class SnapshotLifecycleTests(SnapshotFixture, freshness_fixture.SyntheticFreshnessMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"])
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.old = copy.deepcopy(contract.LEGACY_CONTRACT)
        self.new = self.pair
        # Synthetic ZIP for offline transaction tests; production fingerprint is
        # tested above and real upstream bytes are checked by the live probe.
        from tests.test_nomount_contract import write_module_zip
        asset = self.root / "synthetic.zip"
        write_module_zip(asset, "\n".join(f"{k}={v}" for k, v in self.new["module_properties"].items()))
        self.payload = asset.read_bytes()
        self.new.update(module_asset_sha256=hashlib.sha256(self.payload).hexdigest(), module_asset_size=len(self.payload))
        self.new["module_build"]["artifact_digest"] = "sha256:" + self.new["module_asset_sha256"]
        self.artifact.update(digest=self.new["module_build"]["artifact_digest"], size_in_bytes=len(self.payload))
        digest = hashlib.sha256(json.dumps(self.new, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        from tools import refresh_android12_components as android12
        for patch in (mock.patch.object(refresh, "APPROVED_PAIR_SHA256", digest),
                      mock.patch.object(android12, "ls_remote", return_value=refresh.CROWDIN_HEAD),
                      mock.patch.object(android15, "ls_remote", return_value=refresh.CROWDIN_HEAD)):
            patch.start()
            self.addCleanup(patch.stop)
        self.responses[f"compare/{self.old['commit']}...{refresh.APPROVED_COMMIT}?per_page=100"] = {
            "status": "ahead", "ahead_by": 1, "behind_by": 0, "total_commits": 1,
            "base_commit": {"sha": self.old["commit"]}, "merge_base_commit": {"sha": self.old["commit"]},
            "commits": [{"sha": refresh.APPROVED_COMMIT}], "files": [{"filename": "crowdin.yml"}]}

    def discover(self, *, payload=None):
        with mock.patch.object(contract, "load_contract", return_value=self.old), \
                mock.patch.object(contract, "cached_asset"), \
                mock.patch.object(refresh, "kernel_tree", side_effect=lambda sha: (
                    self.old if sha == self.old["commit"] else self.new)["kernel_source_tree"]), \
                mock.patch.object(refresh, "request_bytes", return_value=self.payload if payload is None else payload):
            return refresh.discover(ROOT, self.root, lambda *_: refresh.CROWDIN_HEAD)

    def test_discovery_retains_consumed_pair_and_records_tip(self):
        transition = self.discover()
        self.assertEqual(transition["new"], self.new)
        self.assertEqual(transition["freshness"], refresh.SNAPSHOT_FRESHNESS)
        self.assertEqual(transition["audit"]["commits"][-1], refresh.APPROVED_COMMIT)
        self.assertEqual(refresh.asset_bytes(transition, self.root), self.payload)
        self.assertTrue(refresh.validate_transition(transition, self.old))
        self.old = self.new
        retained = self.discover()
        self.assertFalse(refresh.validate_transition(retained, self.new))
        self.assertEqual(retained["freshness"], transition["freshness"])
        self.assertFalse(any("actions/workflows/" in call.args[0] for call in self.api_mock.call_args_list))

    def test_corrupt_snapshot_download_fails(self):
        with self.assertRaises(contract.ContractError):
            self.discover(payload=self.payload + b"corrupt")

    def test_android12_calibration_reproves_snapshot_and_binds_consumed_pair(self):
        fixture = Android12NoMountEvidenceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.pair = self.new
        fixture.shared.write_text(json.dumps(self.new))
        a = fixture.a
        text = fixture.build.read_text()
        text = a.replace_assignment(text, "CONFIG_HASH_CALIBRATION_SOURCE", a.one_assignment(text, "CONFIG_HASH_CALIBRATION_SOURCE"), a.pending_calibration_source(text))
        fixture.build.write_text(text)
        from tests.test_refresh_android12_components import source_transition_plan
        fixture.plan = source_transition_plan(a, text, None, modern=True)
        fixture.plan["nomount_transition"]["freshness"] = refresh.SNAPSHOT_FRESHNESS
        fixture.report.write_text(json.dumps(fixture.plan))
        with mock.patch.object(a, "ls_remote", return_value="f" * 40), self.assertRaises(contract.ContractError):
            fixture.freeze()
        approval = fixture.freeze()
        self.assertEqual(approval["nomount"], self.new)

    def test_android15_calibration_reproves_snapshot_and_binds_consumed_pair(self):
        from tests.test_refresh_android15_6_6_components import RefreshAndroid1566Test, plan, tool
        fixture = RefreshAndroid1566Test()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.tmp.cleanup)
        shared = fixture.root / ".github/config/nomount.json"
        shared.parent.mkdir(parents=True)
        shared.write_text(json.dumps(self.new))
        asset = fixture.root / "cache" / pathlib.Path(self.new["module_asset_path"]).name
        asset.parent.mkdir(parents=True)
        asset.write_bytes(self.payload)
        with mock.patch.object(tool, "NOMOUNT_CONTRACT", shared), \
                mock.patch.object(contract, "CONTRACT_PATH", shared), \
                mock.patch.dict(os.environ, GKI_NOMOUNT_CACHE_DIR=str(asset.parent)), \
                mock.patch.object(tool, "ls_remote", return_value=refresh.CROWDIN_HEAD):
            candidate = plan()
            candidate["recalibration_requested"] = True
            candidate["nomount"] = {"old": self.new, "new": self.new, "audit": None, "freshness": refresh.SNAPSHOT_FRESHNESS}
            fixture.report = fixture.root / "reproducibility/android15-6.6-component-refresh.json"
            fixture.report.parent.mkdir()
            prior = copy.deepcopy(candidate)
            prior["nomount"] = {"old": self.old, "new": self.old, "audit": None}
            fixture.report.write_text(json.dumps(prior))
            fixture.assert_freeze_binds_candidate(candidate)
        self.assertEqual(json.loads(fixture.approval.read_text())["nomount"], self.new)

    test_android12_apply = NoMountRefreshTests.test_android12_independently_applies_reviewed_pair_and_rolls_back
    test_android15_apply = NoMountRefreshTests.test_pair_apply_rolls_back_contract_asset_profile_report_and_approval


if __name__ == "__main__":
    unittest.main()
