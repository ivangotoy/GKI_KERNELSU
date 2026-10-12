#!/usr/bin/env python3
import copy
from datetime import datetime, timezone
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
try:
    from tests import official_freshness_fixture as freshness_fixture
except ImportError:
    import official_freshness_fixture as freshness_fixture

from tools import refresh_android15_6_6_components as tool

from tools import gki_6_6_contract as contract_tool


H = lambda c: c * 40
S = lambda c: c * 64
OLD_SOURCE_HEAD = "0380f96e36da2491a299b5429a6bda378c69e09e"
LIVE_SOURCE_HEAD = "d8db4cf8c94dfd1f15b856d1ed22e355fddf1ce6"


def legacy_resolved_manifest() -> bytes:
    # Immutable historical blob, independent of the moving candidate manifest.
    raw = subprocess.check_output(
        ["git", "cat-file", "blob", "223088d5dd902b5af657e207c932be7d77b0ac44"], cwd=ROOT)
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


def audited_kernelsu_fixture_rev_parse(repository, *args):
    del repository
    if len(args) != 2 or args[0] != "rev-parse":
        raise AssertionError(f"unexpected fixture query: {args}")
    spec = args[1]
    record = AUDITED_KERNELSU_TREE_RECORDS[spec]
    mode, kind, oid_path = record.split(maxsplit=2)
    oid, path = oid_path.split("\t", 1)
    if mode not in {"100644", "100755"} or kind != "blob":
        raise AssertionError(f"malformed audited tree record: {record}")
    if path != spec.split(":", 1)[1]:
        raise AssertionError(f"audited tree record path mismatch: {record}")
    return oid


def config():
    canonical = json.loads((ROOT / ".github/config/android15-6.6.json").read_text())
    return {
        "device": "preserved", "version": "android15-6.6",
        "source_mode": "pinned-live-lts-head",
        "source_branch_ref": "refs/heads/android15-6.6-lts",
        "selected_head_commit": "0380f96e36da2491a299b5429a6bda378c69e09e",
        "source_date_epoch": 1786018841,
        "source_date_iso8601": "2026-08-06T12:20:41Z",
        "patchlevel_baseline": {
            "tag": "android15-6.6.142_r00", "tag_ref": "refs/tags/android15-6.6.142_r00",
            "tag_object": "28753897204dc59c4c79f00e7dfc3f3d5e2068d6",
            "peeled_commit": "1782065b5f3dad41d3785247e50820553c3473e6",
        },
        "kernel_version": "6.6.142", "sublevel": 142,
        "manifest_branch": "common-android15-6.6-lts",
        "manifest_head": "a669ea9178b4538fd7e701fee316c6531e5d6804", "kmi_generation": 8,
        "page_size_kib": 4,
        "resolved_manifest": {"path": ".github/config/manifests/android15-6.6.142-lts-head.xml",
                              "sha256": "0570e353e73138c31bec0de155ef8b4e93650f52aa987aa7404e73ac67a247cc",
                              "project_count": 33},
        "dependencies": {
            "kernelsu_next": H("1"), "kernelsu_base": H("2"), "susfs": H("3"),
            "kernel_patches": H("4"), "anykernel3": H("5"),
            "baseband_guard": H("6"),
            "droidspaces": canonical["dependencies"]["droidspaces"],
        },
        "kernelsu_identity": {"version": 33244, "tag": "v3.3.0",
                               "tag_object": H("a"), "tag_commit": H("b")},
        "kernelsu_official_sync": {
            **copy.deepcopy(canonical["kernelsu_official_sync"]), "commit": H("2")
        },
        "candidate_calibration": {
            "expected_compiled_config_sha256": "836005683a91a76334d35cc15de6052efa15f7f661a7f07b431633be7b3b6dd1",
            "observed_normal_image_sha256": "be81f1c65e84deb47005e2ddb8e79bbabbeac108c82c0b06832ae4fde6305283",
            "source": "forgejo-run-579-commit-7c41d4ecbc593b29f486e780fcbd8aa171e21cd1",
        },
        "official_toolchain": copy.deepcopy(canonical["official_toolchain"]),
        "build_profile": {"nomount_requested_value": "y", "lto_mode": "full", "image_payloads": ["Image"]},
        "droidspaces_contract": copy.deepcopy(canonical["droidspaces_contract"]),
        "build_identity": {
            "profile": "daily-driver", "label": "gki-android15-6.6-lts-daily",
            "source_short": "0380f96", "kernel_release": "6.6.142-android15-Wild",
            "artifact_stem": "gki-a15-6.6.142",
        },
        "unrelated": {"keep": [1, 2, 3]},
    }



def nomount_transition():
    from tests.refresh_lifecycle_fixture import nomount_transition as transition
    return transition(tool.nomount_identity())


def synthetic_pending_calibration(values):
    """Bind calibration to the final synthetic profile and its owned NoMount."""
    return {
        "expected_compiled_config_sha256": S("0"),
        "observed_normal_image_sha256": S("0"),
        "source": tool.pending_calibration_source(values, tool.nomount_identity()),
    }


def install_synthetic_nomount(test):
    """Own both sides of the frozen fixture's pair, independently of siblings."""
    from tests.nomount_fixture import approved_snapshot_pair, SnapshotFixture
    observation = getattr(getattr(tool.nomount_refresh.api, "side_effect", None), "__self__", None)
    pair = observation.pair if isinstance(observation, SnapshotFixture) else approved_snapshot_pair()
    work = tempfile.TemporaryDirectory()
    test.addCleanup(work.cleanup)
    root = pathlib.Path(work.name)
    shared = root / ".github/config/nomount.json"
    reviewed = root / "reproducibility/android15-6.6-component-refresh.json"
    shared.parent.mkdir(parents=True)
    reviewed.parent.mkdir()
    shared.write_text(json.dumps(pair))
    from tests.refresh_lifecycle_fixture import nomount_transition as transition
    reviewed.write_text(json.dumps({"schema_version": 2, "nomount": transition(pair)}))
    asset = root / "cache" / pathlib.Path(pair["module_asset_path"]).name
    asset.parent.mkdir(parents=True)
    asset.write_bytes(observation.payload if hasattr(observation, "payload")
                      else (pathlib.Path(os.environ["GKI_TEST_NOMOUNT_FIXTURE_DIR"]) / asset.name).read_bytes())
    for patch in (mock.patch.object(tool, "NOMOUNT_CONTRACT", shared),
                  mock.patch.object(tool.nomount_contract, "CONTRACT_PATH", shared),
                  mock.patch.dict(os.environ, GKI_NOMOUNT_CACHE_DIR=str(asset.parent))):
        patch.start()
        test.addCleanup(patch.stop)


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
    from tests.refresh_lifecycle_fixture import droidspaces_evidence
    values = config()
    components = {}
    for index, name in enumerate(tool.COMPONENTS):
        old = values["dependencies"][name]
        new = H("f") if changed and name == "susfs" else old
        components[name] = {
            **tool.COMPONENTS[name], "old": old, "new": new,
            "relation": "forward" if old != new else "unchanged",
            "old_tree": old, "new_tree": new,
            "new_subject": "candidate subject",
            "changed_paths": ["source/file.c"] if old != new else [],
            "forward_commit_count": 1 if old != new else 0,
            "reverse_commit_count": 0,
        }
        if name == "kernelsu_next":
            components[name].update(
                old_integrated_kernel_tree=old, new_integrated_kernel_tree=new,
                integrated_kernel_changed_paths=["M\tkernel/Kbuild"] if old != new else [])
    return {"schema_version": 2, "base_repository_commit": H("e"),
            tool.refresh_source_contract.DROIDSPACES_FIELD: droidspaces_evidence(components['droidspaces'], values['droidspaces_contract']),
            "nomount": nomount_transition(),
            "susfs_patches": copy.deepcopy(tool.SUSFS_PATCH_IDENTITY),
            "calibration_required": changed,
            "policy": {"selected_source": "pinned-live-lts-head-fail-if-branch-advances",
                       "toolchain": "immutable-official-clang-r510928-fulllto", "rewrites": "fail-closed"},
            "changes_detected": changed, "components": components,
            "kernelsu": {"merge_base": values["dependencies"]["kernelsu_base"],
                          "expected_version": 33244,
                          "current_version": 33244,
                          "current_tag": "v3.3.0", "current_tag_object": H("a"),
                          "current_tag_commit": H("b"), "version_tag": "v3.3.0",
                          "version_tag_object": H("a"), "version_tag_commit": H("b"),
                          "old_tree": values["dependencies"]["kernelsu_next"],
                          "new_tree": values["dependencies"]["kernelsu_next"],
                          "new_subject": "candidate subject",
                          "changed_paths": [],
                          "forward_commit_count": 0,
                          "reverse_commit_count": 0,
                          "old_integrated_kernel_tree": values["dependencies"]["kernelsu_next"],
                          "new_integrated_kernel_tree": values["dependencies"]["kernelsu_next"],
                          "integrated_kernel_changed_paths": []},
            "selected_source": tool.selected_source_identity(values),
            "resolved_manifest": copy.deepcopy(values["resolved_manifest"]),
            "official_toolchain": copy.deepcopy(values["official_toolchain"])}


def equivalent_integrated_kernel_tree_plan():
    candidate = plan()
    evidence = {
        "old_tree": H("6"), "new_tree": H("7"),
        "new_subject": "equivalent integrated kernel tree",
        "changed_paths": ["M\tmodule.c"],
        "forward_commit_count": 0, "reverse_commit_count": 1,
        "old_integrated_kernel_tree": H("8"),
        "new_integrated_kernel_tree": H("8"),
        "integrated_kernel_changed_paths": [],
    }
    candidate["components"]["kernelsu_next"].update(
        relation="equivalent-integrated-kernel-tree", **evidence)
    candidate["kernelsu"].update(evidence)
    return candidate


def reviewed_transition_config_and_plan():
    transition = tool.REVIEWED_KERNELSU_REWRITE
    values = config()
    values["dependencies"]["kernelsu_next"] = transition["old"]
    values["dependencies"]["kernelsu_base"] = transition["old_base"]
    values["kernelsu_identity"] = {
        "version": transition["old_version"], "tag": transition["old_tag"],
        "tag_object": transition["old_tag_object"], "tag_commit": transition["old_tag_commit"],
    }
    values["kernelsu_official_sync"]["commit"] = transition["old_base"]
    candidate = plan(False)
    for name in tool.COMPONENTS:
        candidate["components"][name]["old"] = values["dependencies"][name]
        candidate["components"][name]["new"] = values["dependencies"][name]
        candidate["components"][name]["old_tree"] = values["dependencies"][name]
        candidate["components"][name]["new_tree"] = values["dependencies"][name]
        if name == "kernelsu_next":
            candidate["components"][name]["old_integrated_kernel_tree"] = values["dependencies"][name]
            candidate["components"][name]["new_integrated_kernel_tree"] = values["dependencies"][name]
    candidate["components"]["kernelsu_next"] = {
        **tool.COMPONENTS["kernelsu_next"], **copy.deepcopy(transition),
    }
    candidate["components"]["kernelsu_base"].update(
        new=transition["new_base"], relation="forward",
        new_tree=transition["new_base_tree"], changed_paths=copy.deepcopy(transition["base_changed_paths"]),
        forward_commit_count=transition["base_forward_commit_count"], reverse_commit_count=0)
    relation_evidence = {
        key: copy.deepcopy(value) for key, value in transition.items()
        if key not in {"old", "new", "relation"}
    }
    candidate["kernelsu"] = {
        "merge_base": transition["new_base"],
        "expected_version": transition["new_version"],
        "current_version": transition["old_version"],
        "current_tag": transition["old_tag"],
        "current_tag_object": transition["old_tag_object"],
        "current_tag_commit": transition["old_tag_commit"],
        "version_tag": transition["new_tag"],
        "version_tag_object": transition["new_tag_object"],
        "version_tag_commit": transition["new_tag_commit"],
        **relation_evidence,
    }
    candidate["changes_detected"] = True
    candidate["calibration_required"] = True
    candidate["selected_source"] = tool.selected_source_identity(values)
    candidate["resolved_manifest"] = copy.deepcopy(values["resolved_manifest"])
    candidate["official_toolchain"] = copy.deepcopy(values["official_toolchain"])
    return values, candidate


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


