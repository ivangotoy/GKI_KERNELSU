"""Baka Android12 producer lifecycle; synthetic calibration never leaves disk scratch."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _disk_scratch

from tools import refresh_android12_components as r
from tools import bakasu_contract as baka
from tests.refresh_lifecycle_fixture import nomount_transition

ROOT = Path(__file__).resolve().parents[1]
H = lambda c: c * 40


from tests.bakasu_producer_fixture import Android12Fixture


class Android12BakaProducerTests(Android12Fixture, unittest.TestCase):










    def test_selected_source_runtime_wiring(self):
        from tests.bakasu_source_fixture import candidate_source
        from tests.test_selinux_hide_compat import CandidateSelinuxTests
        from tools import bakasu_source, selinux_hide_compat, susfs_patch_contract
        source = candidate_source()
        build = self.root / 'source-fixture'
        checkout = build / 'kernel/BakaSU'
        for name, raw in source['files'].items():
            path = checkout / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(raw)
        proof = bakasu_source.apply(checkout, source=source)
        (build / 'bakasu-source.json').write_text(json.dumps(proof))
        consumer = CandidateSelinuxTests().consumer()
        target = build / 'kernel/common/security/selinux/selinuxfs.c'
        target.parent.mkdir(parents=True)
        target.write_text(consumer)
        def apply_patch(directory, raw, *options):
            # Fixture-only patch transport; the real ABI adapter consumes the postimage.
            (Path(directory) / 'security/selinux/selinuxfs.c').write_text(consumer)
            return subprocess.CompletedProcess([], 0)
        real_output = subprocess.check_output
        def git_output(command, **kwargs):
            return b'fixture' if command[0] == 'git' else real_output(command, **kwargs)
        with mock.patch.object(subprocess, 'check_output', side_effect=git_output), \
                mock.patch.object(susfs_patch_contract, 'isolated_apply', side_effect=apply_patch):
            selinux_hide_compat.integrate_android12(build, H('a'), H('b'), source)
            selinux_hide_compat.integrate_android12(build, H('a'), H('b'), source, verify=True)
            self.assertEqual(baka.load_source_evidence(build, source=source, family='android12'), proof)
            target.write_text(target.read_text() + '/* drift */')
            with self.assertRaises(selinux_hide_compat.CompatibilityError):
                selinux_hide_compat.integrate_android12(build, H('a'), H('b'), source, verify=True)
        path = checkout / 'kernel/feature/selinux_hide.c'
        path.write_text(path.read_text() + '/* drift */')
        with self.assertRaises(ValueError):
            baka.load_source_evidence(build, source=source, family='android12')

    def test_new_root_selected_lifecycle_and_sibling(self):
        from tests.bakasu_source_fixture import candidate_source
        from tools import bakasu_baseline
        self.root_source = candidate_source()
        sibling = self.root / '.github/config/android15-6.6.json'
        from tests.bakasu_producer_fixture import historical_profile
        sibling.write_text(json.dumps(historical_profile()))
        sibling_bytes = sibling.read_bytes()
        plan = self.apply()
        self.assertEqual(plan['root_selection']['component']['relation'], 'forward')
        self.assertEqual(plan['kernelsu']['commit'], self.root_source['identity']['commit'])
        self.assertEqual(r.one_assignment(self.build.read_text(), 'KERNELSU_COMMIT'), plan['kernelsu']['commit'])
        self.assertEqual(baka.workspace_profile(self.root, 'android12')['kernelsu_identity'], plan['kernelsu'])
        self.assertEqual(baka.workspace_profile(self.root, 'android15')['kernelsu_identity'], baka.identity())
        self.assertEqual(sibling.read_bytes(), sibling_bytes)
        with self.assertRaisesRegex(ValueError, 'ordinary build rejects pending'):
            bakasu_baseline.validate_record(self.root, 'android12-5.10', allow_pending=False)
        result = self.calibration(plan)
        bad = json.loads(result.read_text())
        bad['bakasu_source'] = r.source_proof()
        result.write_text(json.dumps(bad))
        before = self.build.read_bytes()
        with self.assertRaises(r.RefreshError): self.freeze(result)
        self.assertEqual(before, self.build.read_bytes())
        self.freeze(self.calibration(plan))
        bakasu_baseline.validate_record(self.root, 'android12-5.10', allow_pending=False)
        from tools import bakasu_handoff
        import zipfile
        handoff = self.root / 'synthetic-parent-plan.zip'
        with zipfile.ZipFile(handoff, 'w') as bundle:
            bundle.writestr('refresh-plan.json', self.plan_path.read_bytes())
        bakasu_handoff.verify(self.root, 'android12-5.10', handoff,
            r.sha256_bytes(self.plan_path.read_bytes()), plan['base_repository_commit'], True, True)
        approval = json.loads(self.approval.read_text())
        self.assertEqual(approval['kernelsu'], plan['kernelsu'])
        bad_plan = copy.deepcopy(plan)
        bad_plan['root_selection']['source']['files']['kernel/Kbuild'] += '\n'
        self.plan_path.write_text(json.dumps(bad_plan))
        with self.assertRaises(ValueError): baka.workspace_profile(self.root, 'android12')
        self.assertEqual(baka.workspace_profile(self.root, 'android15')['kernelsu_identity'], baka.identity())

    def test_discover_apply_freeze_rebound_and_no_base_pin(self):
        self.assertNotIn("KERNELSU_BASE_COMMIT", self.text)
        plan = self.apply()
        self.assertEqual(plan["components"]["KERNELSU_COMMIT"], plan["root_selection"]["component"])
        self.assertEqual(plan["kernelsu"]["version"], 35224)
        self.assertEqual(plan["selected_source"]["selected_head_commit"], self.head)
        self.assertFalse(any("Baka" in url or "Next" in url for url, _ in self.queries))
        result = self.calibration(plan)
        self.freeze(result)
        text = self.build.read_text()
        r.validate_plan(plan, text, expected_component_pins="new")
        approval = json.loads(self.approval.read_text())
        r.validate_refresh_approval_evidence(approval, plan, plan_path=self.plan_path,
            build_text=text, pending_approval=r.pending_refresh_approval(plan))
        r.validate_calibration_binding(approval, text, r.calibration_bindings(self.validator.read_text()))
        self.assertFalse(r.calibration_is_stale(text))
        self.text = text
        self.component = r.one_assignment(text, "ANYKERNEL_COMMIT")
        noop = self.discover("noop-audit")
        self.assertFalse(noop["changes_detected"])
        self.assertFalse(noop["calibration_required"])
        before = self.build.read_bytes()
        self.assertFalse(r.apply_plan(self.build, self.validator, self.plan_path, self.approval, noop))
        self.assertEqual(before, self.build.read_bytes())

    def test_run843_config_correction_requires_normal_recalibration(self):
        # Even a valid historical binding cannot calibrate the new requests.
        old_text = r.replace_assignment(self.text, "CONFIG_HASH_CALIBRATION_SOURCE",
            r.one_assignment(self.text, "CONFIG_HASH_CALIBRATION_SOURCE"),
            "forgejo-refresh-run-843-commit-bd08111c63e930455582f82823a980fc7eab6571")
        with mock.patch.object(r, "validate_calibration_binding"):
            self.assertTrue(r.calibration_is_stale(old_text))
        initial = self.apply()
        self.freeze(self.calibration(initial))
        self.text = self.build.read_text()
        self.head = r.one_assignment(self.text, "SELECTED_HEAD_COMMIT")
        self.component = r.one_assignment(self.text, "ANYKERNEL_COMMIT")
        # Re-enter the supported stale transition without source/addon drift.
        with mock.patch.object(r, "calibration_is_stale", return_value=True):
            plan = self.discover("config-recalibration-audit")
            self.assertNotIn("source_transition", plan)
            self.assertTrue(all(item["old"] == item["new"]
                                for item in plan["components"].values()))
            self.assertTrue(plan["calibration_required"])
            self.assertTrue(r.apply_plan(self.build, self.validator,
                                        self.plan_path, self.approval, plan))
        pending = self.build.read_text()
        self.assertTrue(r.calibration_is_pending(pending))
        for name in ("EXPECTED_NORMAL_IMAGE_SHA256", "EXPECTED_NORMALIZED_CONFIG_SHA256"):
            self.assertEqual(r.one_assignment(pending, name), "0" * 64)
        self.freeze(self.calibration(plan))
        self.assertFalse(r.calibration_is_stale(self.build.read_text()))

    def test_pending_no_change_rebind(self):
        first = self.apply()
        self.text = self.build.read_text()
        self.component = r.one_assignment(self.text, "ANYKERNEL_COMMIT")
        self.base = H("9")
        second = self.discover("rebind-audit")
        self.assertEqual(second["base_repository_commit"], self.base)
        self.assertNotEqual(first["base_repository_commit"], second["base_repository_commit"])
        self.assertNotIn("source_transition", second)
        self.assertTrue(second["calibration_required"])
        self.assertTrue(r.apply_plan(self.build, self.validator, self.plan_path, self.approval, second))
        self.assertNotEqual(first, second)
        approval = json.loads(self.approval.read_text())
        r.validate_refresh_approval_evidence(approval, second, plan_path=self.plan_path,
            build_text=self.build.read_text(), pending_approval=r.pending_refresh_approval(second))
        self.freeze(self.calibration(second))

    def test_reject_wrong_plan_root_family_hash_base_and_policy(self):
        plan = self.discover()
        mutations = [lambda p: p.update(family="android15-6.6"),
                     lambda p: p.update(root_implementation="next"),
                     lambda p: p["components"]["KERNELSU_COMMIT"].update(new=H("b")),
                     lambda p: p["kernelsu"].update(version=35225),
                     lambda p: p.update(bakasu_source={}),
                     lambda p: p.update(calibration_required=False),
                     lambda p: p.update(kernelsu_official_sync={}),
                     lambda p: p["source_transition"]["target_boundary"].update(android_version="android15")]
        for mutate in mutations:
            bad = copy.deepcopy(plan); mutate(bad)
            with self.assertRaises((ValueError, RuntimeError)):
                r.validate_plan(bad, self.text)
        with self.assertRaises(r.RefreshError): r.load_bound_plan(self.output, "0"*64)
        with self.assertRaises(r.RefreshError): r.validate_plan_repository_commit(plan, H("b"))
        r.validate_plan_repository_commit(plan, H("a"))

    def test_calibration_and_approval_tampering_never_writes(self):
        plan = self.apply()
        result = self.calibration(plan)
        original = json.loads(result.read_text())
        before = (self.build.read_bytes(), self.validator.read_bytes(), self.approval.read_bytes())
        mutations = [lambda p: p.update(family="android15-6.6"),
                     lambda p: p.update(kind="android15-6.6-calibration"),
                     lambda p: p.update(root_implementation="next"),
                     lambda p: p.update(bakasu_source={}),
                     lambda p: p.update(refresh_plan_sha256="0"*64),
                     lambda p: p.update(base_repository_commit=H("f")),
                     lambda p: p["kernelsu"].update(commit=H("d")),
                     lambda p: p["root_pin_integrity"].update(phases=["pre_build"]),
                     lambda p: p["hashes"].update(normal_image_sha256="0"*64)]
        for mutate in mutations:
            bad = copy.deepcopy(original); mutate(bad); result.write_text(json.dumps(bad))
            with self.assertRaises((ValueError, RuntimeError)): self.freeze(result)
            self.assertEqual(before, (self.build.read_bytes(), self.validator.read_bytes(), self.approval.read_bytes()))
        result.write_text(json.dumps(original))
        with self.assertRaises(r.RefreshError): self.freeze(result, "0"*64)
        self.freeze(result)
        approval = json.loads(self.approval.read_text())
        for key, value in (("family", "android15-6.6"), ("candidate_parent_commit", H("d")),
                           ("refresh_plan_sha256", "0"*64), ("kernelsu", {})):
            bad = copy.deepcopy(approval); bad[key] = value
            with self.assertRaises(r.RefreshError):
                r.validate_refresh_approval_evidence(bad, plan, plan_path=self.plan_path,
                    build_text=self.build.read_text(), pending_approval=r.pending_refresh_approval(plan))

    def test_root_drift_and_family_independent_phase_profile(self):
        original = self.blob
        def corrupt(*args):
            raw, proof = original(*args)
            return raw+b"\n", {"sha256": r.sha256_bytes(raw+b"\n")}
        self.patch(r.refresh_source_contract, "blob", corrupt)
        with self.assertRaises((ValueError, RuntimeError)): self.discover()
        profile = baka.workspace_profile(self.root, "android12")
        phase_path = self.root / "phases.json"
        for phase in ("pre_build", "post_compile", "pre_package"):
            baka.record_phase(phase_path, phase, profile)
        baka.validate_phases(json.loads(phase_path.read_text()), profile)

    def test_old_evidence_is_migration_pending(self):
        from tools import bakasu_baseline
        text = self.text
        for field in ('EXPECTED_NORMAL_IMAGE_SHA256', 'EXPECTED_NORMALIZED_CONFIG_SHA256'):
            text = r.replace_assignment(text, field, r.one_assignment(text, field), '0'*64)
        text = r.replace_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE',
            r.one_assignment(text, 'CONFIG_HASH_CALIBRATION_SOURCE'),
            r.pending_calibration_source(text))
        self.build.write_text(text)
        old = bakasu_baseline.migration_record(self.root, 'android12-5.10')
        self.assertTrue(r.calibration_is_pending(text))
        with self.assertRaises(r.RefreshError): r.validate_plan(old, text)
        self.assertEqual(r.one_assignment(text, 'EXPECTED_NORMAL_IMAGE_SHA256'), '0'*64)


    pass

    def test_cli_rejects_wrong_apply_hash_and_base_before_writing(self):
        plan = self.discover()
        before = self.build.read_bytes()
        digest = r.sha256_bytes(self.output.read_bytes())
        for expected in ("0"*64, digest):
            if expected == digest:
                plan["base_repository_commit"] = H("b")
                self.output.write_text(json.dumps(plan))
                expected = r.sha256_bytes(self.output.read_bytes())
            with mock.patch("sys.argv", ["refresh", "--root", str(self.root), "apply",
                    "--plan", str(self.output), "--expected-plan-sha256", expected]):
                self.assertEqual(r.main(), 1)
            self.assertEqual(self.build.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
