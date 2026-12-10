#!/usr/bin/env python3
import copy
from datetime import datetime, timezone
import gzip
import hashlib
import importlib.util
import json
import os
import pathlib
import pty
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
from tools import refresh_android15_6_6_components as tool
from tests.bakasu_producer_fixture import Android15Fixture

CONTRACT_SPEC = importlib.util.spec_from_file_location(
    "gki_6_6_contract_for_refresh_test", ROOT / "tools/gki_6_6_contract.py")
if CONTRACT_SPEC is None or CONTRACT_SPEC.loader is None:
    raise AssertionError("Generic Android GKI 6.6 contract tool is not importable")
contract_tool = importlib.util.module_from_spec(CONTRACT_SPEC)
CONTRACT_SPEC.loader.exec_module(contract_tool)


H = lambda c: c * 40
S = lambda c: c * 64
OLD_SOURCE_HEAD = "0380f96e36da2491a299b5429a6bda378c69e09e"
LIVE_SOURCE_HEAD = "d8db4cf8c94dfd1f15b856d1ed22e355fddf1ce6"


def legacy_resolved_manifest() -> bytes:
    # Immutable historical blob, independent of the moving candidate manifest.
    raw = (ROOT / 'tests/fixtures/android15-legacy-resolved-manifest.xml').read_bytes()
    if hashlib.sha256(raw).hexdigest() != "0570e353e73138c31bec0de155ef8b4e93650f52aa987aa7404e73ac67a247cc":
        raise AssertionError("legacy resolved-manifest fixture is not exact")
    return raw

AUDITED_KERNELSU_OLD = "daf1347b3ca1b8bd78d37a9024e6e7de6863534c"
AUDITED_KERNELSU_NEW = "1ce76ef55805697fcfa56aa18fb8dacd06b0dafb"
AUDITED_KERNELSU_TREE_RECORDS = {
    f"{AUDITED_KERNELSU_NEW}:kernel/setup.sh":
        "100755 blob 94b94d9546f21cadca3bc87ab96b1bc97330911e\tkernel/setup.sh",
    f"{AUDITED_KERNELSU_NEW}:kernel/Kbuild":
        "100644 blob f51f739a6162572d4ab71a8eae22855fb5250c21\tkernel/Kbuild",
    f"{AUDITED_KERNELSU_NEW}:kernel/Kconfig":
        "100644 blob 1f30a997c9756a80b9946a9be74cefe4d5d9c1d5\tkernel/Kconfig",
    f"{AUDITED_KERNELSU_OLD}:kernel/manager/apk_sign.c":
        "100644 blob 63d3edd9d8e766afd4fc9b1dc044ed16eeaf99f6\tkernel/manager/apk_sign.c",
    f"{AUDITED_KERNELSU_NEW}:kernel/manager/apk_sign.c":
        "100644 blob e40aa9eea69c4675d81ff64919da87f2ee4110b2\tkernel/manager/apk_sign.c",
    f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image.rs":
        "100644 blob 40d0a2dacf44d70622e964e3d314dd6c9b4d3f9a\tuserspace/ksud/src/lkm_image.rs",
    f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image_bootstrap.S":
        "100644 blob 0ae6eba0d4437bc201566303e8769cff0e038bc0\tuserspace/ksud/src/lkm_image_bootstrap.S",
    f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image_btf.rs":
        "100644 blob 1645568d5a7ff56788adfa71f7df81b190982cd5\tuserspace/ksud/src/lkm_image_btf.rs",
}




def config():
    return json.loads((ROOT / ".github/config/android15-6.6.json").read_text())




def nomount_transition():
    from tests.refresh_lifecycle_fixture import nomount_transition as transition
    return transition(tool.nomount_identity())


def synthetic_pending_calibration(values):
    return tool.pending_calibration()



def install_synthetic_nomount(test):
    from tests.nomount_fixture import own_nomount_pair
    work = tempfile.TemporaryDirectory()
    test.addCleanup(work.cleanup)
    root = pathlib.Path(work.name)
    pair = own_nomount_pair(test, tool, root)
    reviewed = root/'reproducibility/android15-6.6-component-refresh.json'
    reviewed.parent.mkdir()
    from tests.refresh_lifecycle_fixture import nomount_transition as transition
    reviewed.write_text(json.dumps({'schema_version': 3, 'family': 'android15-6.6', 'nomount': transition(pair)}))


def install_nomount_observation(test):
    """Own observations through reproof; borrow an enclosing snapshot's API data."""
    from tests.nomount_fixture import SnapshotFixture, SnapshotObservation
    observation = getattr(getattr(tool.nomount_refresh.api, "side_effect", None), "__self__", None)
    if not isinstance(observation, SnapshotFixture):
        observation = SnapshotObservation()
        observation.setUp()
        test.addCleanup(observation.doCleanups)
    # A nested SnapshotLifecycle fixture owns its synthetic artifact metadata and
    # cleanup. Do not replace those API responses with the default recorded pair.
    original_remote = tool.ls_remote
    def remote(url, ref):
        transition = nomount_transition()
        pair = transition["new"]
        if (url, ref) == (pair["repository"], pair["source_ref"]):
            return transition.get("freshness", {}).get("observed_head", pair["commit"])
        return original_remote(url, ref)
    patch = mock.patch.object(tool, "ls_remote", side_effect=remote)
    patch.start()
    test.addCleanup(patch.stop)


def plan(changed=True):
    from tests.refresh_lifecycle_fixture import plan as lifecycle_plan
    result = lifecycle_plan('a15', data=config())
    result['base_repository_commit'] = H('e')
    if changed:
        item = result['components']['susfs']
        new = H('f') if item['old'] != H('f') else H('d')
        item.update(new=new, new_tree=new, relation='forward',
                    changed_paths=['M\tfixture.c'], forward_commit_count=1)
        result.update(changes_detected=True, calibration_required=True)
    tool.validate_plan(result, config())
    return result







def tampered(value):
    if isinstance(value, list):
        return value + ["tampered"]
    if isinstance(value, int):
        return value + 1
    if value is None:
        return 0
    if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40,64}", value):
        return ("0" if value[0] != "0" else "1") + value[1:]
    return str(value) + "-tampered"