class RefreshAndroid1566Test(freshness_fixture.SyntheticFreshnessMixin, unittest.TestCase):
    def test_wild_identity_matches_applied_and_unapplied_transition(self):
        # Discovery can replace the active plan with a NoMount-only refresh.
        # Its Wild identity must remain valid without changing the fixture.
        fixture = json.loads((ROOT / 'tests/fixtures/android15-historical-source-transition.json').read_text())
        data = fixture['profile']
        transition = fixture['source_transition']
        self.assertEqual(hashlib.sha256(json.dumps(
            transition, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
            'f46493a996f967dd0f67a67e7866045348c3f78aa05efc6baf390126903765c7')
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
        data = config()
        data["candidate_calibration"] = {
            "expected_compiled_config_sha256": S("1"),
            "observed_normal_image_sha256": S("2"),
            "source": "forgejo-refresh-run-42-commit-" + H("a"),
            "build_epoch": 1788582000,
        }
        self.assertEqual(tool.calibration_state(data, current_epoch=1788582000), "frozen")
        self.assertEqual(tool.calibration_state(data, current_epoch=1791174000), "stale")
        # Historical applied evidence is stable across a UTC month boundary.
        self.assertEqual(tool.calibration_state(data), "frozen")
        for value in (data["source_date_epoch"], 1776300934, "1788582000", True):
            data["candidate_calibration"]["build_epoch"] = value
            with self.subTest(epoch=value), self.assertRaisesRegex(tool.RefreshError, "epoch"):
                tool.calibration_state(data)


    def setUp(self):
        super().setUp()
        if self._testMethodName != "test_dedicated_evidence_and_runbook":
            install_nomount_observation(self)
            install_synthetic_nomount(self)
        proof = mock.patch.object(tool.refresh_source_contract, 'reprove_droidspaces')
        proof.start()
        self.addCleanup(proof.stop)
        configured_root = os.environ.get("GKI_TEST_DISK_ROOT")
        disk_test_root = (pathlib.Path(configured_root) if configured_root else
                          pathlib.Path.home() / ".cache" / "gki-refresh-unit-tests")
        if not disk_test_root.is_absolute():
            raise AssertionError("GKI_TEST_DISK_ROOT must be absolute")
        disk_test_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.tmp = tempfile.TemporaryDirectory(dir=disk_test_root)
        self.root = pathlib.Path(self.tmp.name)
        self.cfg = self.root / "config.json"
        self.report = self.root / "report.json"
        self.approval = self.root / "approval.json"
        self.cfg.write_text(json.dumps(config(), indent=2) + "\n")

    def tearDown(self):
        self.tmp.cleanup()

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
        canonical.parent.mkdir(parents=True)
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
            with self.assertRaises(tool.RefreshError):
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
        values = config()
        old_head = values["selected_head_commit"]
        new_head = "d8db4cf8c94dfd1f15b856d1ed22e355fddf1ce6"
        manifest = legacy_resolved_manifest()

        timestamp_repo = self.root / "timestamp.git"
        subprocess.run(["git", "init", "-q", str(timestamp_repo)], check=True)
        git_env = dict(os.environ, GIT_AUTHOR_DATE="2026-08-24T18:38:56+03:00",
                       GIT_COMMITTER_DATE="2026-08-24T18:38:56+03:00")
        subprocess.run(["git", "-C", str(timestamp_repo), "-c", "user.name=Fixture",
                        "-c", "user.email=fixture@example.invalid", "commit", "-q",
                        "--allow-empty", "-m", "timestamp fixture"], env=git_env, check=True)
        git_timestamp = subprocess.check_output(
            ["git", "-C", str(timestamp_repo), "show", "-s", "--format=%cI"], text=True).strip()
        self.assertEqual(git_timestamp, "2026-08-24T18:38:56+03:00")

        def audited_git(_repository, *args):
            answers = {
                ("merge-base", old_head, new_head): old_head,
                ("rev-list", "--count", f"{old_head}..{new_head}"): "38",
                ("rev-list", "--count", f"{new_head}..{old_head}"): "0",
                ("show", f"{new_head}:Makefile"): (
                    "VERSION = 6\nPATCHLEVEL = 6\nSUBLEVEL = 142\nEXTRAVERSION =\n"
                    "NAME = Pinguin\n"
                ),
                ("show", "-s", "--format=%ct", new_head): "1787585936",
                ("show", "-s", "--format=%cI", new_head): git_timestamp,
            }
            return answers[args]

        with mock.patch.object(tool, "git_text", side_effect=audited_git):
            reviewed = tool.review_source_head_advance(
                values, manifest, pathlib.Path("audited-common.git"), new_head
            )

        self.assertEqual(reviewed["relation"], "forward")
        self.assertEqual(reviewed["old_head"], old_head)
        self.assertEqual(reviewed["new_head"], new_head)
        self.assertEqual(reviewed["merge_base"], old_head)
        self.assertEqual(reviewed["forward_commit_count"], 38)
        self.assertEqual(reviewed["reverse_commit_count"], 0)
        self.assertEqual(reviewed["kernel_version"], "6.6.142")
        self.assertEqual(reviewed["source_date_epoch"], 1787585936)
        self.assertEqual(reviewed["source_date_iso8601"], "2026-08-24T15:38:56Z")
        self.assertEqual(reviewed["manifest_transition"]["changed_projects"], ["kernel/common"])
        self.assertEqual(reviewed["manifest_transition"]["unchanged_project_count"], 32)
        self.assertEqual(reviewed["resolved_manifest"]["project_count"], 33)
        self.assertNotEqual(
            reviewed["resolved_manifest"]["sha256"], values["resolved_manifest"]["sha256"]
        )
        self.assertIn(f'revision="{new_head}"', reviewed["resolved_manifest_xml"])
        self.assertNotIn(f'revision="{old_head}"', reviewed["resolved_manifest_xml"])
        candidate = tool.validate_source_transition(reviewed, values, applied=False)
        self.assertEqual(candidate["source_date_iso8601"], "2026-08-24T15:38:56Z")
        for invalid in ("invalid", "2026-08-24T15:38:56", "2026-08-24T15:38:57+00:00"):
            with self.subTest(timestamp=invalid):
                def invalid_git(repository, *args):
                    if "--format=%cI" in args:
                        return invalid
                    return audited_git(repository, *args)
                with mock.patch.object(tool, "git_text", side_effect=invalid_git), \
                        self.assertRaisesRegex(tool.RefreshError, "timestamp"):
                    tool.review_source_head_advance(values, manifest, timestamp_repo, new_head)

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
        values = config()
        old_head = values["selected_head_commit"]
        new_head = H("f")
        old_manifest = legacy_resolved_manifest()
        answers = {
            ("merge-base", old_head, new_head): old_head,
            ("rev-list", "--count", f"{old_head}..{new_head}"): "17",
            ("rev-list", "--count", f"{new_head}..{old_head}"): "0",
            ("show", f"{new_head}:Makefile"): (
                "VERSION = 6\nPATCHLEVEL = 6\nSUBLEVEL = 143\nEXTRAVERSION =\n"
            ),
            ("show", "-s", "--format=%ct", new_head): "1788000000",
            ("show", "-s", "--format=%cI", new_head): "2026-08-29T10:40:00Z",
        }
        with mock.patch.object(
            tool, "git_text", side_effect=lambda _repository, *args: answers[args]
        ):
            transition = tool.review_source_head_advance(
                values, old_manifest, pathlib.Path("audit.git"), new_head
            )
        candidate = plan(False)
        candidate["changes_detected"] = True
        candidate["calibration_required"] = True
        candidate["source_transition"] = transition
        candidate["policy"]["selected_source"] = (
            "pinned-live-lts-head-bounded-forward-retarget"
        )
        future_values = copy.deepcopy(values)
        future_values.update(
            selected_head_commit=transition["new_head"],
            kernel_version=transition["kernel_version"],
            sublevel=transition["sublevel"],
            source_date_epoch=transition["source_date_epoch"],
            source_date_iso8601=transition["source_date_iso8601"],
            resolved_manifest=transition["resolved_manifest"],
        )
        candidate["selected_source"] = tool.selected_source_identity(future_values)
        candidate["resolved_manifest"] = copy.deepcopy(transition["resolved_manifest"])

        workspace = self.root / "workspace"
        config_path = workspace / ".github/config/android15-6.6.json"
        report_path = workspace / "reproducibility/android15-6.6-component-refresh.json"
        old_path = workspace / transition["manifest_transition"]["old_path"]
        new_path = workspace / transition["manifest_transition"]["new_path"]
        config_path.parent.mkdir(parents=True)
        report_path.parent.mkdir(parents=True)
        old_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(values, indent=2) + "\n")
        old_path.write_bytes(old_manifest)

        self.assertTrue(tool.apply_plan(config_path, report_path, candidate))
        applied = json.loads(config_path.read_text())
        self.assertFalse(old_path.exists())
        self.assertEqual(new_path.read_bytes(), transition["resolved_manifest_xml"].encode())
        self.assertEqual(applied["kernel_version"], "6.6.143")
        self.assertEqual(applied["sublevel"], 143)
        self.assertEqual(applied["resolved_manifest"]["path"], new_path.relative_to(workspace).as_posix())
        self.assertEqual(applied["build_identity"], transition["build_identity"])
        self.assertEqual(json.loads(report_path.read_text()), candidate)

        rollback_root = self.root / "rollback"
        rollback_config = rollback_root / ".github/config/android15-6.6.json"
        rollback_report = rollback_root / "reproducibility/android15-6.6-component-refresh.json"
        rollback_old = rollback_root / transition["manifest_transition"]["old_path"]
        rollback_new = rollback_root / transition["manifest_transition"]["new_path"]
        rollback_config.parent.mkdir(parents=True)
        rollback_report.parent.mkdir(parents=True)
        rollback_old.parent.mkdir(parents=True, exist_ok=True)
        original_config = (json.dumps(values, indent=2) + "\n").encode()
        rollback_config.write_bytes(original_config)
        rollback_old.write_bytes(old_manifest)
        original_atomic_write = tool.atomic_write
        calls = 0

        def fail_report_write(path, data):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise OSError("injected report replacement failure")
            return original_atomic_write(path, data)

        with mock.patch.object(tool, "atomic_write", side_effect=fail_report_write), \
                self.assertRaises(OSError):
            tool.apply_plan(rollback_config, rollback_report, candidate)
        self.assertEqual(rollback_config.read_bytes(), original_config)
        self.assertEqual(rollback_old.read_bytes(), old_manifest)
        self.assertFalse(rollback_new.exists())
        self.assertFalse(rollback_report.exists())

        # Next-forward discovery uses the generated source and manifest, with no
        # source pin or version literal update between the two applications.
        next_head = H("e")
        next_sublevel = applied["sublevel"] + 1
        next_epoch = applied["source_date_epoch"] + 60
        answers = {
            ("merge-base", new_head, next_head): new_head,
            ("rev-list", "--count", f"{new_head}..{next_head}"): "1",
            ("rev-list", "--count", f"{next_head}..{new_head}"): "0",
            ("show", f"{next_head}:Makefile"): f"VERSION = 6\nPATCHLEVEL = 6\nSUBLEVEL = {next_sublevel}\nEXTRAVERSION =\n",
            ("show", "-s", "--format=%ct", next_head): str(next_epoch),
            ("show", "-s", "--format=%cI", next_head): datetime.fromtimestamp(next_epoch, timezone.utc).isoformat(),
        }
        with mock.patch.object(tool, "git_text", side_effect=lambda _repo, *args: answers[args]):
            following = tool.review_source_head_advance(applied, new_path.read_bytes(), self.root, next_head)
        next_values = tool.validate_source_transition(following, applied, applied=False)
        candidate.update(recalibration_requested=True, source_transition=following, selected_source=tool.selected_source_identity(next_values),
                         resolved_manifest=following["resolved_manifest"])
        self.assertTrue(tool.apply_plan(config_path, report_path, candidate))
        next_values = json.loads(config_path.read_text())
        tool.validate_plan(candidate, next_values, applied=True)
        self.assertFalse(new_path.exists())
        self.assertEqual(next_values["kernel_version"], f"6.6.{next_sublevel}")
        with mock.patch.object(tool, "ls_remote", return_value=next_head), mock.patch.object(tool, "fetch_source_audit_repository") as fetch:
            self.assertIsNone(tool.discover_source_head_transition(next_values,
                (workspace / next_values["resolved_manifest"]["path"]).read_bytes(), self.root / "no-change.git"))
            fetch.assert_not_called()

    def test_source_retarget_rejects_unrelated_manifest_project_drift(self):
        values = config()
        old_head = values["selected_head_commit"]
        new_head = "d8db4cf8c94dfd1f15b856d1ed22e355fddf1ce6"
        original = legacy_resolved_manifest()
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
        # Exercise the production binding function with only its data inputs.
        # No source checkout, Git history, or recursive nested suite is needed.
        workspace = self.root / "post-apply-fixture"
        # This synthetic future pair owns a fresh report/approval history; the
        # enclosing checkout may have selected-rebase evidence requiring a real
        # retirement audit, which this binding-only fixture does not construct.
        for relative in (
            ".github/config/android15-6.6.json",
            "reproducibility/latest-component-refresh.json",
            "build-gki-5.10.sh", "build-gki-6.6.sh",
        ):
            destination = workspace / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, destination)
        validator = (ROOT / "tests/validate-host-build.sh").read_text()
        binding_function = validator.split("validate_kernelsu_refresh_binding() {\n", 1)[1].split("\n}\n", 1)[0]
        # Imports come from the canonical repo; candidate data comes from scratch.
        binding_function = binding_function.replace('PYTHONPATH="$ROOT"', 'PYTHONPATH="$CANONICAL_ROOT"')

        config_path = workspace / ".github/config/android15-6.6.json"
        report_path = workspace / "reproducibility/android15-6.6-component-refresh.json"
        values = json.loads(config_path.read_text())
        values["candidate_calibration"] = synthetic_pending_calibration(values)
        config_path.write_text(json.dumps(values, indent=2) + "\n")
        old_integration = values["dependencies"]["kernelsu_next"]
        old_base = values["dependencies"]["kernelsu_base"]
        new_integration = H("7")
        new_base = H("8")
        old_commits = [H("b"), old_integration]
        new_commits = [H("d"), H("e"), new_integration]
        base_commits = [new_base]
        old_subjects = ["integration one", "integration two"]
        new_subjects = ["integration one", "integration two changed",
                        "coherent approved future KernelSU integration"]
        old_patch_ids = [H("9"), H("a")]
        new_patch_ids = [H("2"), H("3"), H("4")]
        paired = {
            "old_tree": H("1"), "new_tree": H("2"),
            "new_subject": "coherent approved future KernelSU integration",
            "changed_paths": ["M\tkernel/integration.c"],
            "forward_commit_count": 4, "reverse_commit_count": 2,
            "old_integrated_kernel_tree": H("3"),
            "new_integrated_kernel_tree": H("4"),
            "integrated_kernel_changed_paths": ["M\tintegration.c"],
            "old_base": old_base, "new_base": new_base,
            "old_base_tree": H("5"), "new_base_tree": H("6"),
            "old_base_kernel_tree": H("5"), "new_base_kernel_tree": H("6"),
            "base_changed_paths": ["M\tkernel/base.c"],
            "base_kernel_changed_paths": ["M\tbase.c"],
            "old_integration_merge_base": old_base,
            "new_integration_merge_base": new_base,
            "base_merge_base": old_base,
            "old_integration_commits": old_commits,
            "new_integration_commits": new_commits,
            "old_integration_commits_sha256": tool.sha256_lines(old_commits),
            "new_integration_commits_sha256": tool.sha256_lines(new_commits),
            "old_integration_commit_count": len(old_commits),
            "new_integration_commit_count": len(new_commits),
            "base_forward_commits": base_commits,
            "base_forward_commits_sha256": tool.sha256_lines(base_commits),
            "old_integration_subjects": old_subjects,
            "new_integration_subjects": new_subjects,
            "old_integration_subjects_sha256": tool.sha256_lines(old_subjects),
            "new_integration_subjects_sha256": tool.sha256_lines(new_subjects),
            "old_integration_subject_count": len(old_subjects),
            "new_integration_subject_count": len(new_subjects),
            "old_integration_patch_ids": old_patch_ids,
            "new_integration_patch_ids": new_patch_ids,
            "old_integration_patch_ids_sha256": tool.sha256_lines(old_patch_ids),
            "new_integration_patch_ids_sha256": tool.sha256_lines(new_patch_ids),
            "old_integration_patch_id_count": len(old_patch_ids),
            "new_integration_patch_id_count": len(new_patch_ids),
            "integration_series_comparison": "different-reviewed-series",
            "base_forward_commit_count": 1,
            "old_official_sync_commit": old_base,
            "new_official_sync_commit": new_base,
            "official_sync_repository": tool.KERNELSU_OFFICIAL_SYNC_FIXED["repository"],
            "official_sync_ref": "refs/heads/dev",
            "official_sync_remote_head": new_base,
        }
        components = {}
        for name, metadata in tool.COMPONENTS.items():
            old = values["dependencies"][name]
            components[name] = {
                **metadata, "old": old, "new": old, "relation": "unchanged",
                "old_tree": old, "new_tree": old, "new_subject": "unchanged",
                "changed_paths": [], "forward_commit_count": 0,
                "reverse_commit_count": 0,
            }
        components["kernelsu_base"].update(
            new=new_base, relation="forward", old_tree=paired["old_base_tree"],
            new_tree=paired["new_base_tree"],
            changed_paths=copy.deepcopy(paired["base_changed_paths"]),
            forward_commit_count=paired["base_forward_commit_count"],
        )
        components["kernelsu_next"] = {
            **tool.COMPONENTS["kernelsu_next"],
            "old": old_integration, "new": new_integration,
            "relation": tool.PAIRED_KERNELSU_FORWARD_RELATION,
            **copy.deepcopy(paired),
        }
        identity = values["kernelsu_identity"]
        candidate = {
            "schema_version": 2,
            "nomount": nomount_transition(),
            "susfs_patches": copy.deepcopy(tool.SUSFS_PATCH_IDENTITY),
            "base_repository_commit": H("6"),
            "calibration_required": True,
            "changes_detected": True,
            "policy": {
                "selected_source": "pinned-live-lts-head-fail-if-branch-advances",
                "toolchain": "immutable-official-clang-r510928-fulllto",
                "rewrites": "fail-closed",
            },
            "components": components,
            "kernelsu": {
                "merge_base": new_base,
                "expected_version": identity["version"] + 1,
                "current_version": identity["version"],
                "current_tag": identity["tag"],
                "current_tag_object": identity["tag_object"],
                "current_tag_commit": identity["tag_commit"],
                "version_tag": identity["tag"],
                "version_tag_object": identity["tag_object"],
                "version_tag_commit": identity["tag_commit"],
                **copy.deepcopy(paired),
            },
            "selected_source": tool.selected_source_identity(values),
            "resolved_manifest": copy.deepcopy(values["resolved_manifest"]),
            "official_toolchain": copy.deepcopy(values["official_toolchain"]),
        }
        if tool.calibration_state(values) in {"pending", "stale"}:
            candidate["recalibration_requested"] = True
        from tests.refresh_lifecycle_fixture import droidspaces_evidence
        candidate[tool.refresh_source_contract.DROIDSPACES_FIELD] = droidspaces_evidence(
            candidate['components']['droidspaces'], values['droidspaces_contract'])
        self.assertTrue(tool.apply_plan(config_path, report_path, candidate))
        applied_config_bytes = config_path.read_bytes()
        reviewed_plan = workspace / "reviewed-android15-refresh-plan.json"
        reviewed_plan.write_bytes(report_path.read_bytes())
        plan_sha256 = hashlib.sha256(reviewed_plan.read_bytes()).hexdigest()
        environment = os.environ.copy()
        nested_tmp = self.root / "nested-tmp"
        nested_tmp.mkdir()
        environment.update({
            "TMPDIR": str(nested_tmp),
            "GKI_TEST_DISK_ROOT": str(self.root / "nested-unit-tests"),
            "ROOT": str(workspace),
            "CANONICAL_ROOT": str(ROOT),
            "GKI_REFRESH_PLAN_FILE": str(reviewed_plan),
            "GKI_REFRESH_PLAN_SHA256": plan_sha256,
            "GITHUB_TOKEN": "",
            "FORGEJO_TOKEN": "",
        })
        def run_host():
            return subprocess.run(
                ["bash", "-c", "set -Eeuo pipefail\npass() { :; }\n" + binding_function],
                cwd=workspace,
                env=environment,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
            )

        result = run_host()
        self.assertEqual(result.returncode, 0, result.stdout)

        environment["GKI_REFRESH_PLAN_SHA256"] = "0" * 64
        result = run_host()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("not the exact generated plan", result.stdout)

        environment["GKI_REFRESH_PLAN_SHA256"] = plan_sha256
        inconsistent = json.loads(config_path.read_text())
        inconsistent["kernelsu_official_sync"]["commit"] = "0" * 40
        config_path.write_text(json.dumps(inconsistent, indent=2) + "\n")
        result = run_host()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("official-sync tuple is incoherent", result.stdout)

        frozen = json.loads(applied_config_bytes)
        frozen["candidate_calibration"] = {
            "expected_compiled_config_sha256": "836005683a91a76334d35cc15de6052efa15f7f661a7f07b431633be7b3b6dd1",
            "observed_normal_image_sha256": "be81f1c65e84deb47005e2ddb8e79bbabbeac108c82c0b06832ae4fde6305283",
            "source": "forgejo-run-579-commit-7c41d4ecbc593b29f486e780fcbd8aa171e21cd1",
        }
        config_path.write_text(json.dumps(frozen, indent=2) + "\n")
        approval_path = workspace / "reproducibility/android15-6.6-component-refresh-approval.json"
        approval = {
            "schema_version": 1,
            "approving_actor": "reviewer",
            "forgejo_run_id": 42,
            "forgejo_run_attempt": 1,
            "candidate_repository_commit": H("3"),
            "refresh_plan_sha256": plan_sha256,
            "calibration_sha256": S("4"),
            "selected_source": candidate["selected_source"],
        }
        approval_path.write_text(json.dumps(approval, indent=2, sort_keys=True) + "\n")
        environment.pop("GKI_REFRESH_PLAN_FILE")
        environment.pop("GKI_REFRESH_PLAN_SHA256")
        result = run_host()
        self.assertEqual(result.returncode, 0, result.stdout)

        approval["refresh_plan_sha256"] = S("0")
        approval_path.write_text(json.dumps(approval, indent=2, sort_keys=True) + "\n")
        result = run_host()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("approval/plan identity diverged", result.stdout)

    def test_reviewed_kernelsu_blobs_derive_from_exact_audited_tree_records(self):
        with mock.patch.object(
            tool, "git_text", side_effect=audited_kernelsu_fixture_rev_parse
        ):
            evidence = tool.reviewed_kernelsu_blob_evidence(
                pathlib.Path("audited-kernelsu.git"),
                AUDITED_KERNELSU_OLD,
                AUDITED_KERNELSU_NEW,
            )
        expected_specs = {
            "setup_blob": f"{AUDITED_KERNELSU_NEW}:kernel/setup.sh",
            "kbuild_blob": f"{AUDITED_KERNELSU_NEW}:kernel/Kbuild",
            "kconfig_blob": f"{AUDITED_KERNELSU_NEW}:kernel/Kconfig",
            "old_apk_sign_blob":
                f"{AUDITED_KERNELSU_OLD}:kernel/manager/apk_sign.c",
            "new_apk_sign_blob":
                f"{AUDITED_KERNELSU_NEW}:kernel/manager/apk_sign.c",
            "lkm_image_blob":
                f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image.rs",
            "lkm_bootstrap_blob":
                f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image_bootstrap.S",
            "lkm_btf_blob":
                f"{AUDITED_KERNELSU_NEW}:userspace/ksud/src/lkm_image_btf.rs",
        }
        self.assertEqual(
            evidence,
            {
                key: audited_kernelsu_fixture_rev_parse(
                    None, "rev-parse", spec
                )
                for key, spec in expected_specs.items()
            },
        )

    def test_reviewed_kernelsu_blob_gate_rejects_fixture_tampering(self):
        for tampered_spec in AUDITED_KERNELSU_TREE_RECORDS:
            def tampered_rev_parse(repository, *args):
                oid = audited_kernelsu_fixture_rev_parse(repository, *args)
                return "0" * 40 if args[1] == tampered_spec else oid

            with self.subTest(spec=tampered_spec), mock.patch.object(
                tool, "git_text", side_effect=tampered_rev_parse
            ), self.assertRaisesRegex(
                tool.RefreshError,
                "blob evidence differs from the exact reviewed commits",
            ):
                tool.reviewed_kernelsu_blob_evidence(
                    pathlib.Path("audited-kernelsu.git"),
                    AUDITED_KERNELSU_OLD,
                    AUDITED_KERNELSU_NEW,
                )
        with mock.patch.object(tool, "git_text") as git_text_mock, \
                self.assertRaisesRegex(
                    tool.RefreshError, "not for the exact reviewed commits"
                ):
            tool.reviewed_kernelsu_blob_evidence(
                pathlib.Path("audited-kernelsu.git"),
                AUDITED_KERNELSU_OLD,
                "0" * 40,
            )
        git_text_mock.assert_not_called()

    def test_exact_component_set_and_json_preservation(self):
        self.assertEqual(set(tool.COMPONENTS), {"kernelsu_next", "kernelsu_base", "susfs",
                         "kernel_patches", "anykernel3", "baseband_guard", "droidspaces"})
        before = json.loads(self.cfg.read_text())
        self.assertTrue(tool.apply_plan(self.cfg, self.report, plan()))
        after = json.loads(self.cfg.read_text())
        self.assertEqual(after["unrelated"], before["unrelated"])
        self.assertEqual(after["official_toolchain"], before["official_toolchain"])
        self.assertEqual(after["candidate_calibration"]["expected_compiled_config_sha256"], S("0"))
        self.assertEqual(after["candidate_calibration"]["observed_normal_image_sha256"], S("0"))
        self.assertEqual(after["candidate_calibration"]["source"], tool.pending_calibration_source(after))
        approval = json.loads(
            self.report.with_name("android15-6.6-component-refresh-approval.json").read_text()
        )
        report_sha256 = hashlib.sha256(self.report.read_bytes()).hexdigest()
        self.assertEqual(approval, {
            "schema_version": 1,
            "status": "component-refresh-awaiting-approved-calibration",
            "base_repository_commit": H("e"),
            "refresh_plan_sha256": report_sha256,
            "selected_source": tool.selected_source_identity(after),
            "resolved_manifest": after["resolved_manifest"],
        })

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
        before = self.cfg.read_bytes()
        self.assertFalse(tool.apply_plan(self.cfg, self.report, plan(False)))
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertFalse(self.report.exists())

    def test_no_change_refresh_rebinds_coherent_pending_plan_and_approval(self):
        previous = plan()
        self.assertTrue(tool.apply_plan(self.cfg, self.report, previous))
        previous_plan_bytes = self.report.read_bytes()
        approval_path = self.report.with_name(
            "android15-6.6-component-refresh-approval.json"
        )
        previous_approval_bytes = approval_path.read_bytes()
        pending = json.loads(self.cfg.read_text())
        self.assertEqual(tool.calibration_state(pending), "pending")

        current = copy.deepcopy(previous)
        current["base_repository_commit"] = H("9")
        current["changes_detected"] = True
        current["recalibration_requested"] = True
        current["calibration_required"] = True
        for name, item in current["components"].items():
            commit = pending["dependencies"][name]
            item.update(
                old=commit, new=commit, relation="unchanged",
                old_tree=commit, new_tree=commit, changed_paths=[],
                forward_commit_count=0, reverse_commit_count=0,
            )
            if name == "kernelsu_next":
                item.update(
                    old_integrated_kernel_tree=commit,
                    new_integrated_kernel_tree=commit,
                    integrated_kernel_changed_paths=[],
                )
        identity = pending["kernelsu_identity"]
        current["kernelsu"] = {
            "merge_base": pending["dependencies"]["kernelsu_base"],
            "expected_version": identity["version"],
            "current_version": identity["version"],
            "current_tag": identity["tag"],
            "current_tag_object": identity["tag_object"],
            "current_tag_commit": identity["tag_commit"],
            "version_tag": identity["tag"],
            "version_tag_object": identity["tag_object"],
            "version_tag_commit": identity["tag_commit"],
            **{
                key: copy.deepcopy(value)
                for key, value in current["components"]["kernelsu_next"].items()
                if key in {
                    "old_tree", "new_tree", "changed_paths",
                    "forward_commit_count", "reverse_commit_count", "new_subject",
                    "old_integrated_kernel_tree", "new_integrated_kernel_tree",
                    "integrated_kernel_changed_paths",
                }
            },
        }

        self.assertTrue(tool.apply_plan(self.cfg, self.report, current))
        expected_plan_bytes = (
            json.dumps(current, indent=2, sort_keys=True) + "\n"
        ).encode()
        self.assertNotEqual(previous_plan_bytes, expected_plan_bytes)
        self.assertEqual(self.report.read_bytes(), expected_plan_bytes)
        self.assertNotEqual(approval_path.read_bytes(), previous_approval_bytes)
        self.assertEqual(json.loads(approval_path.read_text()), {
            "schema_version": 1,
            "status": "component-refresh-awaiting-approved-calibration",
            "base_repository_commit": H("9"),
            "refresh_plan_sha256": hashlib.sha256(expected_plan_bytes).hexdigest(),
            "selected_source": current["selected_source"],
            "resolved_manifest": current["resolved_manifest"],
        })
        frozen = copy.deepcopy(pending)
        frozen["candidate_calibration"] = {
            "expected_compiled_config_sha256": S("1"),
            "observed_normal_image_sha256": S("2"),
            "source": "forgejo-refresh-run-42-commit-" + H("a"),
        }
        tool.committed_component_contract(current, frozen)

    def test_explicit_build_contract_recalibration_request_is_stale(self):
        stale = config()
        stale["candidate_calibration"] = {
            "expected_compiled_config_sha256": S("a"),
            "observed_normal_image_sha256": S("b"),
            "source": "forgejo-refresh-run-625-commit-" + H("c"),
            "recalibration_request": "android15-6.6-nomount-restored-v1",
        }
        self.assertEqual(tool.calibration_state(stale), "stale")
        for malformed in (
            "", "manual", "wildkernels-A5E6DAA-build-contract-v1",
            "wildkernels-deadbee-build-contract-v1",
        ):
            with self.subTest(malformed=malformed):
                candidate = copy.deepcopy(stale)
                candidate["candidate_calibration"]["recalibration_request"] = malformed
                with self.assertRaisesRegex(tool.RefreshError, "recalibration request"):
                    tool.calibration_state(candidate)


    def test_no_component_change_consumes_recalibration_request_atomically(self):
        stale = config()
        stale["candidate_calibration"]["recalibration_request"] = (
            "android15-6.6-nomount-restored-v1"
        )
        candidate = plan(changed=False)
        candidate["changes_detected"] = True
        candidate["calibration_required"] = True
        candidate["recalibration_requested"] = True
        tool.validate_plan(candidate, stale)

        config_path = self.root / "stale-config.json"
        report_path = self.root / "stale-report.json"
        approval_path = self.root / "android15-6.6-component-refresh-approval.json"
        config_path.write_text(json.dumps(stale, indent=2) + "\n")
        report_path.write_text(json.dumps(plan(changed=False), indent=2) + "\n")
        approval_path.write_text("{}\n")
        self.assertTrue(tool.apply_plan(config_path, report_path, candidate))
        updated = json.loads(config_path.read_text())
        self.assertEqual(tool.calibration_state(updated), "pending")
        self.assertIn("nomount-config-y-", updated["candidate_calibration"]["source"])
        self.assertEqual(updated["candidate_calibration"]["expected_compiled_config_sha256"], S("0"))
        self.assertEqual(updated["candidate_calibration"]["observed_normal_image_sha256"], S("0"))
        for key in stale.keys() - {"candidate_calibration"}:
            self.assertEqual(updated[key], stale[key], key)
        self.assertEqual(updated["dependencies"], stale["dependencies"])
        self.assertNotIn("recalibration_request", updated["candidate_calibration"])
        self.assertEqual(json.loads(report_path.read_text()), candidate)
        approval = json.loads(approval_path.read_text())
        self.assertEqual(
            approval["status"], "component-refresh-awaiting-approved-calibration"
        )

    def test_calibration_state_models_pending_frozen_and_canonical_contracts(self):
        pending = config()
        pending["candidate_calibration"] = {
            "expected_compiled_config_sha256": S("0"),
            "observed_normal_image_sha256": S("0"),
            "source": tool.pending_calibration_source(pending),
        }
        self.assertEqual(tool.calibration_state(pending), "pending")
        frozen = {"candidate_calibration": {
            "expected_compiled_config_sha256": S("a"),
            "observed_normal_image_sha256": S("c"),
            "source": "forgejo-refresh-run-42-commit-" + H("b"),
        }}
        self.assertEqual(tool.calibration_state(frozen), "frozen")
        invalid = copy.deepcopy(pending)
        invalid["candidate_calibration"]["source"] = "moving-pending"
        with self.assertRaisesRegex(tool.RefreshError, "calibration state"):
            tool.calibration_state(invalid)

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
            lambda p: p["components"]["kernelsu_next"].pop("changed_paths"),
            lambda p: p["components"]["kernelsu_next"].update(reverse_commit_count=1),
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
        result = self.root / "calibration.json"
        candidate_config_sha256 = hashlib.sha256(self.cfg.read_bytes()).hexdigest()
        result.write_text(json.dumps({"schema_version": 1, "kind": "android15-6.6-calibration",
            "candidate_repository_commit": H("e"), "base_repository_commit": candidate["base_repository_commit"],
            "candidate_config_sha256": candidate_config_sha256,
            "refresh_plan_sha256": plan_hash, "forgejo_run_id": 42, "forgejo_run_attempt": 1,
            "freshness": {"pre_build": "passed", "post_compile": "passed", "pre_package": "passed"},
            "components": {name: item["new"] for name, item in candidate["components"].items()},
            "selected_source": candidate["selected_source"],
            "resolved_manifest": candidate["resolved_manifest"],
            "kernelsu": {"version": 33244, "tag": "v3.3.0", "tag_object": H("a"), "tag_commit": H("b")},
            "toolchain": candidate["official_toolchain"],
            "droidspaces_contract": json.loads(self.cfg.read_text())["droidspaces_contract"],
            "build_identity": config()["build_identity"],
            "observed_build_identity": tool.refresh_source_contract.gki.observed_build_identity(
                json.loads(self.cfg.read_text()), "6.6.142-android15-Wild", 1788582000, H("e")),
            "nomount_requested_value": "y",
            "nomount": tool.nomount_identity(),
            "susfs_patches": tool.SUSFS_PATCH_IDENTITY,
            "hashes": {"normal_image_sha256": S("1"),
                       "normalized_config_sha256": S("3")},
            "terminal_reason": "calibration-sentinel", "publishable": False}) + "\n")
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
                                        H("e"), "42", "1", "alice", plan_hash)
        tool.freeze_calibration(self.cfg, result, self.report, self.approval, H("e"), "42", "1", "alice", plan_hash)
        frozen = json.loads(self.cfg.read_text())
        self.assertEqual(frozen["candidate_calibration"]["expected_compiled_config_sha256"], S("3"))
        self.assertEqual(frozen["candidate_calibration"]["observed_normal_image_sha256"], S("1"))
        self.assertEqual(frozen["candidate_calibration"]["build_epoch"], 1788582000)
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
            relation, _ = tool.relation_for(pathlib.Path("repo"), H("1"), H("2"), False)
            self.assertEqual(relation, "equivalent-tree")

    def test_generic_kernelsu_coherent_rebase_is_not_an_accepted_relation(self):
        candidate = plan()
        candidate["components"]["kernelsu_next"]["relation"] = "coherent-rebase"
        with self.assertRaisesRegex(tool.RefreshError, "unsafe relation"):
            tool.validate_plan(candidate, config())
        self.assertFalse(hasattr(tool, "kernelsu_rebase_relation"))

    def test_exact_reviewed_kernelsu_rewrite_plan_is_accepted_and_applies_atomically(self):
        values, candidate = reviewed_transition_config_and_plan()
        self.cfg.write_text(json.dumps(values, indent=2) + "\n")
        tool.validate_plan(candidate, values)
        self.assertTrue(tool.apply_plan(self.cfg, self.report, candidate))
        applied = json.loads(self.cfg.read_text())
        transition = tool.REVIEWED_KERNELSU_REWRITE
        self.assertEqual(applied["dependencies"]["kernelsu_next"], transition["new"])
        self.assertEqual(applied["dependencies"]["kernelsu_base"], transition["new_base"])
        self.assertEqual(applied["kernelsu_identity"], {
            "version": transition["new_version"], "tag": transition["new_tag"],
            "tag_object": transition["new_tag_object"], "tag_commit": transition["new_tag_commit"],
        })
        self.assertEqual(
            applied["kernelsu_official_sync"]["commit"], transition["new_base"]
        )
        self.assertEqual(json.loads(self.report.read_text()), candidate)
        self.assertEqual(
            tool.committed_component_contract(candidate, applied),
            {"dependencies": applied["dependencies"],
             "kernelsu_identity": applied["kernelsu_identity"]},
        )
        production = json.loads(
            (ROOT / ".github/config/android15-6.6.json").read_text())
        for key in (
                "dependencies", "kernelsu_identity", "kernelsu_official_sync",
                "candidate_calibration", "selected_head_commit", "source_date_epoch",
                "source_date_iso8601", "resolved_manifest", "build_identity",
                "kernel_version", "sublevel"):
            production[key] = copy.deepcopy(applied[key])
        contract_tool.validate_target(production, candidate)

    def test_real_tuple_transition_rolls_back_all_committed_contracts_on_write_failure(self):
        values, candidate = reviewed_transition_config_and_plan()
        self.cfg.write_text(json.dumps(values, indent=2) + "\n")
        self.report.write_bytes(b"{}\n")
        original_config = self.cfg.read_bytes()
        original_report = self.report.read_bytes()
        original_atomic_write = tool.atomic_write
        calls = 0

        def fail_report_write(path, data):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("injected report replacement failure")
            return original_atomic_write(path, data)

        with mock.patch.object(tool, "atomic_write", side_effect=fail_report_write), \
                self.assertRaises(OSError):
            tool.apply_plan(self.cfg, self.report, candidate)
        self.assertEqual(self.cfg.read_bytes(), original_config)
        self.assertEqual(self.report.read_bytes(), original_report)

    def test_committed_tuple_contract_rejects_stale_or_tampered_evidence(self):
        values, candidate = reviewed_transition_config_and_plan()
        self.cfg.write_text(json.dumps(values, indent=2) + "\n")
        tool.apply_plan(self.cfg, self.report, candidate)
        applied = json.loads(self.cfg.read_text())
        production = json.loads(
            (ROOT / ".github/config/android15-6.6.json").read_text())
        for key in (
                "dependencies", "kernelsu_identity", "kernelsu_official_sync",
                "candidate_calibration", "selected_head_commit", "source_date_epoch",
                "source_date_iso8601", "resolved_manifest", "build_identity",
                "kernel_version", "sublevel"):
            production[key] = copy.deepcopy(applied[key])
        contract_tool.validate_target(production, candidate)

        stale = copy.deepcopy(candidate)
        stale["components"]["kernelsu_next"]["new"] = candidate["components"]["kernelsu_next"]["old"]
        with self.assertRaises(tool.RefreshError):
            tool.committed_component_contract(stale, applied)
        with self.assertRaises(contract_tool.ContractError):
            contract_tool.validate_target(production, stale)

        tampered = copy.deepcopy(candidate)
        tampered["components"]["kernelsu_next"]["new_tree"] = H("0")
        with self.assertRaises(tool.RefreshError):
            tool.committed_component_contract(tampered, applied)
        with self.assertRaises(contract_tool.ContractError):
            contract_tool.validate_target(production, tampered)

        tampered_config = copy.deepcopy(applied)
        tampered_config["kernelsu_identity"]["version"] += 1
        with self.assertRaises(tool.RefreshError):
            tool.committed_component_contract(candidate, tampered_config)
        tampered_production = copy.deepcopy(production)
        tampered_production["kernelsu_identity"]["version"] += 1
        with self.assertRaises(contract_tool.ContractError):
            contract_tool.validate_target(tampered_production, candidate)

    def test_reviewed_kernelsu_rewrite_rejects_every_tampered_evidence_field(self):
        values, exact = reviewed_transition_config_and_plan()
        for field, value in tool.REVIEWED_KERNELSU_REWRITE.items():
            candidate = copy.deepcopy(exact)
            candidate["components"]["kernelsu_next"][field] = tampered(value)
            with self.subTest(field=field), self.assertRaises(tool.RefreshError):
                tool.validate_plan(candidate, values)

    def test_reviewed_kernelsu_rewrite_identity_gate_rejects_every_tampered_field(self):
        transition = tool.REVIEWED_KERNELSU_REWRITE
        old_identity = {"version": transition["old_version"], "tag": transition["old_tag"],
                        "tag_object": transition["old_tag_object"], "tag_commit": transition["old_tag_commit"]}
        old_tag_identity = (transition["old_tag"], transition["old_tag_object"], transition["old_tag_commit"])
        new_identity = (transition["new_version"], transition["new_tag"],
                        transition["new_tag_object"], transition["new_tag_commit"])
        args = [transition["old"], transition["new"], transition["old_base"], transition["new_base"],
                old_identity, old_tag_identity, new_identity]
        tool.validate_reviewed_kernelsu_identity_transition(*args)
        cases = []
        for index in range(4):
            cases.append((f"commit-{index}", index, tampered(args[index])))
        for field in old_identity:
            changed = copy.deepcopy(old_identity); changed[field] = tampered(changed[field])
            cases.append(("committed-" + field, 4, changed))
        for index in range(3):
            changed = list(old_tag_identity); changed[index] = tampered(changed[index])
            cases.append((f"audited-old-tag-{index}", 5, tuple(changed)))
        for index in range(4):
            changed = list(new_identity); changed[index] = tampered(changed[index])
            cases.append((f"live-identity-{index}", 6, tuple(changed)))
        for label, index, changed in cases:
            altered = copy.deepcopy(args); altered[index] = changed
            with self.subTest(field=label), self.assertRaises(tool.RefreshError):
                tool.validate_reviewed_kernelsu_identity_transition(*altered)

    def test_android15_reuses_verified_android12_rewrite_evidence(self):
        spec = importlib.util.spec_from_file_location(
            "refresh_android12_components_for_evidence", ROOT / "tools/refresh_android12_components.py")
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        android12 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(android12)
        android15_only = {"old_version", "new_version", "old_tag", "old_tag_object", "old_tag_commit",
                          "new_tag", "new_tag_object", "new_tag_commit"}
        shared = {key: value for key, value in tool.REVIEWED_KERNELSU_REWRITE.items()
                  if key not in android15_only}
        self.assertEqual(shared, android12.REVIEWED_KERNELSU_REWRITE)
        self.assertEqual(
            {key: tool.REVIEWED_KERNELSU_REWRITE[key] for key in android15_only},
            {
                "old_version": 33235, "new_version": 33239,
                "old_tag": "v3.3.0", "new_tag": "v3.3.0",
                "old_tag_object": "3b18216f71df189ab3d1b1ce0bdb21be1268e771",
                "old_tag_commit": "3b18216f71df189ab3d1b1ce0bdb21be1268e771",
                "new_tag_object": "3b18216f71df189ab3d1b1ce0bdb21be1268e771",
                "new_tag_commit": "3b18216f71df189ab3d1b1ce0bdb21be1268e771",
            },
        )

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
        self.assertFalse(hasattr(tool, "retain_kernelsu_pins_if_semantically_current"))
        build = (ROOT / "build-gki-6.6.sh").read_text()
        self.assertNotIn("kernelsu_semantic_freshness.py", build)
        self.assertIn("KernelSU refs moved; run the component refresh workflow", build)

    def test_discover_preserves_alternate_patch_workspace_through_final_validation(self):
        self.test_discover_routes_forward_kernelsu_pair_through_paired_audit(alternate=True)

    def test_discover_manager_only_observation_retains_pins_and_identity(self):
        self.test_discover_routes_forward_kernelsu_pair_through_paired_audit(manager_only=True)

    def test_discover_routes_forward_kernelsu_pair_through_paired_audit(self, alternate=False, manager_only=False):
        live_integration = "b4e8ba8caacf896ddc0b9b76ed3bb9eb1ef72565"
        live_base = "bdde17c3a1157bb8e79dcbaf747abb62c009f686"
        # Preserve the canonical target boundary while pinning this synthetic
        # transition to its immutable pre-refresh KernelSU baseline. The
        # production config is intentionally mutated before this suite reruns
        # in the approved pre-calibration candidate.
        values = json.loads(
            (ROOT / ".github/config/android15-6.6.json").read_text()
        )
        values["dependencies"]["kernelsu_next"] = AUDITED_KERNELSU_NEW
        values["dependencies"]["kernelsu_base"] = "234f6e040fcbca18b16d2398e1aa225712ec99ad"
        values["kernelsu_identity"]["version"] = 33239
        values["kernelsu_official_sync"]["commit"] = "234f6e040fcbca18b16d2398e1aa225712ec99ad"
        values["candidate_calibration"] = synthetic_pending_calibration(values)
        old_integration = values["dependencies"]["kernelsu_next"]
        old_base = values["dependencies"]["kernelsu_base"]
        old_version = values["kernelsu_identity"]["version"]
        self.assertEqual(values["kernelsu_official_sync"]["commit"], old_base)

        workspace = self.root / "workspace"
        config_path = workspace / ".github/config/android15-6.6.json"
        manifest_path = workspace / values["resolved_manifest"]["path"]
        config_path.parent.mkdir(parents=True)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(values, indent=2) + "\n")
        manifest_path.write_bytes((ROOT / values["resolved_manifest"]["path"]).read_bytes())

        # Discovery must validate the caller's source workspace, including patches.
        for relative in [tool.susfs_patch_contract.CONTRACT_PATH,
                         *(p['path'] for p in tool.SUSFS_PATCH_IDENTITY['patches'])]:
            destination = workspace / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((ROOT / relative).read_bytes())
        local_contract = tool.susfs_patch_contract.load_contract(workspace)
        if alternate:
            for item in local_contract['patches']:
                path = workspace / item['path']
                raw = path.read_bytes().replace(b'Subject: [PATCH]', b'Subject: [PATCH caller]')
                path.write_bytes(raw)
                item['sha256'] = tool.susfs_patch_contract.digest(raw)
            (workspace / tool.susfs_patch_contract.CONTRACT_PATH).write_text(json.dumps(local_contract))
        live = dict(values["dependencies"])
        live.update(kernelsu_next=live_integration, kernelsu_base=live_base)
        if manager_only:
            live["kernelsu_next"] = old_integration
        integration_paths = [f"M\tkernel/integration-{index:02d}.c" for index in range(17)]
        integration_paths += [f"M\tmanager/integration-{index:02d}.kt" for index in range(9)]
        integrated_kernel_paths = [f"M\tintegration-{index:02d}.c" for index in range(17)]
        base_paths = [f"M\tkernel/base-{index:02d}.c" for index in range(15)]
        base_paths += ["M\tuserspace/ksud/src/main.rs", "M\tmanager/build.gradle.kts"]
        old_commits = [f"{index:040x}" for index in range(1, 13)] + [old_integration]
        new_commits = [f"{index:040x}" for index in range(21, 34)] + [live_integration]
        base_commits = [f"{index:040x}" for index in range(41, 44)] + [live_base]
        old_subjects = [f"old integration subject {index}" for index in range(13)]
        new_subjects = [f"new integration subject {index}" for index in range(13)] + [
            "ordinary forward KernelSU update"
        ]
        old_patch_ids = [f"{index:040x}" for index in range(61, 74)]
        new_patch_ids = [f"{index:040x}" for index in range(81, 95)]
        paired_evidence = {
            "old_tree": H("6"), "new_tree": H("7"),
            "new_subject": "ordinary forward KernelSU update",
            "changed_paths": integration_paths,
            "forward_commit_count": 18, "reverse_commit_count": 13,
            "old_integrated_kernel_tree": H("8"),
            "new_integrated_kernel_tree": H("9"),
            "integrated_kernel_changed_paths": integrated_kernel_paths,
            "old_base": old_base,
            "new_base": live_base,
            "old_base_tree": H("a"), "new_base_tree": H("b"),
            "old_base_kernel_tree": H("c"), "new_base_kernel_tree": H("d"),
            "base_changed_paths": base_paths,
            "base_kernel_changed_paths": [f"M\tbase-{index:02d}.c" for index in range(15)],
            "old_integration_merge_base": old_base,
            "new_integration_merge_base": live_base,
            "base_merge_base": old_base,
            "old_integration_commits": old_commits,
            "new_integration_commits": new_commits,
            "old_integration_commits_sha256": tool.sha256_lines(old_commits),
            "new_integration_commits_sha256": tool.sha256_lines(new_commits),
            "old_integration_commit_count": len(old_commits),
            "new_integration_commit_count": len(new_commits),
            "base_forward_commits": base_commits,
            "base_forward_commits_sha256": tool.sha256_lines(base_commits),
            "old_integration_subjects": old_subjects,
            "new_integration_subjects": new_subjects,
            "old_integration_subjects_sha256": tool.sha256_lines(old_subjects),
            "new_integration_subjects_sha256": tool.sha256_lines(new_subjects),
            "old_integration_subject_count": len(old_subjects),
            "new_integration_subject_count": len(new_subjects),
            "old_integration_patch_ids": old_patch_ids,
            "new_integration_patch_ids": new_patch_ids,
            "old_integration_patch_ids_sha256": tool.sha256_lines(old_patch_ids),
            "new_integration_patch_ids_sha256": tool.sha256_lines(new_patch_ids),
            "old_integration_patch_id_count": len(old_patch_ids),
            "new_integration_patch_id_count": len(new_patch_ids),
            "integration_series_comparison": "different-reviewed-series",
            "base_forward_commit_count": 4,
            "old_official_sync_commit": old_base,
            "new_official_sync_commit": live_base,
            "official_sync_repository": tool.KERNELSU_OFFICIAL_SYNC_FIXED["repository"],
            "official_sync_ref": "refs/heads/dev",
            "official_sync_remote_head": live_base,
        }
        integration_only_commits = old_commits + [live_integration]
        integration_only_subjects = old_subjects + [
            "ordinary forward KernelSU update"
        ]
        integration_only_patch_ids = old_patch_ids + [H("f")]
        integration_only_evidence = {
            **paired_evidence,
            "forward_commit_count": 1,
            "reverse_commit_count": 0,
            "old_base": old_base,
            "new_base": old_base,
            "old_base_tree": H("a"),
            "new_base_tree": H("a"),
            "old_base_kernel_tree": H("c"),
            "new_base_kernel_tree": H("c"),
            "base_changed_paths": [],
            "base_kernel_changed_paths": [],
            "old_integration_merge_base": old_base,
            "new_integration_merge_base": old_base,
            "base_merge_base": old_base,
            "new_integration_commits": integration_only_commits,
            "new_integration_commits_sha256": tool.sha256_lines(
                integration_only_commits
            ),
            "new_integration_commit_count": len(integration_only_commits),
            "base_forward_commits": [],
            "base_forward_commits_sha256": tool.sha256_lines([]),
            "new_integration_subjects": integration_only_subjects,
            "new_integration_subjects_sha256": tool.sha256_lines(
                integration_only_subjects
            ),
            "new_integration_subject_count": len(integration_only_subjects),
            "new_integration_patch_ids": integration_only_patch_ids,
            "new_integration_patch_ids_sha256": tool.sha256_lines(
                integration_only_patch_ids
            ),
            "new_integration_patch_id_count": len(integration_only_patch_ids),
            "base_forward_commit_count": 0,
            "old_official_sync_commit": old_base,
            "new_official_sync_commit": old_base,
            "official_sync_remote_head": old_base,
            "integration_forward_merge_base": old_integration,
        }

        def live_ref(_url, ref):
            if _url == tool.nomount_identity()["repository"] and ref == tool.nomount_identity()["source_ref"]:
                return nomount_transition().get("freshness", {}).get("observed_head", tool.nomount_identity()["commit"])
            if _url == tool.COMMON_URL:
                return values["selected_head_commit"]
            if _url == tool.MANIFEST_URL:
                return values["manifest_head"]
            return live[next(name for name, meta in tool.COMPONENTS.items()
                             if meta["ref"] == ref)]

        def relation(_repository, old, new, allow_kernel_equivalence):
            evidence = {
                "old_tree": old,
                "new_tree": new,
                "new_subject": "ordinary forward KernelSU update" if old != new else "unchanged",
                "changed_paths": [],
                "forward_commit_count": 0,
                "reverse_commit_count": 0,
            }
            if old == new:
                if old == old_base:
                    evidence.update(old_tree=H("a"), new_tree=H("a"))
                if allow_kernel_equivalence:
                    evidence.update(
                        old_integrated_kernel_tree=H("8"),
                        new_integrated_kernel_tree=H("8"),
                        integrated_kernel_changed_paths=[],
                    )
                return "unchanged", evidence
            evidence.update(
                old_tree=H("6") if allow_kernel_equivalence else H("a"),
                new_tree=H("7") if allow_kernel_equivalence else H("b"),
                changed_paths=integration_paths if allow_kernel_equivalence else base_paths,
                forward_commit_count=5 if allow_kernel_equivalence else 4,
            )
            if allow_kernel_equivalence:
                evidence.update(
                    old_integrated_kernel_tree=H("8"),
                    new_integrated_kernel_tree=H("9"),
                    integrated_kernel_changed_paths=integrated_kernel_paths,
                )
            return "forward", evidence

        tag = values["kernelsu_identity"]["tag"]
        tag_object = values["kernelsu_identity"]["tag_object"]
        tag_commit = values["kernelsu_identity"]["tag_commit"]

        def git_value(_repository, *args):
            if args[:2] == ("merge-base", "--all"):
                return old_base if manager_only else args[-1]
            if args == ("merge-base", old_integration, old_base):
                return old_base
            if args[:3] == ("describe", "--tags", "--abbrev=0"):
                return tag
            if args == ("rev-parse", f"refs/tags/{tag}"):
                return tag_object
            if args == ("rev-parse", f"refs/tags/{tag}^{{commit}}"):
                return tag_commit
            if args == ("merge-base", live_integration, live_base):
                return live_base
            if args == ("merge-base", live_integration, old_base):
                return old_base
            if (len(args) == 2 and args[0] == "rev-parse"
                    and args[1] in {
                        f"{old_base}^{{commit}}",
                        f"{live_base}^{{commit}}",
                    }):
                return args[1].removesuffix("^{commit}")
            if args == ("rev-list", "--count", live_base):
                return str(old_version - 30000 + 4)
            if args == ("rev-list", "--count", old_base):
                return str(old_version - 30000)
            raise AssertionError(f"unexpected git query: {args}")

        def paired_relation(_repository, old, new, paired_old_base, paired_new_base):
            if old != new and paired_old_base == paired_new_base:
                return tool.INTEGRATION_ONLY_FORWARD_RELATION, integration_only_evidence
            if old == new or paired_old_base == paired_new_base:
                raise tool.RefreshError("one-sided KernelSU tuple is not a paired update")
            return tool.PAIRED_KERNELSU_FORWARD_RELATION, paired_evidence

        def command_result(command, **_kwargs):
            stdout = (H("e").encode() + b"\n"
                      if command[:3] == ["git", "-C", str(workspace)] else b"")
            return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr=b"")

        outputs = [self.root / "plan-one.json", self.root / "plan-two.json"]
        audits = [self.root / "audit-one", self.root / "audit-two"]
        def official_evidence(_repository, base, integration, **_kwargs):
            return {
                "official_sync_repository": tool.KERNELSU_OFFICIAL_SYNC_FIXED["repository"],
                "official_sync_ref": "refs/heads/dev",
                "official_sync_remote_head": live["kernelsu_base"],
                tool.official_freshness.FIELD: freshness_fixture.evidence(
                    integration, base, {"version": old_version + (4 if base == live_base else 0),
                                        "tag": tag, "tag_object": tag_object, "tag_commit": tag_commit},
                    observed_fork_dev_head=live["kernelsu_base"],
                    observed_official_head=live["kernelsu_base"]),
            }
        with mock.patch.object(tool, "ensure_disk_backed"), \
                mock.patch.object(tool, "assert_selected_source_exact"), \
                mock.patch.object(tool, "ls_remote", side_effect=live_ref), \
                mock.patch.object(tool.nomount_refresh, "discover", side_effect=lambda *_: nomount_transition()), \
                mock.patch.object(tool.susfs_patch_contract, "discover", return_value=local_contract), \
                mock.patch.object(tool.susfs_patch_contract, "verify_applicability", return_value={"test_only": True}), mock.patch.object(tool.refresh_source_contract, "audit", side_effect=__import__("tests.refresh_lifecycle_fixture", fromlist=["source_audit"]).source_audit), \
                mock.patch.object(tool.susfs_patch_contract, "remote_head", return_value=tool.SUSFS_PATCH_IDENTITY["commit"]), \
                mock.patch.object(tool, "fetch_audit_repository") as fetch_audit, \
                mock.patch.object(tool, "relation_for", side_effect=relation), \
                mock.patch.object(
                    tool, "paired_forward_kernelsu_relation",
                    side_effect=paired_relation,
                ) as paired, \
                mock.patch.object(
                    tool, "verify_official_kernelsu_base",
                    side_effect=official_evidence,
                ) as official, \
                mock.patch.object(tool, "remote_tag_identity", return_value=(tag_object, tag_commit)), \
                mock.patch.object(tool, "git_text", side_effect=git_value), \
                mock.patch.object(tool, "run", side_effect=command_result):
            plans = [tool.discover(config_path, audit, output)
                     for audit, output in zip(audits, outputs)]
            if manager_only:
                base_fetches = [call for call in fetch_audit.call_args_list
                                if call.args[2] == "refs/heads/dev"]
                self.assertTrue(base_fetches)
                self.assertTrue(all(call.args[-1] == live_base for call in base_fetches))
                for plan in plans:
                    self.assertEqual(plan["components"]["kernelsu_next"]["new"], old_integration)
                    self.assertEqual(plan["components"]["kernelsu_base"]["new"], old_base)
                    self.assertEqual(plan["components"]["kernelsu_base"]["relation"], "unchanged")
                    self.assertEqual(plan["kernelsu"]["expected_version"], old_version)
                    self.assertEqual(plan["kernelsu"]["version_tag"], tag)
                    self.assertEqual(plan[tool.official_freshness.FIELD]["observed_fork_dev_head"], live_base)
                paired.assert_not_called()
                return
            if alternate:
                self.assertTrue(all(p["susfs_patches"] == local_contract for p in plans))
                return

            live.update(kernelsu_next=live_integration, kernelsu_base=old_base)
            integration_only_plan = tool.discover(
                config_path, self.root / "audit-integration-only",
                self.root / "plan-integration-only.json",
            )
            self.assertEqual(
                integration_only_plan["components"]["kernelsu_next"]["relation"],
                tool.INTEGRATION_ONLY_FORWARD_RELATION,
            )
            self.assertEqual(
                integration_only_plan["components"]["kernelsu_base"]["relation"],
                "unchanged",
            )
            self.assertEqual(
                integration_only_plan["kernelsu"]["expected_version"], old_version
            )
            self.assertEqual(
                integration_only_plan["kernelsu"]["version_tag"], tag
            )

            live.update(kernelsu_next=old_integration, kernelsu_base=live_base)
            with self.assertRaisesRegex(tool.RefreshError, "one-sided KernelSU tuple"):
                tool.discover(
                    config_path, self.root / "audit-base-only",
                    self.root / "plan-base-only.json",
                )

            live.update(kernelsu_next=live_integration, kernelsu_base=live_base)
            official.side_effect = tool.RefreshError(
                "KernelSU base is not the exact official dev head"
            )
            rejected_output = self.root / "pershoot-only-plan.json"
            with self.assertRaisesRegex(tool.RefreshError, "exact official dev head"):
                tool.discover(
                    config_path, self.root / "audit-pershoot-only", rejected_output,
                )
            self.assertFalse(rejected_output.exists())

        self.assertEqual(paired.call_count, 4)
        self.assertEqual(official.call_count, 5)

        for field, bad_value in (
            ("new_integration_merge_base", H("0")),
            ("integration_forward_merge_base", H("0")),
            ("base_changed_paths", ["M\tkernel/base.c"]),
            ("base_forward_commit_count", 1),
            ("new_official_sync_commit", H("0")),
            ("official_sync_remote_head", H("0")),
            ("new_integration_commits", list(reversed(integration_only_commits))),
            ("new_integration_subjects", ["tampered", *integration_only_subjects[1:]]),
            ("new_integration_patch_ids", [H("0"), *integration_only_patch_ids[1:]]),
        ):
            malformed = copy.deepcopy(integration_only_plan)
            malformed["components"]["kernelsu_next"][field] = copy.deepcopy(bad_value)
            malformed["kernelsu"][field] = copy.deepcopy(bad_value)
            with self.subTest(integration_only_malformed=field), \
                    self.assertRaises(tool.RefreshError):
                tool.validate_plan(malformed, values)
        malformed_identity = copy.deepcopy(integration_only_plan)
        malformed_identity["kernelsu"]["expected_version"] += 1
        with self.assertRaisesRegex(tool.RefreshError, "identity"):
            tool.validate_plan(malformed_identity, values)

        integration_workspace = self.root / "integration-only-workspace"
        integration_config = (
            integration_workspace
            / ".github/config/android15-6.6.json"
        )
        integration_report = (
            integration_workspace
            / "reproducibility/android15-6.6-component-refresh.json"
        )
        integration_config.parent.mkdir(parents=True)
        integration_report.parent.mkdir(parents=True)
        integration_config.write_text(json.dumps(values, indent=2) + "\n")
        self.assertTrue(tool.apply_plan(
            integration_config, integration_report, integration_only_plan
        ))
        integration_applied = json.loads(integration_config.read_text())
        self.assertEqual(
            integration_applied["dependencies"]["kernelsu_next"], live_integration
        )
        self.assertEqual(
            integration_applied["dependencies"]["kernelsu_base"], old_base
        )
        self.assertEqual(integration_applied["kernelsu_identity"],
                         values["kernelsu_identity"])
        self.assertEqual(
            integration_applied["kernelsu_official_sync"]["commit"], old_base
        )
        tool.committed_component_contract(
            integration_only_plan, integration_applied
        )

        self.assertEqual(plans[0], plans[1])
        self.assertEqual(outputs[0].read_bytes(), outputs[1].read_bytes())
        self.assertTrue(plans[0]["changes_detected"])
        self.assertTrue(plans[0]["calibration_required"])
        self.assertEqual(
            plans[0]["components"]["kernelsu_next"]["relation"],
            tool.PAIRED_KERNELSU_FORWARD_RELATION,
        )
        self.assertEqual(plans[0]["components"]["kernelsu_base"]["relation"], "forward")
        self.assertEqual(len(plans[0]["components"]["kernelsu_next"]["changed_paths"]), 26)
        self.assertEqual(len(plans[0]["kernelsu"]["integrated_kernel_changed_paths"]), 17)
        self.assertEqual(len(plans[0]["kernelsu"]["base_changed_paths"]), 17)
        self.assertEqual(len(plans[0]["kernelsu"]["base_kernel_changed_paths"]), 15)
        self.assertEqual(plans[0]["kernelsu"]["expected_version"], old_version + 4)
        self.assertEqual(
            plans[0]["kernelsu"]["old_official_sync_commit"], old_base
        )
        self.assertEqual(
            plans[0]["kernelsu"]["new_official_sync_commit"], live_base
        )
        self.assertEqual(plans[0]["kernelsu"]["old_integration_patch_id_count"], 13)
        self.assertEqual(plans[0]["kernelsu"]["new_integration_patch_id_count"], 14)
        self.assertNotEqual(
            plans[0]["kernelsu"]["old_integration_patch_ids"],
            plans[0]["kernelsu"]["new_integration_patch_ids"],
        )
        self.assertEqual(
            plans[0]["kernelsu"]["integration_series_comparison"],
            "different-reviewed-series",
        )
        self.assertEqual(
            plans[0]["kernelsu"]["old_integration_patch_ids_sha256"],
            tool.sha256_lines(plans[0]["kernelsu"]["old_integration_patch_ids"]),
        )
        self.assertEqual(
            plans[0]["kernelsu"]["official_sync_repository"],
            tool.KERNELSU_OFFICIAL_SYNC_FIXED["repository"],
        )
        self.assertEqual(plans[0]["kernelsu"]["official_sync_ref"], "refs/heads/dev")
        self.assertEqual(plans[0]["kernelsu"]["official_sync_remote_head"], live_base)

        live.update(kernelsu_next=live_integration, kernelsu_base=live_base)
        self.assertTrue(tool.apply_plan(config_path, self.report, plans[0]))
        applied = json.loads(config_path.read_text())
        self.assertEqual(applied["kernelsu_official_sync"]["commit"], live_base)
        contract_tool.validate_target(applied, plans[0])

        added_evidence = (
            "old_integration_commits", "new_integration_commits",
            "old_integration_commits_sha256", "new_integration_commits_sha256",
            "old_integration_commit_count", "new_integration_commit_count",
            "old_integration_subjects", "new_integration_subjects",
            "old_integration_subjects_sha256", "new_integration_subjects_sha256",
            "old_integration_subject_count", "new_integration_subject_count",
            "old_integration_patch_ids", "new_integration_patch_ids",
            "old_integration_patch_ids_sha256", "new_integration_patch_ids_sha256",
            "old_integration_patch_id_count", "new_integration_patch_id_count",
            "integration_series_comparison", "old_official_sync_commit",
            "new_official_sync_commit", "official_sync_repository",
            "official_sync_ref", "official_sync_remote_head",
        )
        for section in ("component", "kernelsu"):
            for key in added_evidence:
                malformed = copy.deepcopy(plans[0])
                target = (malformed["kernelsu"] if section == "kernelsu"
                          else malformed["components"]["kernelsu_next"])
                target[key] = tampered(target[key])
                with self.subTest(section=section, tampered=key), \
                        self.assertRaises(tool.RefreshError):
                    tool.validate_plan(malformed, values)

        for key in added_evidence:
            malformed = copy.deepcopy(plans[0])
            changed_value = tampered(malformed["kernelsu"][key])
            malformed["kernelsu"][key] = changed_value
            malformed["components"]["kernelsu_next"][key] = copy.deepcopy(changed_value)
            with self.subTest(coherent_tamper=key), self.assertRaises(tool.RefreshError):
                tool.validate_plan(malformed, values)

        malformed = copy.deepcopy(plans[0])
        malformed["components"]["kernelsu_next"]["unexpected_official_sync"] = old_base
        with self.assertRaisesRegex(tool.RefreshError, "evidence schema"):
            tool.validate_plan(malformed, values)

        stale_sync = copy.deepcopy(applied)
        stale_sync["kernelsu_official_sync"]["commit"] = old_base
        with self.assertRaises(tool.RefreshError):
            tool.committed_component_contract(plans[0], stale_sync)
        with self.assertRaises(contract_tool.ContractError):
            contract_tool.validate_target(stale_sync, plans[0])

    def test_paired_forward_kernelsu_update_audits_independently_changed_series(self):
        repository = self.root / "kernelsu"
        repository.mkdir()

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(repository), *args], check=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ).stdout.strip()

        def write(relative, content):
            path = repository / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

        def commit(subject):
            git("add", ".")
            git("commit", "-q", "-m", subject)
            return git("rev-parse", "HEAD")

        git("init", "-q")
        git("config", "user.name", "Refresh Test")
        git("config", "user.email", "refresh@example.invalid")
        write("kernel/base.c", "base zero\n")
        write("manager/base.kt", "base zero\n")
        old_base = commit("base zero")

        git("switch", "-q", "-c", "old-integration")
        write("kernel/integration.c", "integration one\n")
        old_integration_one = commit("integration one")
        write("manager/integration.kt", "integration two\n")
        old_integration = commit("integration two")

        git("switch", "-q", "-c", "base-forward", old_base)
        write("manager/base.kt", "base one\n")
        commit("base one")
        write("manager/base-two.kt", "base two\n")
        new_base = commit("base two")

        git("switch", "-q", "-c", "new-integration", new_base)
        write("kernel/integration.c", "legitimate changed integration one\n")
        commit("integration one")
        write("manager/integration.kt", "legitimate changed integration two\n")
        commit("integration two changed")
        write("kernel/integration-three.c", "legitimate integration three\n")
        commit("integration three")
        new_integration = git("rev-parse", "HEAD")

        relation, evidence = tool.paired_forward_kernelsu_relation(
            repository / ".git", old_integration, new_integration,
            old_base, new_base,
        )
        self.assertEqual(relation, "paired-forward-kernelsu-update")
        self.assertEqual(evidence["old_integration_merge_base"], old_base)
        self.assertEqual(evidence["new_integration_merge_base"], new_base)
        self.assertEqual(evidence["base_merge_base"], old_base)
        self.assertEqual(evidence["old_official_sync_commit"], old_base)
        self.assertEqual(evidence["new_official_sync_commit"], new_base)
        self.assertEqual(evidence["old_integration_subjects"],
                         ["integration one", "integration two"])
        self.assertEqual(evidence["new_integration_subjects"],
                         ["integration one", "integration two changed", "integration three"])
        self.assertEqual(len(evidence["old_integration_commits"]), 2)
        self.assertEqual(len(evidence["new_integration_commits"]), 3)
        self.assertEqual(len(evidence["base_forward_commits"]), 2)
        self.assertEqual(evidence["old_integration_commit_count"], 2)
        self.assertEqual(evidence["new_integration_commit_count"], 3)
        self.assertEqual(evidence["old_integration_patch_id_count"], 2)
        self.assertEqual(evidence["new_integration_patch_id_count"], 3)
        self.assertNotEqual(evidence["old_integration_patch_ids"],
                            evidence["new_integration_patch_ids"])
        self.assertEqual(len(evidence["old_integration_patch_ids"]), 2)
        self.assertRegex(evidence["old_integration_patch_ids_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotEqual(evidence["old_integration_patch_ids_sha256"],
                            evidence["new_integration_patch_ids_sha256"])
        self.assertEqual(evidence["integration_series_comparison"],
                         "different-reviewed-series")
        self.assertTrue(evidence["changed_paths"])
        self.assertTrue(evidence["integrated_kernel_changed_paths"])
        self.assertEqual(evidence["old_base_kernel_tree"],
                         evidence["new_base_kernel_tree"])
        self.assertEqual(evidence["base_kernel_changed_paths"], [])

        git("switch", "-q", "-c", "same-subject-different-patch", new_base)
        write("kernel/integration.c", "arbitrary replacement\n")
        commit("integration one")
        write("manager/integration.kt", "arbitrary replacement\n")
        same_subject_rewrite = commit("integration two")
        _, same_subject_evidence = tool.paired_forward_kernelsu_relation(
            repository / ".git", old_integration, same_subject_rewrite,
            old_base, new_base,
        )
        self.assertEqual(same_subject_evidence["old_integration_subjects"],
                         same_subject_evidence["new_integration_subjects"])
        self.assertNotEqual(same_subject_evidence["old_integration_patch_ids"],
                            same_subject_evidence["new_integration_patch_ids"])
        self.assertEqual(same_subject_evidence["integration_series_comparison"],
                         "different-reviewed-series")

        git("switch", "-q", "old-integration")
        write("kernel/integration-forward.c", "strictly forward integration\n")
        integration_only_forward = commit("integration only forward")
        relation, evidence = tool.paired_forward_kernelsu_relation(
            repository / ".git", old_integration, integration_only_forward,
            old_base, old_base,
        )
        self.assertEqual(relation, "integration-only-forward")
        self.assertEqual(evidence["old_base"], old_base)
        self.assertEqual(evidence["new_base"], old_base)
        self.assertEqual(evidence["old_integration_merge_base"], old_base)
        self.assertEqual(evidence["new_integration_merge_base"], old_base)
        self.assertEqual(evidence["base_merge_base"], old_base)
        self.assertEqual(evidence["integration_forward_merge_base"], old_integration)
        self.assertEqual(evidence["old_official_sync_commit"], old_base)
        self.assertEqual(evidence["new_official_sync_commit"], old_base)
        self.assertEqual(evidence["base_forward_commits"], [])
        self.assertEqual(evidence["base_forward_commit_count"], 0)
        self.assertEqual(evidence["reverse_commit_count"], 0)
        self.assertEqual(evidence["forward_commit_count"], 1)
        self.assertEqual(
            evidence["new_integration_commits"][:-1],
            evidence["old_integration_commits"],
        )
        self.assertEqual(
            evidence["new_integration_patch_ids"][:-1],
            evidence["old_integration_patch_ids"],
        )
        self.assertEqual(evidence["new_integration_subjects"][-1],
                         "integration only forward")

        with self.assertRaisesRegex(tool.RefreshError, "strict forward"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", integration_only_forward, old_integration,
                old_base, old_base,
            )

        git("switch", "-q", "-c", "diverged-integration", old_base)
        write("kernel/diverged.c", "diverged integration\n")
        diverged_integration = commit("diverged integration")
        with self.assertRaisesRegex(tool.RefreshError, "strict forward"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", old_integration, diverged_integration,
                old_base, old_base,
            )
        with self.assertRaisesRegex(tool.RefreshError, "ancestry is incoherent"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", old_integration, integration_only_forward,
                new_base, new_base,
            )

        with self.assertRaisesRegex(tool.RefreshError, "series is empty"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", old_integration, new_base,
                old_base, new_base,
            )
        with self.assertRaisesRegex(tool.RefreshError, "one-sided KernelSU tuple"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", old_integration, old_integration,
                old_base, new_base,
            )
        with self.assertRaisesRegex(tool.RefreshError, "base is not a forward update"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", old_integration, new_integration,
                new_base, old_base,
            )

    def test_integration_only_equivalent_tree_rewrite_is_audited_exactly(self):
        repository = self.root / "equivalent-integration-rewrite"
        repository.mkdir()

        def git(*args, env=None):
            return subprocess.run(
                ["git", "-C", str(repository), *args], check=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                env=env,
            ).stdout.strip()

        def write(relative, content):
            path = repository / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

        def commit(subject, *, date=None):
            git("add", ".")
            environment = None
            if date is not None:
                environment = {
                    **os.environ,
                    "GIT_AUTHOR_DATE": date,
                    "GIT_COMMITTER_DATE": date,
                }
            git("commit", "-q", "-m", subject, env=environment)
            return git("rev-parse", "HEAD")

        git("init", "-q")
        git("config", "user.name", "Refresh Test")
        git("config", "user.email", "refresh@example.invalid")
        write("kernel/base.c", "unchanged official base\n")
        write("manager/base.kt", "unchanged official base\n")
        base = commit("official base")
        write("kernel/common.c", "common integration\n")
        common_integration = commit("common integration")
        write("manager/rewrite.kt", "byte-identical rewritten payload\n")
        old_integration = commit(
            "rewritten integration tip", date="2001-01-01T00:00:00Z"
        )

        git("switch", "-q", "-c", "equivalent-rewrite", common_integration)
        write("manager/rewrite.kt", "byte-identical rewritten payload\n")
        new_integration = commit(
            "rewritten integration tip", date="2002-01-01T00:00:00Z"
        )

        self.assertNotEqual(old_integration, new_integration)
        self.assertEqual(
            git("merge-base", old_integration, new_integration), common_integration
        )
        self.assertEqual(
            git("rev-list", "--count", f"{old_integration}..{new_integration}"), "1"
        )
        self.assertEqual(
            git("rev-list", "--count", f"{new_integration}..{old_integration}"), "1"
        )
        self.assertEqual(
            git("rev-parse", f"{old_integration}^{{tree}}"),
            git("rev-parse", f"{new_integration}^{{tree}}"),
        )
        self.assertEqual(
            git("rev-parse", f"{old_integration}:kernel"),
            git("rev-parse", f"{new_integration}:kernel"),
        )
        self.assertEqual(
            git("diff", "--name-status", old_integration, new_integration), ""
        )

        relation, evidence = tool.paired_forward_kernelsu_relation(
            repository / ".git", old_integration, new_integration, base, base,
        )
        self.assertEqual(relation, "integration-only-equivalent-tree")
        self.assertEqual(evidence["rewrite_merge_base"], common_integration)
        self.assertEqual(evidence["old_tree"], evidence["new_tree"])
        self.assertEqual(
            evidence["old_integrated_kernel_tree"],
            evidence["new_integrated_kernel_tree"],
        )
        self.assertEqual(evidence["changed_paths"], [])
        self.assertEqual(evidence["integrated_kernel_changed_paths"], [])
        self.assertEqual(evidence["old_base"], evidence["new_base"])
        self.assertEqual(
            evidence["old_integration_subjects"],
            evidence["new_integration_subjects"],
        )
        self.assertEqual(
            evidence["old_integration_patch_ids"],
            evidence["new_integration_patch_ids"],
        )
        self.assertEqual(
            evidence["old_integration_commit_count"],
            evidence["new_integration_commit_count"],
        )
        self.assertGreater(evidence["old_integration_commit_count"], 0)
        self.assertEqual(evidence["forward_commit_count"], 1)
        self.assertEqual(evidence["reverse_commit_count"], 1)

        old_subjects = ["kernel: susfs (v2.2.0): Introduce SuSFS"] + [
            f"unchanged integration {index}" for index in range(1, 13)
        ]
        new_subjects = ["kernel: susfs (v2.3.0): Introduce SuSFS"] + old_subjects[1:]
        self.assertTrue(tool.integration_rewrite_subjects_allowed(
            old_subjects, new_subjects, full_series_rewrite=True
        ))
        self.assertFalse(tool.integration_rewrite_subjects_allowed(
            old_subjects, new_subjects, full_series_rewrite=False
        ))
        self.assertFalse(tool.integration_subjects_equivalent(
            old_subjects[:1], new_subjects[:1]
        ))

        git("switch", "-q", "-c", "changed-rewrite-subject", common_integration)
        write("manager/rewrite.kt", "byte-identical rewritten payload\n")
        changed_subject = commit(
            "changed rewritten subject", date="2003-01-01T00:00:00Z"
        )
        with self.assertRaisesRegex(tool.RefreshError, "equivalent-tree"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", old_integration, changed_subject, base, base,
            )

        git("switch", "-q", "-c", "changed-rewrite-source", common_integration)
        write("manager/rewrite.kt", "changed rewritten payload\n")
        changed_source = commit(
            "rewritten integration tip", date="2004-01-01T00:00:00Z"
        )
        with self.assertRaisesRegex(tool.RefreshError, "equivalent-tree"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", old_integration, changed_source, base, base,
            )

        git("switch", "-q", "-c", "changed-rewrite-kernel", common_integration)
        write("manager/rewrite.kt", "byte-identical rewritten payload\n")
        write("kernel/common.c", "changed integrated kernel\n")
        changed_kernel = commit(
            "rewritten integration tip", date="2005-01-01T00:00:00Z"
        )
        with self.assertRaisesRegex(tool.RefreshError, "equivalent-tree"):
            tool.paired_forward_kernelsu_relation(
                repository / ".git", old_integration, changed_kernel, base, base,
            )

        evidence.update({
            "official_sync_repository":
                tool.KERNELSU_OFFICIAL_SYNC_FIXED["repository"],
            "official_sync_ref": "refs/heads/dev",
            "official_sync_remote_head": base,
        })
        values = config()
        values["dependencies"]["kernelsu_next"] = old_integration
        values["dependencies"]["kernelsu_base"] = base
        values["kernelsu_official_sync"]["commit"] = base
        candidate = plan(changed=False)
        candidate["changes_detected"] = True
        candidate["calibration_required"] = True
        base_tree = git("rev-parse", f"{base}^{{tree}}")
        candidate["components"]["kernelsu_base"] = {
            **tool.COMPONENTS["kernelsu_base"],
            "old": base,
            "new": base,
            "relation": "unchanged",
            "old_tree": base_tree,
            "new_tree": base_tree,
            "new_subject": "official base",
            "changed_paths": [],
            "forward_commit_count": 0,
            "reverse_commit_count": 0,
        }
        candidate["components"]["kernelsu_next"] = {
            **tool.COMPONENTS["kernelsu_next"],
            "old": old_integration,
            "new": new_integration,
            "relation": tool.INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
            **evidence,
        }
        basic_ksu_keys = {
            "merge_base", "expected_version", "current_version", "current_tag",
            "current_tag_object", "current_tag_commit", "version_tag",
            "version_tag_object", "version_tag_commit",
        }
        candidate["kernelsu"] = {
            key: value for key, value in candidate["kernelsu"].items()
            if key in basic_ksu_keys
        }
        candidate["kernelsu"]["merge_base"] = base
        candidate["kernelsu"].update(evidence)
        tool.validate_plan(candidate, values)

        for field, bad_value in (
            ("new_tree", H("0")),
            ("new_integrated_kernel_tree", H("0")),
            ("changed_paths", ["M\tmanager/rewrite.kt"]),
            ("integrated_kernel_changed_paths", ["M\trewrite.c"]),
            ("new_integration_subjects",
             ["changed subject", *evidence["new_integration_subjects"][1:]]),
            ("new_integration_patch_ids",
             list(reversed(evidence["new_integration_patch_ids"]))),
            ("new_integration_patch_ids",
             evidence["new_integration_patch_ids"][:-1]),
            ("new_integration_commit_count", 0),
            ("old_integration_commits", []),
            ("new_base", H("0")),
            ("official_sync_remote_head", H("0")),
            ("rewrite_merge_base", H("0")),
            ("forward_commit_count", 2),
            ("reverse_commit_count", 0),
        ):
            malformed = copy.deepcopy(candidate)
            malformed["components"]["kernelsu_next"][field] = copy.deepcopy(
                bad_value
            )
            malformed["kernelsu"][field] = copy.deepcopy(bad_value)
            with self.subTest(malformed_equivalent_rewrite=field), \
                    self.assertRaises(tool.RefreshError):
                tool.validate_plan(malformed, values)

    def test_official_base_verification_delegates_and_propagates_rejection(self):
        # Full real-Git coverage lives in test_kernelsu_official_freshness.
        proof = freshness_fixture.evidence(H("a"), H("b"), config()["kernelsu_identity"])
        with mock.patch.object(tool.official_freshness, "verify_remote", return_value=proof) as verify:
            result = tool.verify_official_kernelsu_base(self.root, H("b"), H("a"))
        verify.assert_called_once_with(H("a"), H("b"), previous_head=None)
        self.assertEqual(result[tool.official_freshness.FIELD], proof)
        with mock.patch.object(tool.official_freshness, "verify_remote", side_effect=tool.official_freshness.FreshnessError("official ancestry rejected")):
            with self.assertRaisesRegex(tool.RefreshError, "official ancestry rejected"):
                tool.verify_official_kernelsu_base(self.root, H("b"), H("a"))

    def test_future_ordinary_incoherent_tuple_still_fails_closed(self):
        identity = {"version": 34000, "tag": "v4.0.0", "tag_object": H("a"), "tag_commit": H("b")}
        tool.validate_committed_kernelsu_identity(identity, 34000, "v4.0.0", H("a"), H("b"))
        for field, value in (("version", 34001), ("tag", "v4.0.1"),
                             ("tag_object", H("c")), ("tag_commit", H("d"))):
            derived = [34000, "v4.0.0", H("a"), H("b")]
            derived[{"version": 0, "tag": 1, "tag_object": 2, "tag_commit": 3}[field]] = value
            with self.subTest(field=field), self.assertRaisesRegex(
                    tool.RefreshError, "committed KernelSU source/base/tag/version tuple is incoherent"):
                tool.validate_committed_kernelsu_identity(identity, *derived)

    def test_malformed_derived_kernelsu_version_fails_closed(self):
        for value in ("", "-1", "32x43", " 3243", "3243\nextra"):
            with self.subTest(value=value), mock.patch.object(
                tool, "git_text", return_value=value
            ), self.assertRaisesRegex(tool.RefreshError, "version count is malformed"):
                tool.derive_kernelsu_version(pathlib.Path("audit.git"), H("a"))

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
        cli_config.parent.mkdir(parents=True)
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

    def test_accepts_equivalent_integrated_kernel_tree_with_empty_changed_paths(self):
        tool.validate_plan(equivalent_integrated_kernel_tree_plan(), config())

    def test_rejects_equivalent_integrated_kernel_tree_without_changed_paths(self):
        candidate = equivalent_integrated_kernel_tree_plan()
        candidate["components"]["kernelsu_next"].pop("integrated_kernel_changed_paths")
        with self.assertRaisesRegex(tool.RefreshError, "integrated-kernel evidence schema"):
            tool.validate_plan(candidate, config())

    def test_rejects_equivalent_integrated_kernel_tree_with_nonempty_changed_paths(self):
        candidate = equivalent_integrated_kernel_tree_plan()
        paths = ["M\tkernel/Kbuild"]
        candidate["components"]["kernelsu_next"]["integrated_kernel_changed_paths"] = paths
        candidate["kernelsu"]["integrated_kernel_changed_paths"] = paths
        with self.assertRaisesRegex(tool.RefreshError, "integrated-kernel equivalence"):
            tool.validate_plan(candidate, config())






    def test_gitignore_covers_pycache_before_clean_worktree_gate(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        gitignore = (root / ".gitignore").read_text()
        self.assertIn("__pycache__/", gitignore)
        build = (root / "build-gki-6.6.sh").read_text()
        self.assertIn("status --porcelain --untracked-files=all", build)
        self.assertIn("repository worktree is not clean", build)



class AuthorizedRewriteComponentTests(unittest.TestCase):
    def setUp(self):
        install_nomount_observation(self)
        install_synthetic_nomount(self)
        from tests.test_kernelsu_official_freshness import OfficialFreshnessTests, rewrite_fixture
        self.fixture = OfficialFreshnessTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.authorization, self.context = rewrite_fixture(self.fixture)
        self.root = self.fixture.root
        self.cfg = self.root / "config.json"
        self.report = self.root / "android15-6.6-component-refresh.json"
        self.approval = self.report.with_name(self.report.stem + "-approval.json")
        self.values, self.candidate = self.make_plan(self.authorization, self.context)
        self.cfg.write_text(json.dumps(self.values))
        old = self.authorization["old"]["proof"]
        prior = {"components": {"kernelsu_next": {"new": old["integration"]},
                                "kernelsu_base": {"new": old["sync_commit"]}},
                 "kernelsu": {"expected_version": old["identity"]["version"],
                              "version_tag": old["identity"]["tag"],
                              "version_tag_object": old["identity"]["tag_object"],
                              "version_tag_commit": old["identity"]["tag_commit"]},
                 tool.official_freshness.FIELD: old}
        self.report.write_text(json.dumps(prior))
        self.approval.write_text(json.dumps({"refresh_plan_sha256": tool.sha256_bytes(self.report.read_bytes())}))
        real_remote = tool.official_freshness.verify_remote
        real_proof_run = tool.official_freshness.run
        def proof_run(*args):
            return real_proof_run(*(str(self.fixture.fork) if arg == tool.official_freshness.FORK
                else str(self.fixture.official) if arg == tool.official_freshness.OFFICIAL else arg
                for arg in args))
        def local_remote(*args, **kwargs):
            return real_remote(*args, **kwargs, official_url=str(self.fixture.official), fork_url=str(self.fixture.fork))
        for patch in (mock.patch.object(tool.official_freshness, "verify_remote", side_effect=local_remote),
                      mock.patch.object(tool.official_freshness, "run", side_effect=proof_run),
                      mock.patch.object(tool.refresh_source_contract, "reprove_droidspaces")):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def make_plan(authorization, context):
        values, candidate = config(), plan(False)
        old, new = (authorization[side]["proof"] for side in ("old", "new"))
        for name in ("kernelsu_next", "kernelsu_base"):
            candidate["components"][name] = {**tool.COMPONENTS[name],
                **tool.official_freshness.rewrite_component(authorization, name, context)}
            values["dependencies"][name] = candidate["components"][name]["old"]
        values["kernelsu_identity"] = copy.deepcopy(old["identity"])
        values["kernelsu_official_sync"]["commit"] = old["sync_commit"]
        candidate[tool.official_freshness.FIELD] = copy.deepcopy(new)
        candidate["kernelsu"] = {
            "merge_base": new["sync_commit"], "expected_version": new["identity"]["version"],
            "current_version": old["identity"]["version"], "current_tag": old["identity"]["tag"],
            "current_tag_object": old["identity"]["tag_object"], "current_tag_commit": old["identity"]["tag_commit"],
            "version_tag": new["identity"]["tag"], "version_tag_object": new["identity"]["tag_object"],
            "version_tag_commit": new["identity"]["tag_commit"],
            **{key: candidate["components"]["kernelsu_next"][key]
               for key in tool.official_freshness.REWRITE_EVIDENCE_KEYS}}
        candidate.update(changes_detected=True, calibration_required=True)
        return values, candidate

    def test_real_git_apply_reproves_exact_pair_and_clears_compiled_hashes(self):
        tool.validate_plan(self.candidate, self.values)
        self.assertTrue(tool.apply_plan(self.cfg, self.report, self.candidate))
        applied = json.loads(self.cfg.read_text())
        for name in ("kernelsu_next", "kernelsu_base"):
            self.assertEqual(applied["dependencies"][name], self.candidate["components"][name]["new"])
        self.assertEqual(applied["kernelsu_identity"], self.authorization["new"]["proof"]["identity"])
        self.assertEqual(tool.calibration_state(applied), "pending")
        for key in ("expected_compiled_config_sha256", "observed_normal_image_sha256"):
            self.assertEqual(applied["candidate_calibration"][key], tool.ZERO_SHA256)
        tool.committed_component_contract(self.candidate, applied)
        self.assertEqual(tool.reprove_official_plan(self.candidate, self.report), self.authorization["new"]["proof"])

    def test_identical_tree_rebase_discover_apply_and_reproof(self):
        from tests.test_kernelsu_official_freshness import rebase_fixture
        self.context = rebase_fixture(self.fixture, self.authorization, self.context)
        selected = self.context["selected"]["integration"]
        dynamic = tool.official_freshness.validate_rewrite_context(
            self.context, selected, self.authorization["new"]["proof"]["sync_commit"])
        self.values, self.candidate = self.make_plan(dynamic, self.context)
        self.candidate["kernelsu"]["selected"] = self.context["selected"]
        self.candidate[tool.official_freshness.FIELD]["reviewed_integration"] = self.context
        self.test_discovery_audits_both_divergent_components_with_real_git()
        tool.validate_plan(self.candidate, self.values)
        self.assertTrue(tool.apply_plan(self.cfg, self.report, self.candidate))
        self.assertEqual(tool.calibration_state(json.loads(self.cfg.read_text())), "pending")
        self.assertEqual(tool.reprove_official_plan(self.candidate, self.report),
                         self.candidate[tool.official_freshness.FIELD])

    def test_every_component_and_identity_field_is_exact(self):
        for section, fields in (("components", ("kernelsu_next", "kernelsu_base")), ("kernelsu", (None,))):
            for name in fields:
                original = self.candidate[section] if name is None else self.candidate[section][name]
                for key, value in original.items():
                    altered = copy.deepcopy(self.candidate)
                    target = altered[section] if name is None else altered[section][name]
                    target[key] = tampered(value)
                    with self.subTest(section=section, name=name, key=key), self.assertRaises(tool.RefreshError):
                        tool.validate_plan(altered, self.values)
        altered = copy.deepcopy(self.candidate)
        altered["calibration_required"] = False
        with self.assertRaises(tool.RefreshError):
            tool.validate_plan(altered, self.values)
        for name in ("kernelsu_next", "kernelsu_base"):
            altered = copy.deepcopy(self.candidate)
            altered["components"][name]["relation"] = "forward"
            with self.assertRaises(tool.RefreshError):
                tool.validate_plan(altered, self.values)
        for key in ("ahead_commit_count", "behind_commit_count"):
            altered = copy.deepcopy(self.candidate)
            altered["kernelsu"][key] = True
            with self.assertRaises(tool.RefreshError):
                tool.validate_plan(altered, self.values)

    def test_selected_rebase_forward_successors_pending_and_frozen(self):
        self.exercise_successors = True
        self.test_identical_tree_rebase_discover_apply_and_reproof()

    def check_forward_successors(self, config_path, report, live, state):
        approval = report.with_name(report.stem + "-approval.json")
        saved = {path: path.read_bytes() for path in (config_path, report, approval)}
        selected, base = live["kernelsu_next"], live["kernelsu_base"]
        f = self.fixture
        files = {**f.files, "kernel/sub/input.c": ("100644", "reviewed changed kernel")}
        integration_files = {**files, "kernel/integration.c": ("100644", "new integration")}
        for paired in (False, True):
            with self.subTest(state=state, paired=paired):
                label = state + ("-paired" if paired else "-integration")
                try:
                    new_base = base
                    successor_files = {**integration_files, "kernel/next.c": ("100644", "forward")}
                    if paired:
                        base_files = {**files, "kernel/sub/input.c": ("100644", "ordinary forward kernel")}
                        new_base = f.commit(base_files, base)
                        f.git(f.official, "update-ref", "refs/heads/dev", new_base)
                        f.follow_fork(new_base)
                        successor_files = {**base_files, "kernel/integration.c": ("100644", "next integration")}
                    successor = f.commit(successor_files, new_base if paired else selected, repo=f.fork)
                    f.git(f.fork, "update-ref", "refs/heads/dev-susfs", successor)
                    live.update(kernelsu_next=successor, kernelsu_base=new_base)
                    candidate = tool.discover(config_path, self.root / (label + "-audit"), self.root / (label + ".json"))
                    self.assertNotIn("reviewed_integration", candidate[tool.official_freshness.FIELD])
                    self.assertEqual(candidate["components"]["kernelsu_next"]["relation"],
                        tool.PAIRED_KERNELSU_FORWARD_RELATION if paired else tool.INTEGRATION_ONLY_FORWARD_RELATION)
                    # Binding a new approval digest cannot legitimize stale or mixed history.
                    for mutation in ("selection", "predecessor", "inventory", "old-tuple", "context", "audit"):
                        altered = copy.deepcopy(candidate)
                        prior = json.loads(saved[report])
                        proof = prior[tool.official_freshness.FIELD]
                        if mutation == "selection":
                            proof["reviewed_integration"]["selected"]["anchor_history"]["ahead_commit_count"] += 1
                            if "selected" in prior["components"]["kernelsu_next"]:
                                for name in ("kernelsu_next", "kernelsu_base"):
                                    prior["components"][name]["selected"] = proof["reviewed_integration"]["selected"]
                        elif mutation == "predecessor":
                            proof["reviewed_integration"]["predecessor"]["official_forward_count"] += 1
                        elif mutation == "inventory":
                            proof["consumed_integration_kernel"]["entries_sha256"] = "0" * 64
                        elif mutation == "old-tuple":
                            altered["components"]["kernelsu_next"]["old"] = self.authorization["new"]["proof"]["integration"]
                        elif mutation == "context":
                            altered[tool.official_freshness.FIELD]["reviewed_integration"] = {"selected": {}}
                        else:
                            altered["components"]["kernelsu_next"]["new_subject"] = "forged audit"
                        report.write_text(json.dumps(prior))
                        approval.write_text(json.dumps({"refresh_plan_sha256": tool.sha256_bytes(report.read_bytes())}))
                        before = {path: path.read_bytes() for path in saved}
                        with self.subTest(mutation=mutation), self.assertRaises((tool.RefreshError, tool.official_freshness.FreshnessError)):
                            tool.reprove_official_plan(altered, report, applying=True)
                        with self.subTest(apply_mutation=mutation), self.assertRaises((tool.RefreshError, tool.official_freshness.FreshnessError)):
                            tool.apply_plan(config_path, report, altered)
                        if mutation in {"selection", "predecessor", "inventory"}:
                            with self.subTest(discover_mutation=mutation), self.assertRaises((tool.RefreshError, tool.official_freshness.FreshnessError)):
                                tool.discover(config_path, self.root / (label + mutation + "-audit"),
                                              self.root / (label + mutation + ".json"))
                        self.assertEqual({path: path.read_bytes() for path in saved}, before)
                        for path, raw in saved.items():
                            path.write_bytes(raw)
                    self.assertTrue(tool.apply_plan(config_path, report, candidate))
                    self.assertEqual(tool.calibration_state(json.loads(config_path.read_text())), "pending")
                    tool.committed_component_contract(candidate, json.loads(config_path.read_text()))
                    tool.reprove_official_plan(candidate, report)
                    if not paired:
                        # Neither changed-source nor equivalent-tree sibling rewrites may retire selection.
                        for kind, rewritten_files in (("changed", successor_files), ("equivalent", integration_files)):
                            sibling = f.commit(rewritten_files, base, repo=f.fork)
                            f.git(f.fork, "update-ref", "refs/heads/dev-susfs", sibling)
                            live["kernelsu_next"] = sibling
                            for path, raw in saved.items():
                                path.write_bytes(raw)
                            with self.subTest(rewrite=kind), self.assertRaises(tool.RefreshError):
                                tool.discover(config_path, self.root / (label + kind + "-audit"),
                                              self.root / (label + kind + ".json"))
                finally:
                    for path, raw in saved.items():
                        path.write_bytes(raw)
                    f.git(f.official, "update-ref", "refs/heads/dev", base)
                    f.git(f.fork, "update-ref", "refs/heads/dev", base)
                    f.git(f.fork, "update-ref", "refs/heads/dev-susfs", selected)
                    live.update(kernelsu_next=selected, kernelsu_base=base)

    def test_apply_rejects_persisted_predecessor_tampering_before_writes(self):
        before = self.cfg.read_bytes()
        prior = json.loads(self.report.read_text())
        prior[tool.official_freshness.FIELD]["consumed_integration_kernel"]["entries_sha256"] = "0" * 64
        self.report.write_text(json.dumps(prior))
        # Even replacing the approval digest cannot authorize changed original proof.
        self.approval.write_text(json.dumps({"refresh_plan_sha256": tool.sha256_bytes(self.report.read_bytes())}))
        with self.assertRaisesRegex(tool.RefreshError, "predecessor changed"):
            tool.apply_plan(self.cfg, self.report, self.candidate)
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_apply_rejects_lost_objects_before_writes(self):
        old = self.authorization["old"]["proof"]["sync_commit"]
        (self.fixture.official / "objects" / old[:2] / old[2:]).unlink()
        before = self.cfg.read_bytes(), self.report.read_bytes(), self.approval.read_bytes()
        with self.assertRaises(tool.official_freshness.FreshnessError):
            tool.apply_plan(self.cfg, self.report, self.candidate)
        self.assertEqual((self.cfg.read_bytes(), self.report.read_bytes(), self.approval.read_bytes()), before)

    def test_successor_report_cannot_replace_the_pre_apply_predecessor(self):
        self.report.write_text(json.dumps(self.candidate))
        self.approval.write_text(json.dumps({"refresh_plan_sha256": tool.sha256_bytes(self.report.read_bytes())}))
        before = self.cfg.read_bytes()
        with self.assertRaisesRegex(tool.RefreshError, "predecessor changed"):
            tool.apply_plan(self.cfg, self.report, self.candidate)
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_android12_shape_cannot_use_android15_authorization(self):
        altered = copy.deepcopy(self.candidate)
        altered["components"]["KERNELSU_COMMIT"] = altered["components"].pop("kernelsu_next")
        altered["components"]["KERNELSU_BASE_COMMIT"] = altered["components"].pop("kernelsu_base")
        with self.assertRaisesRegex(tool.official_freshness.FreshnessError, "Android15-only"):
            tool.official_freshness.reprove_plan(altered)

    def test_discovery_audits_both_divergent_components_with_real_git(self):
        from contextlib import ExitStack
        from tests.refresh_lifecycle_fixture import source_audit
        workspace = self.root / "discovery-workspace"
        config_path = workspace / ".github/config/android15-6.6.json"
        config_path.parent.mkdir(parents=True)
        values = json.loads((ROOT / ".github/config/android15-6.6.json").read_text())
        for name in ("kernelsu_next", "kernelsu_base"):
            values["dependencies"][name] = self.values["dependencies"][name]
        values["kernelsu_identity"] = self.values["kernelsu_identity"]
        values["kernelsu_official_sync"]["commit"] = self.values["kernelsu_official_sync"]["commit"]
        values["candidate_calibration"] = synthetic_pending_calibration(values)
        config_path.write_text(json.dumps(values))
        for relative in (values["resolved_manifest"]["path"], tool.susfs_patch_contract.CONTRACT_PATH,
                         *(p["path"] for p in tool.SUSFS_PATCH_IDENTITY["patches"])):
            destination = workspace / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((ROOT / relative).read_bytes())
        for source in (self.report, self.approval):
            destination = workspace / "reproducibility" / source.name
            destination.parent.mkdir(exist_ok=True)
            destination.write_bytes(source.read_bytes())
        live = dict(values["dependencies"])
        live.update({name: self.candidate["components"][name]["new"] for name in ("kernelsu_next", "kernelsu_base")})
        def live_ref(url, ref):
            if (url, ref) == (tool.nomount_identity()["repository"], tool.nomount_identity()["source_ref"]):
                return nomount_transition().get("freshness", {}).get("observed_head", tool.nomount_identity()["commit"])
            if url == tool.COMMON_URL:
                return values["selected_head_commit"]
            if url == tool.MANIFEST_URL:
                return values["manifest_head"]
            if url == tool.official_freshness.OFFICIAL:
                return live["kernelsu_base"]
            return live[next(name for name, meta in tool.COMPONENTS.items() if meta["url"] == url and meta["ref"] == ref)]
        real_fetch, real_run = tool.fetch_audit_repository, tool.run
        real_relation = tool.relation_for
        def fetch(repository, url, ref, old, new):
            if url == tool.official_freshness.FORK:
                return real_fetch(repository, str(self.fixture.fork), ref, old, new)
        def run(command, **kwargs):
            if command[:3] == ["git", "-C", str(workspace)]:
                return subprocess.CompletedProcess(command, 0, stdout=(H("e") + "\n").encode(), stderr=b"")
            return real_run([str(self.fixture.fork) if arg == tool.official_freshness.FORK else arg
                             for arg in command], **kwargs)
        def unchanged(repo, old, new, allow):
            if "kernelsu" in str(repo):
                return real_relation(repo, old, new, allow)
            self.assertEqual(old, new)
            self.assertFalse(allow)
            return "unchanged", {"old_tree": old, "new_tree": new, "new_subject": "fixture",
                                 "changed_paths": [], "forward_commit_count": 0, "reverse_commit_count": 0}
        patches = (
            mock.patch.object(tool, "ls_remote", side_effect=live_ref),
            mock.patch.object(tool, "discover_source_head_transition", return_value=None),
            mock.patch.object(tool.nomount_refresh, "discover", return_value=self.candidate["nomount"]),
            mock.patch.object(tool.susfs_patch_contract, "discover", return_value=tool.SUSFS_PATCH_IDENTITY),
            mock.patch.object(tool.susfs_patch_contract, "remote_head", return_value=tool.SUSFS_PATCH_IDENTITY["commit"]),
            mock.patch.object(tool.susfs_patch_contract, "verify_applicability", return_value={"test_only": True}),
            mock.patch.object(tool.refresh_source_contract, "audit", side_effect=source_audit),
            mock.patch.object(tool, "fetch_audit_repository", side_effect=fetch),
            mock.patch.object(tool, "retain_kernel_patches_pin_if_semantically_current", side_effect=lambda repo, url, old, new, ws: old),
            mock.patch.object(tool, "relation_for", side_effect=unchanged),
            mock.patch.object(tool, "remote_tag_identity", side_effect=lambda url, tag:
                (self.fixture.base, self.fixture.base) if tag == "v1.0.0" else
                (self.authorization["new"]["proof"]["sync_commit"],) * 2),
            mock.patch.object(tool, "run", side_effect=run),
        )
        with ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            result = tool.discover(config_path, self.root / "discovery-audit", self.root / "discovered.json")
            if "selected" in self.context:
                report = workspace / "reproducibility" / self.report.name
                self.assertTrue(tool.apply_plan(config_path, report, result))
                retry = tool.discover(config_path, self.root / "unchanged-audit", self.root / "unchanged.json")
                self.assertTrue(all(item["old"] == item["new"] for item in retry["components"].values()))
                self.assertTrue(retry["calibration_required"])
                self.assertEqual(retry[tool.official_freshness.FIELD], result[tool.official_freshness.FIELD])
                stripped = copy.deepcopy(retry)
                del stripped[tool.official_freshness.FIELD]["reviewed_integration"]
                with self.assertRaisesRegex(tool.RefreshError, "persisted KernelSU selected"):
                    tool.apply_plan(config_path, report, stripped)
                self.assertTrue(tool.apply_plan(config_path, report, retry))
                self.assertEqual(tool.calibration_state(json.loads(config_path.read_text())), "pending")
                if getattr(self, "exercise_successors", False):
                    self.check_forward_successors(config_path, report, live, "pending")
                from tests import refresh_lifecycle_fixture as fixture
                (workspace / "build-gki-5.10.sh").write_bytes((ROOT / "build-gki-5.10.sh").read_bytes())
                synthetic = self.root / "synthetic-calibration.json"
                with mock.patch.object(fixture, "ROOT", workspace), \
                        mock.patch.object(fixture, "a15", tool):
                    fixture.calibration("a15", report, synthetic, candidate=H("e"))
                approval = report.with_name(report.stem + "-approval.json")
                calibration = synthetic.read_bytes()
                foreign = json.loads(calibration)
                self.assertEqual(foreign["nomount"], tool.nomount_identity())
                self.assertEqual(foreign["nomount"], tool.committed_nomount())
                foreign["nomount"]["commit"] = "f" * 40
                self.assertNotEqual(foreign["nomount"], tool.nomount_identity())
                synthetic.write_text(json.dumps(foreign))
                with self.assertRaisesRegex(tool.RefreshError, "calibration NoMount source/module identity mismatch"):
                    tool.freeze_calibration(config_path, synthetic, report, approval, H("e"),
                        "999", "1", "fixture", tool.sha256_bytes(report.read_bytes()))
                synthetic.write_bytes(calibration)
                tool.freeze_calibration(config_path, synthetic, report, approval, H("e"),
                    "999", "1", "fixture", tool.sha256_bytes(report.read_bytes()))
                self.assertEqual(tool.calibration_state(json.loads(config_path.read_text())), "frozen")
                if getattr(self, "exercise_successors", False):
                    self.check_forward_successors(config_path, report, live, "frozen")
                frozen = tool.discover(config_path, self.root / "frozen-audit", self.root / "frozen.json")
                self.assertFalse(frozen["changes_detected"])
                self.assertFalse(frozen["calibration_required"])
                before = config_path.read_bytes(), report.read_bytes(), approval.read_bytes()
                self.assertFalse(tool.apply_plan(config_path, report, frozen))
                self.assertEqual((config_path.read_bytes(), report.read_bytes(), approval.read_bytes()), before)
        for name in ("kernelsu_next", "kernelsu_base"):
            self.assertEqual(result["components"][name], self.candidate["components"][name])
        self.assertTrue(result["calibration_required"])
        tool.validate_plan(result, values)


if __name__ == "__main__":
    unittest.main()