class FileModeTests(unittest.TestCase):
    def test_writes_and_rollback_keep_the_file_mode(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            work = pathlib.Path(directory)
            script, removed = work / 'build.sh', work / 'removed.sh'
            for path in (script, removed):
                path.write_bytes(b'old')
                path.chmod(0o755)
            tool.atomic_write(script, b'new')
            self.assertEqual(script.stat().st_mode & 0o7777, 0o755)
            with self.assertRaises(FileNotFoundError):
                tool.transactional_write({script: b'newer', removed: None, work / 'absent': None})
            for path in (script, removed):
                self.assertEqual(path.stat().st_mode & 0o7777, 0o755)
            self.assertEqual((script.read_bytes(), removed.read_bytes()), (b'new', b'old'))


class PreserveInputsRepairTests(unittest.TestCase):
    def setUp(self):
        self.fixture = type('Fixture', (Android15Fixture, unittest.TestCase), {})()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        # Preserve-inputs tests own the recorded migration baseline, not a later
        # component refresh temporarily installed by the enclosing host lifecycle.
        record = json.loads(tool.bakasu_contract.RECORD.read_text())
        data = copy.deepcopy(record['retained_nonroot_profile'])
        data.update(tool.bakasu_contract.review_metadata())
        from tools.zyc18_toolchain import EXPECTED
        data['official_toolchain'] = copy.deepcopy(EXPECTED)
        data['dependencies']['bakasu'] = tool.bakasu_source.COMMIT
        data.update(root_implementation='bakasu', kernelsu_identity=record['identity'],
                    candidate_calibration=tool.pending_calibration())
        self.fixture.data = data
        self.fixture.cfg.write_text(json.dumps(data))
        manifest = self.fixture.root / data['resolved_manifest']['path']
        manifest.parent.mkdir(parents=True, exist_ok=True)
        # The migration profile owns this immutable manifest, even when refresh
        # has replaced the same ambient path with a newer source selection.
        raw = (ROOT / 'tests/fixtures/android15-migration-resolved-manifest.xml').read_bytes()
        self.assertEqual(tool.sha256_bytes(raw), data['resolved_manifest']['sha256'])
        manifest.write_bytes(raw)
        self.fixture.new_head = self.fixture.data['selected_head_commit']
        self.fixture.new_component = self.fixture.data['dependencies']['anykernel3']
        self.data = self.fixture.data
        self.plan = self.fixture.discover()
        self.workspace = self.fixture.root
        self.epoch = tool.refresh_source_contract.gki.wild_build_epoch(self.data)


    pass

    def test_fixture_setup_is_independent_of_ambient_review_metadata(self):
        config_path = ROOT / '.github/config/android15-6.6.json'
        ambient = json.loads(config_path.read_text())
        ambient.update(wild_updates_through_commit=H('a'), wild_updates_through_date='2099-01-01')
        ambient['dependencies']['susfs'] = H('b')
        read_text = pathlib.Path.read_text
        nested = PreserveInputsRepairTests('test_profile_inputs_and_epoch_cannot_drift')
        try:
            with mock.patch.object(pathlib.Path, 'read_text',
                    lambda path, *args, **kwargs: json.dumps(ambient) if path == config_path
                    else read_text(path, *args, **kwargs)):
                nested.setUp()
                self.assertEqual(nested.data, self.data)
                tool.bakasu_contract.validate_profile(nested.data)
                tool.require_preserved_inputs(nested.plan, nested.data, nested.workspace)
        finally:
            nested.doCleanups()

    def test_fixture_owns_historical_manifest_after_source_retarget(self):
        # This authentic source transition has the same manifest bytes as the
        # run831 post-apply state. Exercise the real ambient-copy boundary used
        # by Android15Fixture before PreserveInputsRepairTests owns its inputs.
        retained = json.loads(gzip.decompress(
            (ROOT / 'tests/fixtures/android15-run830-source.json.gz').read_bytes()))['plan']
        refreshed = retained['source_transition']['resolved_manifest_xml'].encode()
        self.assertEqual(tool.sha256_bytes(refreshed), retained['resolved_manifest']['sha256'])
        self.assertNotEqual(tool.sha256_bytes(refreshed), self.data['resolved_manifest']['sha256'])
        ambient_manifest = ROOT / self.data['resolved_manifest']['path']
        copyfile = shutil.copyfile
        copied = []
        def post_apply_copy(source, destination, *args, **kwargs):
            if pathlib.Path(source) == ambient_manifest:
                copied.append(source)
                pathlib.Path(destination).write_bytes(refreshed)
                return destination
            return copyfile(source, destination, *args, **kwargs)
        nested = PreserveInputsRepairTests('test_profile_inputs_and_epoch_cannot_drift')
        try:
            with mock.patch.object(shutil, 'copyfile', side_effect=post_apply_copy):
                nested.setUp()
            self.assertTrue(copied)
            owned = nested.workspace / nested.data['resolved_manifest']['path']
            self.assertEqual(tool.sha256_bytes(owned.read_bytes()), nested.data['resolved_manifest']['sha256'])
            tool.require_preserved_inputs(nested.plan, nested.data, nested.workspace)
            owned.write_bytes(refreshed)
            with self.assertRaisesRegex(tool.RefreshError, 'committed resolved manifest hash changed'):
                tool.discover(nested.fixture.cfg, nested.workspace / 'mismatched-manifest-audit',
                              nested.workspace / 'mismatched-manifest-plan.json')
        finally:
            nested.doCleanups()

    def test_unchanged_recalibration_pending_and_frozen_inputs_are_accepted(self):
        tool.require_preserved_inputs(self.plan, self.data, self.workspace)
        self.assertTrue(tool.apply_plan(self.fixture.cfg, self.fixture.plan_path, self.plan, preserve_inputs=True))
        result = self.fixture.calibration(self.data)
        tool.freeze_calibration(self.fixture.cfg, result, self.fixture.plan_path,
            self.workspace/'approval.json', H('a'), '123', '1', 'fixture',
            tool.sha256_bytes(self.fixture.plan_path.read_bytes()))
        frozen = json.loads(self.fixture.cfg.read_text())
        unchanged = copy.deepcopy(self.plan)
        unchanged.pop('recalibration_requested')
        unchanged.update(changes_detected=False, calibration_required=False)
        tool.require_preserved_inputs(unchanged, frozen, self.workspace)
        with mock.patch.object(tool.refresh_source_contract.gki, 'wild_build_epoch', return_value=self.epoch+1):
            tool.require_preserved_inputs(self.plan, frozen, self.workspace)

    def test_each_discovered_input_change_is_rejected(self):
        paths = [
            ("selected_source", key) for key in self.plan["selected_source"]
        ] + [
            ("resolved_manifest", key) for key in self.plan["resolved_manifest"]
        ] + [
            ("official_toolchain", key) for key in self.plan["official_toolchain"]
        ] + [
            ("components", name, side) for name in tool.COMPONENTS for side in ("old", "new")
        ] + [
            ("kernelsu", key) for key in
            self.plan["kernelsu"]
        ] + [
            ("nomount", side, key) for side in ("old", "new")
            for key in self.plan["nomount"]["new"]
        ] + [
            (tool.refresh_source_contract.DROIDSPACES_FIELD, side, key)
            for side in ("old", "new")
            for key in self.plan[tool.refresh_source_contract.DROIDSPACES_FIELD]["new"]
        ] + [("susfs_patches", key) for key in self.plan["susfs_patches"]] + [
            ("source_transition",),
        ]
        for path in paths:
            with self.subTest(path=path):
                changed = copy.deepcopy(self.plan)
                parent = changed
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = "changed"
                with self.assertRaisesRegex(tool.RefreshError, "preserve-inputs"):
                    tool.require_preserved_inputs(changed, self.data, self.workspace)

    def test_profile_inputs_and_epoch_cannot_drift(self):
        for key in self.data.keys() - {"candidate_calibration"}:
            with self.subTest(key=key):
                changed = copy.deepcopy(self.data)
                changed[key] = "changed"
                with self.assertRaisesRegex(tool.RefreshError, "profile inputs"):
                    tool.require_preserved_inputs(self.plan, changed, self.workspace)
    def test_local_manifest_module_and_patch_bytes_cannot_drift(self):
        paths = [self.data["resolved_manifest"]["path"], ".github/config/susfs-patches.json",
                 self.plan["nomount"]["new"]["module_asset_path"],
                 *(patch["path"] for patch in self.plan["susfs_patches"]["patches"])]
        read_bytes = pathlib.Path.read_bytes
        for path in paths:
            with self.subTest(path=path):
                with mock.patch.object(pathlib.Path, "read_bytes",
                        lambda p: b"changed" if p == self.workspace / path else read_bytes(p)):
                    with self.assertRaisesRegex(tool.RefreshError, "preserve-inputs"):
                        tool.require_preserved_inputs(self.plan, self.data, self.workspace)

    def test_apply_rejects_drift_before_freshness_or_writes(self):
        changed = copy.deepcopy(self.plan)
        changed["components"]["anykernel3"]["new"] = H("0")
        config_path = self.fixture.cfg
        before = config_path.read_bytes()
        read_text = pathlib.Path.read_text
        with mock.patch.object(pathlib.Path, "read_text",
                lambda path, *args, **kwargs: json.dumps(self.data) if path == config_path
                else read_text(path, *args, **kwargs)), \
                mock.patch.object(tool, "validate_plan") as validate, \
                mock.patch.object(tool, "transactional_write") as write:
            with self.assertRaisesRegex(tool.RefreshError, "anykernel3"):
                tool.apply_plan(config_path, self.fixture.plan_path,
                                changed, preserve_inputs=True)
            validate.assert_not_called()
            write.assert_not_called()
        self.assertEqual(config_path.read_bytes(), before)

    def test_apply_drift_fixture_is_independent_of_refreshed_current_profile(self):
        config_path = ROOT / ".github/config/android15-6.6.json"
        refreshed = copy.deepcopy(self.data)
        refreshed["dependencies"] = {
            name: H("0") if pin != H("0") else H("1")
            for name, pin in refreshed["dependencies"].items()
        }
        read_text = pathlib.Path.read_text
        with mock.patch.object(pathlib.Path, "read_text",
                lambda path, *args, **kwargs: json.dumps(refreshed) if path == config_path
                else read_text(path, *args, **kwargs)):
            self.assertEqual(json.loads(config_path.read_text()), refreshed)
            self.test_apply_rejects_drift_before_freshness_or_writes()
            self.assertEqual(json.loads(config_path.read_text()), refreshed)


class RefreshAndroid1566Test(unittest.TestCase):
    def test_wild_identity_matches_applied_and_unapplied_transition(self):
        # Discovery can replace the active plan with a NoMount-only refresh.
        # Its Wild identity must remain valid without changing the fixture.
        fixture = json.loads((ROOT / 'tests/fixtures/android15-historical-source-transition.json').read_text())
        data = fixture['profile']
        transition = fixture['source_transition']
        self.assertEqual(hashlib.sha256(json.dumps(
            transition, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
            'f46493a996f967dd0f67a67e7866045348c3f78aa05efc6baf390126903765c7')
        # Reuse immutable source evidence with this test's selected compiler.
        from tools.zyc18_toolchain import EXPECTED
        data['official_toolchain'] = copy.deepcopy(EXPECTED)
        transition['target_boundary']['toolchain'] = EXPECTED['name']
        self.assertEqual(transition['build_identity'], tool.derived_build_identity(data))
        result = tool.validate_source_transition(transition, data, applied=True)
        self.assertEqual(result['build_identity'], tool.derived_build_identity(data))
        altered = copy.deepcopy(transition)
        altered['build_identity']['kernel_release'] += '-other'
        with self.assertRaisesRegex(tool.RefreshError, 'build identity'):
            tool.validate_source_transition(altered, data, applied=True)
        old = copy.deepcopy(data)
        old.update(selected_head_commit=transition['old_head'], kernel_version=transition['old_kernel_version'],
                   sublevel=transition['old_sublevel'], source_date_epoch=transition['old_source_date_epoch'],
                   source_date_iso8601=transition['old_source_date_iso8601'],
                   resolved_manifest={**data['resolved_manifest'],
                       'path': transition['manifest_transition']['old_path'],
                       'sha256': transition['manifest_transition']['old_sha256']})
        tool.validate_source_transition(transition, old, applied=False)

    def test_wild_calibration_epoch_rollover_and_malformed_epoch(self):
        candidate = self.fixture.discover()
        tool.apply_plan(self.cfg, self.report, candidate)
        self.assertEqual(tool.calibration_state(self.fixture.data), 'pending')
        result = self.fixture.calibration(self.fixture.data)
        tool.freeze_calibration(self.cfg, result, self.report, self.approval, H('a'), '123', '1',
                                'fixture', tool.sha256_bytes(self.report.read_bytes()))
        data = json.loads(self.cfg.read_text())
        self.assertEqual(tool.calibration_state(data), 'frozen')
        epoch = data['candidate_calibration']['build_epoch']
        self.assertEqual(tool.calibration_state(data, current_epoch=epoch+1), 'stale')
        for value in ('', 0, True, None):
            bad = copy.deepcopy(data); bad['candidate_calibration']['build_epoch'] = value
            with self.assertRaises(tool.RefreshError): tool.calibration_state(bad)

    pass

    def setUp(self):
        from tests.bakasu_producer_fixture import producer
        self.fixture = producer(self, 'a15', unchanged=True)
        self.root, self.cfg = self.fixture.root, self.fixture.cfg
        self.report = self.fixture.plan_path
        self.approval = self.root/'approval.json'
        owned_config = mock.patch(__name__ + '.config',
            side_effect=lambda: json.loads(self.cfg.read_text()))
        owned_config.start()
        self.addCleanup(owned_config.stop)


    def tearDown(self):
        pass

    def test_document_fixture_advances_bytes_preserves_projection_and_reconstructs(self):
        from tests import refresh_lifecycle_fixture as lifecycle
        fixture = json.loads((ROOT / 'tests/fixtures/droidspaces-kernel-configuration.json').read_text())
        for document in [*fixture['documents'], fixture['current_document_ff39a376'],
                         fixture['current_document_746a9e1e']]:
            with self.subTest(document=document['sha256']):
                contract = copy.deepcopy(config()['droidspaces_contract'])
                contract['document']['sha256'] = document['sha256']
                contract['config_groups'] = tool.refresh_source_contract.gki.document_projection(document['text'].encode())['config_groups']
                raw = document['text'].encode()
                for commit in (H('8'), H('9')):
                    component = dict(old=contract['source_commit'], new=commit,
                                     old_tree=H('1'), new_tree=H('2'))
                    projection = lifecycle.a15.refresh_source_contract.gki.document_projection
                    with mock.patch.object(lifecycle.a15.refresh_source_contract.gki,
                                           'document_projection', wraps=projection) as observed:
                        evidence = lifecycle.droidspaces_evidence(component, contract, advance_document=True)
                    advanced = observed.call_args.args[0]
                    self.assertNotEqual(raw, advanced)
                    self.assertNotEqual(lifecycle.digest(raw), lifecycle.digest(advanced))
                    self.assertEqual(projection(raw), projection(advanced))
                    self.assertEqual(evidence['new']['document']['sha256'], lifecycle.digest(advanced))
                    contract.update(source_commit=commit, document=evidence['new']['document'])
                    component.update(old=commit, old_tree=component['new_tree'])
                    unchanged = lifecycle.droidspaces_evidence(component, contract)
                    self.assertEqual(unchanged['old'], evidence['new'])
                    self.assertEqual(unchanged['new'], evidence['new'])
                    raw = advanced

    def test_unknown_document_digest_is_rejected(self):
        from tests import refresh_lifecycle_fixture as lifecycle
        contract = copy.deepcopy(config()['droidspaces_contract'])
        contract['document']['sha256'] = 'f' * 64
        with self.assertRaisesRegex(AssertionError, 'unknown DroidSpaces fixture document digest'):
            lifecycle.droidspaces_evidence({}, contract)

    def test_config_fixtures_after_current_document_apply_and_later_advances(self):
        from tests import refresh_lifecycle_fixture as lifecycle
        document = json.loads((ROOT / 'tests/fixtures/droidspaces-kernel-configuration.json').read_text())['current_document_ff39a376']
        raw = document['text'].encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), document['sha256'])
        candidate = plan()
        field = tool.refresh_source_contract.DROIDSPACES_FIELD
        canonical = self.root / '.github/config/android15-6.6.json'
        canonical.parent.mkdir(parents=True, exist_ok=True)
        for commit in (document['commit'], H('8'), H('9')):
            component = candidate['components']['droidspaces']
            moving = component['old'] != commit
            component.update(new=commit, new_tree=commit, relation='forward' if moving else 'unchanged',
                             changed_paths=['M\tDocumentation/Kernel-Configuration.md'] if moving else [],
                             forward_commit_count=int(moving))
            if commit == document['commit']:
                snapshot = copy.deepcopy(candidate[field]['old'])
                snapshot.update(commit=commit, tree=commit,
                                projection=tool.refresh_source_contract.gki.document_projection(raw))
                snapshot['document'].update(commit=commit, sha256=document['sha256'],
                    blob=hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest())
                snapshot['kmi_patch']['commit'] = commit
                candidate[field]['new'] = snapshot
            else:
                candidate[field] = lifecycle.droidspaces_evidence(component,
                    json.loads(self.cfg.read_text())['droidspaces_contract'], advance_document=True)
            self.assertTrue(tool.apply_plan(self.cfg, self.report, candidate))
            applied = json.loads(self.cfg.read_text())
            tool.committed_component_contract(candidate, applied)
            canonical.write_bytes(self.cfg.read_bytes())
            with mock.patch(__name__ + '.ROOT', self.root):
                # This is the config()-derived path that failed after run707 apply.
                values, candidate = config(), plan()
                tool.validate_plan(candidate, values)
                self.assertEqual(candidate[field]['old']['document']['sha256'],
                                 applied['droidspaces_contract']['document']['sha256'])
            self.cfg.write_text(json.dumps(values))

    def test_document_advance_binding_stripped_proof_and_transaction_rollback(self):
        from tests.refresh_lifecycle_fixture import droidspaces_evidence
        candidate = plan()
        component = candidate['components']['droidspaces']
        component.update(new=H('9'), new_tree=H('8'), relation='forward',
                         changed_paths=['M\tDocumentation/Kernel-Configuration.md'], forward_commit_count=1)
        field = tool.refresh_source_contract.DROIDSPACES_FIELD
        candidate[field] = droidspaces_evidence(component, config()['droidspaces_contract'], advance_document=True)
        original = self.cfg.read_bytes()
        for mutate in (
                lambda p: p.pop(field),
                lambda p: p[field]['old']['document'].update(sha256='f'*64),
                lambda p: p[field]['new'].update(commit='f'*40),
                lambda p: p[field]['new'].update(tree='f'*40),
                lambda p: p[field]['new']['projection']['config_groups']['gki_required'].pop()):
            bad = copy.deepcopy(candidate)
            mutate(bad)
            with self.assertRaises((tool.RefreshError, tool.refresh_source_contract.ContractError)):
                tool.apply_plan(self.cfg, self.report, bad)
            self.assertEqual(self.cfg.read_bytes(), original)
        with mock.patch.object(tool.refresh_source_contract, 'reprove_droidspaces',
                side_effect=tool.refresh_source_contract.ContractError('forged source')):
            with self.assertRaises(tool.refresh_source_contract.ContractError):
                tool.apply_plan(self.cfg, self.report, candidate)
        self.assertEqual(self.cfg.read_bytes(), original)
        real_write = tool.atomic_write
        def fail_report(path, data):
            if path == self.report: raise OSError('injected report failure')
            return real_write(path, data)
        with mock.patch.object(tool, 'atomic_write', side_effect=fail_report), self.assertRaises(OSError):
            tool.apply_plan(self.cfg, self.report, candidate)
        self.assertEqual(self.cfg.read_bytes(), original)
        self.assertFalse(self.report.exists())
        self.assertFalse(self.report.with_name('android15-6.6-component-refresh-approval.json').exists())
        self.assertTrue(tool.apply_plan(self.cfg, self.report, candidate))
        applied = json.loads(self.cfg.read_text())
        self.assertEqual(applied['droidspaces_contract']['document']['sha256'], candidate[field]['new']['document']['sha256'])
        tool.committed_component_contract(candidate, applied)

    def test_remote_git_probes_retry_bounded_and_fail_closed(self):
        command = [
            "git", "ls-remote", "--refs",
            "https://github.com/pershoot/KernelSU-Next.git",
            "refs/heads/dev-susfs",
        ]
        failure = subprocess.CalledProcessError(
            128, command, stderr=b"transient smart-http failure"
        )
        expected = b"a" * 40 + b"\trefs/heads/dev-susfs\n"
        success = subprocess.CompletedProcess(
            command, 0, stdout=expected, stderr=b""
        )
        with mock.patch.object(
            tool.subprocess, "run", side_effect=[failure, failure, success]
        ) as runner, mock.patch("time.sleep") as sleep:
            result = tool.run(command)
        self.assertEqual(result.stdout, expected)
        self.assertEqual(runner.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [30, 30])

        with mock.patch.object(
            tool.subprocess, "run", side_effect=failure
        ) as runner, mock.patch("time.sleep") as sleep:
            with self.assertRaises(tool.RefreshError):
                tool.run(command)
        self.assertEqual(runner.call_count, 5)
        self.assertEqual(
            [call.args[0] for call in sleep.call_args_list], [30, 30, 30, 30]
        )

    def test_reviews_bounded_forward_source_head_and_retargets_only_kernel_common(self):
        from tests.bakasu_producer_fixture import producer
        f = producer(self, 'a15')
        candidate = f.discover()
        transition = candidate['source_transition']
        self.assertEqual(transition['old_head'], f.data['selected_head_commit'])
        self.assertEqual(transition['new_head'], f.new_head)
        old = (f.root/f.data['resolved_manifest']['path']).read_bytes()
        new = transition['resolved_manifest_xml'].encode()
        tool.prove_source_manifest_project_scope(old, new, transition['old_head'], transition['new_head'], f.data['source_branch_ref'])
        for key in ('kernel_version', 'new_head', 'new_source_date_epoch'):
            bad = copy.deepcopy(candidate)
            bad['source_transition'][key] = 'changed'
            with self.subTest(key=key), self.assertRaises((ValueError, RuntimeError)):
                tool.validate_plan(bad, f.data)

    def test_source_head_retarget_rejects_branch_movement_during_audit(self):
        values = config()
        first_head = "d8db4cf8c94dfd1f15b856d1ed22e355fddf1ce6"
        moved_head = H("9")
        manifest = legacy_resolved_manifest()
        reviewed = {
            "relation": "forward",
            "old_head": values["selected_head_commit"],
            "new_head": first_head,
        }
        with mock.patch.object(tool, "ls_remote", side_effect=[first_head, moved_head]), \
                mock.patch.object(tool, "fetch_source_audit_repository"), \
                mock.patch.object(tool, "review_source_head_advance", return_value=reviewed), \
                self.assertRaisesRegex(tool.RefreshError, "moved during source retarget review"):
            tool.discover_source_head_transition(
                values, manifest, self.root / "source-audit.git"
            )

    def test_future_sublevel_apply_atomically_renames_manifest_and_rebinds_config(self):
        from tests.bakasu_producer_fixture import producer
        f = producer(self, 'a15')
        candidate = f.discover()
        old_path = f.root/f.data['resolved_manifest']['path']
        self.assertTrue(tool.apply_plan(f.cfg, f.plan_path, candidate))
        data = json.loads(f.cfg.read_text())
        self.assertEqual(data['sublevel'], f.data['sublevel']+1)
        self.assertEqual(data['selected_head_commit'], f.new_head)
        new_path = f.root/data['resolved_manifest']['path']
        self.assertNotEqual(old_path, new_path)
        self.assertFalse(old_path.exists())
        self.assertEqual(tool.sha256_bytes(new_path.read_bytes()), data['resolved_manifest']['sha256'])
        tool.validate_plan(candidate, data, applied=True)
        self.assertEqual(data['kernelsu_identity'], f.data['kernelsu_identity'])

    def test_source_retarget_rejects_unrelated_manifest_project_drift(self):
        values = config()
        old_head = values["selected_head_commit"]
        new_head = "d8db4cf8c94dfd1f15b856d1ed22e355fddf1ce6"
        original = (ROOT / values["resolved_manifest"]["path"]).read_bytes()
        candidate = original.replace(old_head.encode(), new_head.encode(), 1)
        unrelated_old = b"f71dbd37ecb1a45fadbcce80d1beeb5fb1833166"
        candidate = candidate.replace(unrelated_old, H("9").encode(), 1)
        with self.assertRaisesRegex(tool.RefreshError, "unexpected manifest projects"):
            tool.prove_source_manifest_project_scope(
                original, candidate, old_head, new_head,
                "refs/heads/android15-6.6-lts",
            )

    def test_source_retarget_rejects_version_family_or_kmi_drift(self):
        reviewed = {"kernel_version": "6.6.142"}
        mutations = (
            ("family", lambda value: value.update(version="android16-6.6")),
            ("version", lambda value: value.update(kernel_version="6.6.143", sublevel=143)),
            ("kmi", lambda value: value.update(kmi_generation=9)),
        )
        for label, mutate in mutations:
            values = config()
            mutate(values)
            with self.subTest(label=label), self.assertRaisesRegex(
                    tool.RefreshError, "version/family/KMI/page/toolchain boundary drifted"):
                tool.validated_source_target_boundary(values, reviewed)

    def test_post_apply_host_validation_accepts_only_exact_generated_future_kernelsu_pair(self):
        from tools import bakasu_workflow as workflow
        candidate = self.fixture.discover()
        tool.apply_plan(self.cfg, self.report, candidate)
        result = self.fixture.calibration(self.fixture.data)
        digest = tool.sha256_bytes(self.report.read_bytes())
        with self.assertRaises(ValueError):
            workflow.bound_plan(self.root, self.fixture.data, H('a'), digest, True)
        tool.freeze_calibration(self.cfg, result, self.report, self.approval, H('a'), '123', '1', 'fixture', digest)
        data = json.loads(self.cfg.read_text())
        workflow.bound_plan(self.root, data, H('a'), digest, True)
        for base, plan_hash, performed in ((H('b'), digest, True), (H('a'), S('0'), True), (H('a'), digest, False)):
            with self.assertRaises((ValueError, tool.RefreshError)): workflow.bound_plan(self.root, data, base, plan_hash, performed)

    def test_reviewed_kernelsu_blobs_derive_from_exact_audited_tree_records(self):
        self.assertEqual(tool.reprove_root_source(self.root), tool.source_proof())

    def test_reviewed_kernelsu_blob_gate_rejects_fixture_tampering(self):
        original = self.fixture.blob
        for target in ('kernel/Kbuild', 'kernel/tools/susfs_compat.mk', 'kernel/runtime/ksud_integration.c'):
            def corrupt(repo, commit, path):
                raw, proof = original(repo, commit, path)
                if path == target: raw += b'changed'
                return raw, {'sha256': tool.sha256_bytes(raw)}
            with self.subTest(path=target), mock.patch.object(tool.refresh_source_contract, 'blob', side_effect=corrupt):
                with self.assertRaises((ValueError, RuntimeError)): tool.reprove_root_source(self.root)

    def test_exact_component_set_and_json_preservation(self):
        candidate = self.fixture.discover()
        before = copy.deepcopy(self.fixture.data)
        self.assertEqual(set(candidate['components']), set(tool.COMPONENTS) | {'bakasu'})
        self.assertTrue(tool.apply_plan(self.cfg, self.report, candidate))
        after = json.loads(self.cfg.read_text())
        self.assertEqual(after, before)
        self.assertEqual(candidate['kernelsu'], tool.bakasu_contract.identity())

    def test_droidspaces_refresh_authority_is_live_main_with_exact_final_pin(self):
        canonical = json.loads((ROOT / ".github/config/android15-6.6.json").read_text())
        expected = canonical["dependencies"]["droidspaces"]
        self.assertFalse(hasattr(tool, "DROIDSPACES_COMMIT"))
        self.assertEqual(tool.COMPONENTS["droidspaces"]["ref"], "refs/heads/main")
        self.assertEqual(config()["dependencies"]["droidspaces"], expected)
        source = (ROOT / "tools/refresh_android15_6_6_components.py").read_text()
        self.assertNotIn('if name == "droidspaces"', source)
        self.assertIn('"droidspaces", {"name": "DroidSpaces", "url": "https://github.com/ravindu644/Droidspaces-OSS.git", "ref": "refs/heads/main"}', source)

    def test_no_change_does_not_mutate(self):
        candidate = self.fixture.discover()
        tool.apply_plan(self.cfg, self.report, candidate)
        self.assertEqual(tool.calibration_state(self.fixture.data), 'pending')
        result = self.fixture.calibration(self.fixture.data)
        tool.freeze_calibration(self.cfg, result, self.report, self.approval, H('a'), '123', '1',
                                'fixture', tool.sha256_bytes(self.report.read_bytes()))
        data = json.loads(self.cfg.read_text())
        self.assertEqual(tool.calibration_state(data), 'frozen')
        epoch = data['candidate_calibration']['build_epoch']
        self.assertEqual(tool.calibration_state(data, current_epoch=epoch+1), 'stale')

        candidate.pop('recalibration_requested')
        candidate.update(changes_detected=False, calibration_required=False)
        before = self.cfg.read_bytes()
        self.assertFalse(tool.apply_plan(self.cfg, self.report, candidate))
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_no_change_refresh_rebinds_coherent_pending_plan_and_approval(self):
        candidate = self.fixture.discover()
        self.assertTrue(tool.apply_plan(self.cfg, self.report, candidate))
        prior = self.report.read_bytes()
        candidate['base_repository_commit'] = H('9')
        self.assertTrue(tool.apply_plan(self.cfg, self.report, candidate))
        self.assertNotEqual(self.report.read_bytes(), prior)
        approval = json.loads(self.report.with_name('android15-6.6-component-refresh-approval.json').read_text())
        self.assertEqual(approval['base_repository_commit'], H('9'))
        self.assertEqual(approval['refresh_plan_sha256'], tool.sha256_bytes(self.report.read_bytes()))

    def test_explicit_build_contract_recalibration_request_is_stale(self):
        candidate = self.fixture.discover()
        tool.apply_plan(self.cfg, self.report, candidate)
        self.assertEqual(tool.calibration_state(self.fixture.data), 'pending')
        result = self.fixture.calibration(self.fixture.data)
        tool.freeze_calibration(self.cfg, result, self.report, self.approval, H('a'), '123', '1',
                                'fixture', tool.sha256_bytes(self.report.read_bytes()))
        data = json.loads(self.cfg.read_text())
        self.assertEqual(tool.calibration_state(data), 'frozen')
        epoch = data['candidate_calibration']['build_epoch']
        self.assertEqual(tool.calibration_state(data, current_epoch=epoch+1), 'stale')
        for value in ('', 0, True, None):
            bad = copy.deepcopy(data); bad['candidate_calibration']['build_epoch'] = value
            with self.assertRaises(tool.RefreshError): tool.calibration_state(bad)



    def test_no_component_change_consumes_recalibration_request_atomically(self):
        candidate = self.fixture.discover()
        self.assertTrue(candidate['recalibration_requested'])
        self.assertTrue(tool.apply_plan(self.cfg, self.report, candidate))
        self.assertEqual(tool.calibration_state(json.loads(self.cfg.read_text())), 'pending')

    def test_calibration_state_models_pending_frozen_and_canonical_contracts(self):
        candidate = self.fixture.discover()
        tool.apply_plan(self.cfg, self.report, candidate)
        self.assertEqual(tool.calibration_state(self.fixture.data), 'pending')
        result = self.fixture.calibration(self.fixture.data)
        tool.freeze_calibration(self.cfg, result, self.report, self.approval, H('a'), '123', '1',
                                'fixture', tool.sha256_bytes(self.report.read_bytes()))
        data = json.loads(self.cfg.read_text())
        self.assertEqual(tool.calibration_state(data), 'frozen')
        epoch = data['candidate_calibration']['build_epoch']
        self.assertEqual(tool.calibration_state(data, current_epoch=epoch+1), 'stale')
        for value in ('', 0, True, None):
            bad = copy.deepcopy(data); bad['candidate_calibration']['build_epoch'] = value
            with self.assertRaises(tool.RefreshError): tool.calibration_state(bad)

    def test_rejects_incoherent_nonforward_and_bad_set(self):
        for mutate in (
            lambda p: p["components"]["susfs"].update(relation="rewrite"),
            lambda p: p["components"].pop("susfs"),
            lambda p: p["kernelsu"].update(merge_base=H("0")),
        ):
            candidate = plan(); mutate(candidate)
            with self.subTest(candidate=candidate), self.assertRaises(tool.RefreshError):
                tool.apply_plan(self.cfg, self.report, candidate)

    def test_rejects_fixed_boundary_or_component_metadata_drift(self):
        mutations = (
            lambda p: p["selected_source"].update(selected_head_commit=H("0")),
            lambda p: p["resolved_manifest"].update(sha256=S("0")),
            lambda p: p["official_toolchain"].update(name="clang-moving"),
            lambda p: p["components"]["susfs"].update(ref="refs/heads/main"),
            lambda p: p["components"]["susfs"].pop("changed_paths"),
            lambda p: p["components"]["susfs"].update(reverse_commit_count=1),
            lambda p: p["kernelsu"].update(new_integration_tree="bad"),
        )
        for mutate in mutations:
            candidate = plan(); mutate(candidate)
            with self.subTest(candidate=candidate), self.assertRaises(tool.RefreshError):
                tool.apply_plan(self.cfg, self.report, candidate)

    def test_grouped_write_rolls_back(self):
        one, two = self.root / "one", self.root / "two"
        one.write_bytes(b"old1"); two.write_bytes(b"old2")
        original = tool.atomic_write
        calls = 0
        def fail_second(path, data):
            nonlocal calls
            calls += 1
            if calls == 2: raise OSError("injected")
            return original(path, data)
        with mock.patch.object(tool, "atomic_write", side_effect=fail_second), self.assertRaises(OSError):
            tool.transactional_write({one: b"new1", two: b"new2"})
        self.assertEqual((one.read_bytes(), two.read_bytes()), (b"old1", b"old2"))

    def test_freeze_binds_candidate_plan_config_gate_and_image_evidence(self):
        self.assert_freeze_binds_candidate(plan())

    def test_current_document_discovery_apply_and_freeze(self):
        source = tool.refresh_source_contract
        historical = json.loads((ROOT / 'tests/fixtures/droidspaces-kernel-configuration.json').read_text())
        fixture = historical['current_document_ff39a376']
        for document in (historical['documents'][0], fixture):
            with self.subTest(source_commit=document['commit']):
                values = config()
                values['dependencies']['droidspaces'] = document['commit']
                values['droidspaces_contract']['source_commit'] = document['commit']
                values['droidspaces_contract']['document']['sha256'] = document['sha256']
                values['droidspaces_contract']['config_groups'] = source.gki.EXPECTED_GROUPS
                self.cfg.write_text(json.dumps(values))
                self.assert_current_document_discovery_apply_and_freeze(source, historical, fixture, values)

    def test_nat6_document_discovery_apply_and_freeze(self):
        source = tool.refresh_source_contract
        historical = json.loads((ROOT / "tests/fixtures/droidspaces-kernel-configuration.json").read_text())
        values = config()
        self.cfg.write_text(json.dumps(values))
        self.assert_current_document_discovery_apply_and_freeze(
            source, historical, historical["nat6_document_92cee270"], values)
        applied = json.loads(self.cfg.read_text())
        self.assertEqual(applied["droidspaces_contract"]["config_groups"], source.gki.NAT6_GROUPS)

    def test_macvlan_document_discovery_apply_and_freeze(self):
        source = tool.refresh_source_contract
        historical = json.loads((ROOT / "tests/fixtures/droidspaces-kernel-configuration.json").read_text())
        values = config()
        self.cfg.write_text(json.dumps(values))
        self.assert_current_document_discovery_apply_and_freeze(
            source, historical, historical["documents"][2], values)
        applied = json.loads(self.cfg.read_text())
        self.assertEqual(applied["dependencies"]["droidspaces"], historical["documents"][2]["commit"])
        self.assertEqual(applied["droidspaces_contract"]["config_groups"], source.gki.MACVLAN_GROUPS)

    def test_746a9e1e_document_old_new_and_unchanged_discovery_apply_freeze(self):
        source = tool.refresh_source_contract
        historical = json.loads((ROOT / 'tests/fixtures/droidspaces-kernel-configuration.json').read_text())
        current = historical['current_document_746a9e1e']
        for document in (historical['documents'][2], current):
            with self.subTest(source_commit=document['commit']):
                values = config()
                values['dependencies']['droidspaces'] = document['commit']
                values['droidspaces_contract'].update(source_commit=document['commit'],
                    config_groups=source.gki.MACVLAN_GROUPS)
                values['droidspaces_contract']['document']['sha256'] = document['sha256']
                self.cfg.write_text(json.dumps(values))
                self.assert_current_document_discovery_apply_and_freeze(
                    source, historical, current, values, rebind_pending=True)
                frozen = json.loads(self.cfg.read_text())
                self.assertEqual(tool.calibration_state(frozen), 'frozen')
                with mock.patch(__name__ + '.config', return_value=frozen):
                    noop = plan(False)
                paths = (self.cfg, self.report, self.approval)
                before = [path.read_bytes() for path in paths]
                # The shared synthetic freeze is September 2026. Rehearse its
                # same-month no-op, independently of the worker's wall clock.
                with mock.patch.object(source.gki, 'wild_build_epoch',
                                       return_value=frozen['candidate_calibration']['build_epoch']):
                    tool.validate_plan(noop, frozen)
                    self.assertFalse(tool.apply_plan(self.cfg, self.report, noop))
                self.assertEqual([path.read_bytes() for path in paths], before)

    def test_8b625e11_document_old_new_and_unchanged_discovery_apply_freeze(self):
        source = tool.refresh_source_contract
        historical = json.loads((ROOT / 'tests/fixtures/droidspaces-kernel-configuration.json').read_text())
        current = historical['current_document_8b625e11']
        for document in (historical['current_document_0aa20da5'], current):
            with self.subTest(source_commit=document['commit']):
                values = config()
                values['dependencies']['droidspaces'] = document['commit']
                values['droidspaces_contract'].update(source_commit=document['commit'],
                    config_groups=source.gki.MACVLAN_GROUPS)
                values['droidspaces_contract']['document']['sha256'] = document['sha256']
                self.cfg.write_text(json.dumps(values))
                self.assert_current_document_discovery_apply_and_freeze(
                    source, historical, current, values, rebind_pending=True)
                frozen = json.loads(self.cfg.read_text())
                self.assertEqual(tool.calibration_state(frozen), 'frozen')
                with mock.patch(__name__ + '.config', return_value=frozen):
                    noop = plan(False)
                paths = (self.cfg, self.report, self.approval)
                before = [path.read_bytes() for path in paths]
                # The shared synthetic freeze is September 2026. Rehearse its
                # same-month no-op, independently of the worker's wall clock.
                with mock.patch.object(source.gki, 'wild_build_epoch',
                                       return_value=frozen['candidate_calibration']['build_epoch']):
                    tool.validate_plan(noop, frozen)
                    self.assertFalse(tool.apply_plan(self.cfg, self.report, noop))
                self.assertEqual([path.read_bytes() for path in paths], before)

    def assert_current_document_discovery_apply_and_freeze(self, source, historical, fixture, values,
                                                         rebind_pending=False):
        with mock.patch(__name__ + ".config", return_value=values):
            candidate = plan()
        component = candidate['components']['droidspaces']
        moving = component['old'] != fixture['commit']
        tree = H('8') if moving else component['old_tree']
        component.update(new=fixture['commit'], new_tree=tree,
                         relation='forward' if moving else 'unchanged',
                         changed_paths=['M\tDocumentation/Kernel-Configuration.md'] if moving else [],
                         forward_commit_count=int(moving))
        def blob(repository, commit, path):
            raw = (fixture['text'] if path == source.gki.EXPECTED_DOCUMENT['path']
                   else historical['patch']['text']).encode()
            return raw, dict(commit=commit, path=path, mode='100644',
                             blob=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest(),
                             sha256=hashlib.sha256(raw).hexdigest())
        with mock.patch.object(source, 'blob', side_effect=blob), \
                mock.patch.object(source.git, '_run', return_value=mock.Mock(stdout=(tree+'\n').encode())):
            snapshot = source.droidspaces_snapshot(self.root, component['new'])
        self.assertEqual(snapshot['document']['sha256'], fixture['sha256'])
        candidate[source.DROIDSPACES_FIELD]['new'] = snapshot
        if snapshot["projection"]["config_groups"] == source.gki.NAT6_GROUPS:
            for side in ("old", "new"):
                bad = copy.deepcopy(candidate)
                selected = bad[source.DROIDSPACES_FIELD][side]["projection"]["config_groups"]
                other = (source.gki.EXPECTED_GROUPS if selected == source.gki.NAT6_GROUPS
                         else source.gki.NAT6_GROUPS)
                self.assertNotEqual(selected, other)
                bad[source.DROIDSPACES_FIELD][side]["projection"]["config_groups"] = other
                with self.assertRaises(source.ContractError):
                    source.validate_droidspaces_evidence(bad, values["droidspaces_contract"], require=True)
        self.assert_freeze_binds_candidate(candidate, rebind_pending=rebind_pending)
        frozen = json.loads(self.cfg.read_text())
        self.assertEqual(frozen['droidspaces_contract']['document']['sha256'], fixture['sha256'])
        tool.committed_component_contract(candidate, frozen)

    def assert_freeze_binds_candidate(self, candidate, rebind_pending=False):
        tool.apply_plan(self.cfg, self.report, candidate)
        if rebind_pending:
            pending = json.loads(self.cfg.read_text())
            self.assertEqual(tool.calibration_state(pending), 'pending')
            with mock.patch(__name__ + '.config', return_value=pending):
                candidate = plan(False)
            candidate.update(recalibration_requested=True, calibration_required=True, changes_detected=True)
            candidate['base_repository_commit'] = H('9')
            self.assertTrue(tool.apply_plan(self.cfg, self.report, candidate))
            self.assertEqual(json.loads(self.cfg.read_text())['droidspaces_contract'],
                             pending['droidspaces_contract'])
            tool.validate_plan(candidate, json.loads(self.cfg.read_text()), applied=True)
        plan_hash = hashlib.sha256(self.report.read_bytes()).hexdigest()
        result = self.fixture.calibration(json.loads(self.cfg.read_text()))
        base_result = json.loads(result.read_text())
        mutations = (
            lambda value: value.update(nomount_requested_value="n"),
            lambda value: value.pop("nomount_requested_value"),
            lambda value: value.update(candidate_config_sha256=S("0")),
            lambda value: value["components"].update(susfs=H("0")),
            lambda value: value["selected_source"].update(selected_head_commit=H("0")),
            lambda value: value["resolved_manifest"].update(project_count=34),
            lambda value: value["toolchain"].update(name="clang-moving"),
            lambda value: value["droidspaces_contract"]["document"].update(sha256=S("0")),
            lambda value: value["build_identity"].update(label="moving"),
            lambda value: value["nomount"].update(commit=H("0")),
        )
        for index, mutate in enumerate(mutations):
            bad = copy.deepcopy(base_result); mutate(bad)
            bad_path = self.root / f"bad-{index}.json"
            bad_path.write_text(json.dumps(bad) + "\n")
            with self.subTest(index=index), self.assertRaises(tool.RefreshError):
                tool.freeze_calibration(self.cfg, bad_path, self.report, self.approval,
                                        H("a"), "123", "1", "alice", plan_hash)
        tool.freeze_calibration(self.cfg, result, self.report, self.approval, H("a"), "123", "1", "alice", plan_hash)
        frozen = json.loads(self.cfg.read_text())
        self.assertEqual(frozen["candidate_calibration"]["expected_compiled_config_sha256"], base_result["hashes"]["normalized_config_sha256"])
        self.assertEqual(frozen["candidate_calibration"]["observed_normal_image_sha256"], base_result["hashes"]["normal_image_sha256"])
        self.assertEqual(frozen["candidate_calibration"]["build_epoch"], base_result["observed_build_identity"]["build_epoch"])
        self.assertNotIn("expected_normal_image_sha256", frozen["candidate_calibration"])
        approval = json.loads(self.approval.read_text())
        self.assertEqual(approval["approving_actor"], "alice")
        self.assertEqual(approval["selected_source"], candidate["selected_source"])

    def test_constant_time_approval_hash_and_calibration_negatives(self):
        candidate = plan(); tool.apply_plan(self.cfg, self.report, candidate)
        with mock.patch.object(tool.hmac, "compare_digest", wraps=tool.hmac.compare_digest) as compare:
            with self.assertRaises(tool.RefreshError):
                tool.freeze_calibration(self.cfg, self.root / "absent", self.report, self.approval,
                                        H("e"), "42", "1", "alice", S("0"))
            compare.assert_called_once()

    def test_child_correlation_is_exact(self):
        kwargs = dict(before_run_id=4, final_sha=H("a"), ready_branch="automation/android15-6.6-ready-42-1",
                      parent_run_id="42", plan_sha256=S("b"), refresh_changed="true",
                      calibration_performed="true")
        inputs = {"expected_commit": H("a"), "parent_run_id": "42",
                  "refresh_plan_sha256": S("b"), "refresh_changed": "true",
                  "calibration_performed": "true"}
        run = {"id": 5, "workflow_id": "build-gki-6.6.yml", "commit_sha": H("a"),
               "prettyref": kwargs["ready_branch"], "event_payload": json.dumps(
                   {"ref": "refs/heads/" + kwargs["ready_branch"], "inputs": inputs})}
        self.assertEqual(tool.correlate_child_run([run], **kwargs), run)
        bad = copy.deepcopy(run); bad["event_payload"] = json.dumps({"ref": "wrong", "inputs": inputs})
        with self.assertRaises(tool.RefreshError): tool.correlate_child_run([bad], **kwargs)
        for invalid_id in (True, 0, -1):
            with self.subTest(invalid_id=invalid_id):
                self.assertIsNone(tool.correlate_child_run(
                    [dict(run, id=invalid_id)], **dict(kwargs, before_run_id=-2)))

    def test_correlate_child_cli_emits_only_run_593_decimal_id(self):
        final_sha = "55c32cbb9c61e207c328da77df3b298cd12c7542"
        ready_branch = "automation/android15-6.6-ready-592-1"
        plan_sha256 = (
            "a8386f6232b6ae6efe522b706e21b796"
            "510af01b3cfcdc76b1d3d51539cc0723"
        )
        runs_path = self.root / "run-592-correlated-children.json"
        runs_path.write_text(json.dumps({"workflow_runs": [{
            "id": 593,
            "workflow_id": "build-gki-6.6.yml",
            "commit_sha": final_sha,
            "prettyref": ready_branch,
            "event_payload": json.dumps({
                "inputs": {
                    "calibration_performed": "true",
                    "expected_commit": final_sha,
                    "parent_run_id": "592",
                    "refresh_changed": "true",
                    "refresh_plan_sha256": plan_sha256,
                },
                "ref": "refs/heads/" + ready_branch,
            }),
            "status": "cancelled",
        }]}))
        command = [
            "python3", str(ROOT / "tools/refresh_android15_6_6_components.py"),
            "--root", str(ROOT), "correlate-child", "--runs", str(runs_path),
            "--before-run-id", "592", "--final-sha", final_sha,
            "--ready-branch", ready_branch, "--parent-run-id", "592",
            "--plan-sha256", plan_sha256, "--refresh-changed", "true",
            "--calibration-performed", "true",
        ]

        correlated = subprocess.run(command, check=False, capture_output=True, text=True)

        self.assertEqual(correlated.returncode, 0, correlated.stderr)
        self.assertRegex(correlated.stdout, r"\A[0-9]+\n\Z")
        self.assertEqual(correlated.stdout, "593\n")

        no_match_command = command.copy()
        no_match_command[no_match_command.index("592", 7)] = "594"
        no_match = subprocess.run(
            no_match_command, check=False, capture_output=True, text=True)
        self.assertEqual(no_match.returncode, 0, no_match.stderr)
        self.assertEqual(no_match.stdout, "")

    def test_relation_accepts_forward_and_equivalent_tree_rejects_rewrite(self):
        with mock.patch.object(tool, "git_text", side_effect=["x", "x", "subject", "", "1", "1"]):
            relation, _ = tool.relation_for(pathlib.Path("repo"), H("1"), H("2"))
            self.assertEqual(relation, "equivalent-tree")



    def test_real_tuple_transition_rolls_back_all_committed_contracts_on_write_failure(self):
        candidate = self.fixture.discover()
        before = self.cfg.read_bytes()
        original = tool.atomic_write
        calls = 0
        def fail(path, raw):
            nonlocal calls
            calls += 1
            if calls == 2: raise OSError('injected')
            return original(path, raw)
        with mock.patch.object(tool, 'atomic_write', side_effect=fail), self.assertRaises(OSError):
            tool.apply_plan(self.cfg, self.report, candidate)
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertFalse(self.report.exists())

    def test_committed_tuple_contract_rejects_stale_or_tampered_evidence(self):
        candidate = self.fixture.discover()
        tool.apply_plan(self.cfg, self.report, candidate)
        data = json.loads(self.cfg.read_text())
        tool.committed_component_contract(candidate, data)
        for name in candidate['components']:
            bad = copy.deepcopy(candidate); bad['components'][name]['new'] = H('b')
            with self.subTest(name=name), self.assertRaises(tool.RefreshError):
                tool.committed_component_contract(bad, data)




    def test_semantic_kernel_patches_tip_is_reported_unchanged_without_calibration(self):
        pinned, live = H("1"), H("a")
        with mock.patch.object(
            tool.kernel_patches_freshness, "pinned_commits",
            return_value={"android12-5.10": pinned, "android15-6.6": pinned},
        ), mock.patch.object(
            tool.kernel_patches_freshness, "select_refresh_pin", return_value=pinned
        ) as semantic, mock.patch.object(tool, "run"):
            normalized = tool.retain_kernel_patches_pin_if_semantically_current(
                pathlib.Path("audit.git"), "https://example.invalid/repo", pinned, live, ROOT)
        self.assertEqual(normalized, pinned)
        semantic.assert_called_once_with(pathlib.Path("audit.git"), live, ROOT, "android15-6.6")
        components = {name: {"old": pinned, "new": pinned} for name in tool.COMPONENTS}
        self.assertFalse(any(item["old"] != item["new"] for item in components.values()))
        self.assertFalse(tool.calibration_required_for_components(components))

    def test_android15_has_no_exact_tuple_retention_exception(self):
        self.assertNotIn('kernelsu_next', tool.COMPONENTS)
        self.assertNotIn('kernelsu_base', tool.COMPONENTS)
        self.assertEqual(tool.pinned_root_component()['relation'], 'pinned-boot-tested')

    def test_discover_preserves_alternate_patch_workspace_through_final_validation(self):
        original = tool.susfs_patch_contract.load_contract
        with mock.patch.object(tool.susfs_patch_contract, 'load_contract', wraps=original) as load:
            candidate = self.fixture.discover()
        self.assertIn(mock.call(self.root), load.call_args_list)
        self.assertEqual(candidate['susfs_patches'], original(self.root))
        (self.root/'.github/config/susfs-patches.json').write_text('{}')
        with self.assertRaises(tool.susfs_patch_contract.ContractError):
            tool.discover(self.cfg, self.root/'second-audit', self.root/'second.json')


    def test_discover_routes_forward_kernelsu_pair_through_paired_audit(self):
        candidate = self.fixture.discover()
        self.assertEqual(candidate['components']['bakasu'], dict(
            name='BakaSU', url=tool.bakasu_contract.identity()['repository'],
            ref='refs/heads/main', old=self.fixture.data['dependencies']['bakasu'],
            new=self.fixture.data['dependencies']['bakasu'], relation='unchanged'))
        self.assertFalse(any('Baka' in url for url, ref in self.fixture.remote_queries))
        for side in ('old', 'new'):
            bad = copy.deepcopy(candidate); bad['components']['bakasu'][side] = H('b')
            with self.assertRaises(tool.RefreshError): tool.validate_plan(bad, self.fixture.data)




    def test_future_ordinary_incoherent_tuple_still_fails_closed(self):
        candidate = self.fixture.discover()
        for field in candidate['kernelsu']:
            bad = copy.deepcopy(candidate); bad['kernelsu'][field] = 'changed'
            with self.subTest(field=field), self.assertRaises(tool.RefreshError):
                tool.validate_plan(bad, self.fixture.data)

    def test_malformed_derived_kernelsu_version_fails_closed(self):
        candidate = self.fixture.discover()
        for value in ('', '0', 0, True, 35225):
            bad = copy.deepcopy(candidate); bad['kernelsu']['version'] = value
            with self.subTest(value=value), self.assertRaises(tool.RefreshError):
                tool.validate_plan(bad, self.fixture.data)

    def test_apply_boundary_requires_exact_generated_plan_sha256(self):
        plan_path = self.root / "reviewed-plan.json"
        plan_path.write_bytes(b'{"complete":"review plan"}\n')
        reviewed = hashlib.sha256(plan_path.read_bytes()).hexdigest()
        self.assertEqual(tool.load_bound_plan(plan_path, reviewed),
                         {"complete": "review plan"})
        for supplied in ("", "not-a-hash", "0" * 64):
            with self.subTest(supplied=supplied), self.assertRaisesRegex(
                    tool.RefreshError, "generated plan SHA-256"):
                tool.load_bound_plan(plan_path, supplied)

    def test_apply_uses_verified_bytes_when_plan_path_is_replaced(self):
        plan_path = self.root / "reviewed-plan.json"
        replacement_path = self.root / "replacement-plan.json"
        cli_config = self.root / ".github/config/android15-6.6.json"
        cli_report = self.root / "reproducibility/android15-6.6-component-refresh.json"
        cli_config.parent.mkdir(parents=True, exist_ok=True)
        cli_config.write_bytes(self.cfg.read_bytes())
        approved = plan()
        replacement = copy.deepcopy(approved)
        replacement["components"]["susfs"].update(new=H("9"), new_tree=H("9"))
        approved_bytes = (json.dumps(approved, sort_keys=True) + "\n").encode()
        plan_path.write_bytes(approved_bytes)
        replacement_path.write_bytes(
            (json.dumps(replacement, sort_keys=True) + "\n").encode())
        reviewed = hashlib.sha256(approved_bytes).hexdigest()
        original_read_bytes = pathlib.Path.read_bytes
        original_compare_digest = tool.hmac.compare_digest
        plan_reads = []

        def count_plan_reads(path):
            if path == plan_path:
                plan_reads.append(path)
            return original_read_bytes(path)

        def replace_after_verification(actual, expected):
            matches = original_compare_digest(actual, expected)
            os.replace(replacement_path, plan_path)
            return matches

        original_run = tool.run
        def repository_identity(command, **kwargs):
            if command[-2:] not in (["rev-parse", "--show-toplevel"], ["rev-parse", "HEAD"]):
                return original_run(command, **kwargs)
            value = self.root if command[-1] == "--show-toplevel" else H("e")
            return subprocess.CompletedProcess(
                command, 0, stdout=(str(value) + "\n").encode(), stderr=b"")

        with mock.patch.object(pathlib.Path, "read_bytes", count_plan_reads), \
                mock.patch.object(tool.hmac, "compare_digest", replace_after_verification), \
                mock.patch.object(tool, "run", side_effect=repository_identity), \
                mock.patch.object(tool.sys, "argv", [
                    "refresh_android15_6_6_components.py", "--root", str(self.root),
                    "apply", "--plan", str(plan_path),
                    "--expected-plan-sha256", reviewed,
                ]), mock.patch("builtins.print") as print_mock:
            self.assertEqual(tool.main(), 0)

        self.assertEqual(plan_reads, [plan_path])
        print_mock.assert_called_once_with("changed")
        self.assertEqual(json.loads(plan_path.read_text()), replacement)
        self.assertEqual(json.loads(cli_report.read_text()), approved)
        self.assertEqual(json.loads(cli_config.read_text())["dependencies"]["susfs"], H("f"))




    pass

    pass

    pass

    pass

    pass

    def test_gitignore_covers_pycache_before_clean_worktree_gate(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        gitignore = (root / ".gitignore").read_text()
        self.assertIn("__pycache__/", gitignore)
        build = (root / "build-gki-6.6.sh").read_text()
        self.assertIn("status --porcelain --untracked-files=all", build)
        self.assertIn("repository worktree is not clean", build)

    pass

    def test_dedicated_evidence_and_runbook(self):
        from tools import bakasu_baseline
        bakasu_baseline.validate(ROOT, baseline=not bool(os.environ.get('GKI_REFRESH_PLAN_FILE')),
                                 family=os.environ.get('GKI_VALIDATION_FAMILY') or None)
        self.assertEqual(config()['kernelsu_identity'], tool.bakasu_contract.identity())

    def test_dedicated_evidence_forwards_validation_family(self):
        from tools import bakasu_baseline
        for family in ('android12-5.10', 'android15-6.6', '', None):
            with self.subTest(family=family), mock.patch.dict(os.environ):
                if family is None:
                    os.environ.pop('GKI_VALIDATION_FAMILY', None)
                else:
                    os.environ['GKI_VALIDATION_FAMILY'] = family
                with mock.patch.object(bakasu_baseline, 'validate') as validate:
                    self.test_dedicated_evidence_and_runbook()
                validate.assert_called_once_with(
                    ROOT, baseline=not bool(os.environ.get('GKI_REFRESH_PLAN_FILE')),
                    family=family or None)
        with mock.patch.dict(os.environ, GKI_VALIDATION_FAMILY='malformed'):
            with self.assertRaisesRegex(ValueError, 'unknown validation family'):
                self.test_dedicated_evidence_and_runbook()




if __name__ == "__main__":
    unittest.main()


class SharedBakaLifecycleFixtureTests(unittest.TestCase):
    def test_android15_fixture_owns_epoch_recalibration_request(self):
        from tests import refresh_lifecycle_fixture as lifecycle
        install_synthetic_nomount(self)
        for state in ('pending', 'stale', 'frozen'):
            with self.subTest(state=state):
                data = config()
                calibration = tool.pending_calibration()
                if state != 'pending':
                    calibration.update(status='frozen',
                        expected_compiled_config_sha256=S('1'),
                        observed_normal_image_sha256=S('2'),
                        source='forgejo-refresh-run-999-commit-'+H('a'),
                        build_epoch=tool.refresh_source_contract.gki.wild_build_epoch(data)
                                    - int(state == 'stale'))
                data['candidate_calibration'] = calibration
                candidate = lifecycle.plan('a15', data=data)
                requested = state != 'frozen'
                self.assertEqual(candidate.get('recalibration_requested', False), requested)
                self.assertEqual(candidate['calibration_required'], requested)
                self.assertEqual(candidate['changes_detected'], requested)
                if requested:
                    candidate.pop('recalibration_requested')
                else:
                    candidate['recalibration_requested'] = True
                with self.assertRaisesRegex(tool.RefreshError, 'recalibration request mismatch'):
                    tool.validate_plan(candidate, data)

    def test_nested_nomount_ownership_across_imported_producers(self):
        from tests.nomount_fixture import (own_nomount_pair, nomount_observation,
                                           approved_snapshot_pair, recorded_nomount_owner)
        from tests import refresh_lifecycle_fixture as lifecycle
        from tests.bakasu_producer_fixture import producer
        original = tool.NOMOUNT_CONTRACT
        with tempfile.TemporaryDirectory() as directory, recorded_nomount_owner(
                tool, pathlib.Path(directory), approved_snapshot_pair()):
            outer = producer(self, 'a15')
            try:
                expected = tool.nomount_identity()
                spec = importlib.util.spec_from_file_location('separate_producer', ROOT/'tools/refresh_android12_components.py')
                separate = importlib.util.module_from_spec(spec)
                separate.__package__ = 'tools'
                spec.loader.exec_module(separate)
                owner = unittest.TestCase()
                nested = outer.root/'nested'
                try:
                    own_nomount_pair(owner, separate, nested)
                    for module in (separate, lifecycle.a12, lifecycle.a15, tool):
                        self.assertEqual(module.NOMOUNT_CONTRACT, nested/'.github/config/nomount.json')
                        self.assertEqual(module.nomount_identity(), expected)
                    with nomount_observation(tool) as first:
                        with nomount_observation(separate) as second:
                            self.assertIs(first, second)
                    self.assertEqual(tool.nomount_identity(), expected)
                finally:
                    owner.doCleanups()
                self.assertEqual(tool.NOMOUNT_CONTRACT, outer.root/'.github/config/nomount.json')
            finally:
                outer.doCleanups()
        self.assertEqual(tool.NOMOUNT_CONTRACT, original)

    def test_shared_lifecycle_builds_valid_baka_plans(self):
        from tests import refresh_lifecycle_fixture as lifecycle
        for family, module, data in (
                ('a12', lifecycle.a12, (ROOT/'build-gki-5.10.sh').read_text()),
                ('a15', lifecycle.a15, config())):
            for advance in (False, True):
                with self.subTest(family=family, advance=advance):
                    candidate = lifecycle.plan(family, advance=advance)
                    module.validate_plan(candidate, data)
                    self.assertEqual(candidate['schema_version'], 3)
                    self.assertEqual(candidate['root_implementation'], 'bakasu')
                    self.assertNotIn('kernelsu_official_freshness', candidate)
