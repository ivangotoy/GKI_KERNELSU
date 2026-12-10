#!/usr/bin/env python3
"""Behavioral contract tests for the shared pinned NoMount integration."""

import copy
import hashlib
import stat
import warnings
from unittest import mock
import importlib.util
import json
import os
import pathlib
import re
import shutil
import tempfile
import unittest
import zipfile


try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRATCH = pathlib.Path(
    os.environ.get(
        "GKI_TEST_TMPDIR", "/home/public-builder/.cache/codex-work/gki-nomount/tests"
    )
)
CONTRACT = ROOT / ".github/config/nomount.json"
TOOL = ROOT / "tools/nomount_contract.py"
BUILD_12 = ROOT / "build-gki-5.10.sh"
BUILD_15 = ROOT / "build-gki-6.6.sh"
INVENTORY = ROOT / "tools/compiled-config-inventory.py"
REFRESH_12 = ROOT / "tools/refresh_android12_components.py"
REFRESH_15 = ROOT / "tools/refresh_android15_6_6_components.py"
WORKFLOW_12 = ROOT / ".forgejo/workflows/build-gki.yml"
WORKFLOW_15 = ROOT / ".forgejo/workflows/build-gki-6.6.yml"
ZERO_SHA256 = "0" * 64
HISTORICAL_ANDROID12_CALIBRATION_SOURCE = (
    r"\Aclean-ccache-calibration-commit-[0-9a-f]{40}-refresh-run-[0-9]+\Z"
)
FROZEN_ANDROID12_APPROVAL_FIELDS = {
    "schema_version",
    "approving_actor",
    "forgejo_run_attempt",
    "forgejo_run_id",
    "candidate_parent_commit",
    "candidate_repository_commit",
    "refresh_plan_sha256",
    "calibration_sha256",
    "selected_source",
    "resolved_manifest",
}
FROZEN_ANDROID15_APPROVAL_FIELDS = {
    "schema_version",
    "approving_actor",
    "forgejo_run_id",
    "forgejo_run_attempt",
    "candidate_repository_commit",
    "refresh_plan_sha256",
    "calibration_sha256",
    "selected_source",
}
HISTORICAL_ANDROID15_CALIBRATION = {
    "expected_compiled_config_sha256": "836005683a91a76334d35cc15de6052efa15f7f661a7f07b431633be7b3b6dd1",
    "observed_normal_image_sha256": "be81f1c65e84deb47005e2ddb8e79bbabbeac108c82c0b06832ae4fde6305283",
    "source": "forgejo-run-579-commit-7c41d4ecbc593b29f486e780fcbd8aa171e21cd1",
}

HISTORICAL_IDENTITY = {
    "repository": "https://github.com/maxsteeel/nomount.git",
    "source_ref": "refs/heads/dev",
    "commit": "f7f7caaf814b3aa35bedd0bd2166c7b838f40763",
    "kernel_source_tree": "15981d75406f840d408bad5edfcd2b2352e91929",
    "module_asset_path": "resources/nomount/NoMount-v2.0.0-dev-f7f7caa-411.zip",
    "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/34186834674/NoMount-v2.0.0-dev-f7f7caa-411.zip",
    "module_asset_sha256": "9dab72bb9240bddd0b561e1e4e08c0983180c86f543a04cb373dd51e6ba24c85",
    "module_asset_size": 245686,
    "module_artifact_name": "NoMount-v2.0.0-dev-f7f7caa-411",
    "module_properties": {
        "id": "nomount",
        "metamodule": "true",
        "version": "v2.0.0 (411-f7f7caa-dev)",
        "versionCode": "411"
    },
    "module_build": {
        "run_id": 34186834674,
        "artifact_id": 10040822242,
        "run_url": "https://github.com/maxsteeel/nomount/actions/runs/34186834674",
        "head_sha": "f7f7caaf814b3aa35bedd0bd2166c7b838f40763",
        "head_branch": "dev",
        "conclusion": "success"
    }
}


def load_tool():
    from tools import nomount_contract
    return nomount_contract


def load_refresh12_tool():
    from tools import refresh_android12_components
    return refresh_android12_components


def load_refresh15_tool():
    from tools import refresh_android15_6_6_components
    return refresh_android15_6_6_components


def write_module_zip(path: pathlib.Path, module_prop: str, names=()):
    entries = {
        "module.prop": module_prop.encode(),
        "bin/nm-arm64": b"userspace",
        "lkm/nomount-android12-5.10.ko": b"android12",
        "lkm/nomount-android15-6.6.ko": b"android15",
    }
    entries.update({name: b"entry" for name in names})
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)


class NoMountContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        SCRATCH.mkdir(parents=True, exist_ok=True)

    def test_one_shared_exact_snapshot_identity_rejects_floats_and_mismatches(self):
        self.assertTrue(CONTRACT.is_file(), "shared NoMount contract is missing")
        data = json.loads(CONTRACT.read_text())
        self.assertEqual(load_tool().LEGACY_CONTRACT, {"schema_version": 2, **HISTORICAL_IDENTITY})
        tool = load_tool()
        self.assertEqual(tool.load_contract(CONTRACT), data)
        for index, refresh_path in enumerate((
            ROOT / "tools/refresh_android12_components.py",
            ROOT / "tools/refresh_android15_6_6_components.py",
        )):
            spec = importlib.util.spec_from_file_location(
                f"nomount_refresh_contract_{index}", refresh_path
            )
            self.assertIsNotNone(spec)
            self.assertIsNotNone(spec.loader)
            refresh = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(refresh)
            self.assertEqual(refresh.nomount_identity(), data)

        for key, bad in (
            ("source_ref", "refs/heads/main"),
            ("module_asset_path", "../escape.zip"),
            ("commit", "dev"),
            ("module_asset_url", "https://github.com/maxsteeel/nomount/releases/latest/download/NoMount.zip"),
            ("module_asset_sha256", "f" * 64),
        ):
            changed = dict(data)
            changed[key] = bad
            with self.subTest(key=key), tempfile.TemporaryDirectory(dir=SCRATCH) as directory:
                candidate = pathlib.Path(directory) / "contract.json"
                candidate.write_text(json.dumps(changed))
                with self.assertRaises(tool.ContractError):
                    tool.load_contract(candidate)

    def test_rejects_wrong_version_code_and_noncanonical_zip_paths(self):
        tool = load_tool()
        props = {**tool.load_contract(CONTRACT)["module_properties"], "versionCode": "0"}
        prop = "\n".join(f"{k}={v}" for k, v in props.items()) + "\n"
        with tempfile.TemporaryDirectory(dir=SCRATCH) as directory:
            archive = pathlib.Path(directory) / "module.zip"
            write_module_zip(archive, prop)
            with self.assertRaises(tool.ContractError):
                tool.validate_module_structure(archive)
            for name in ("bin//alias", "bin/./alias", "C:/escape"):
                write_module_zip(archive, prop, (name,))
                with self.subTest(name=name), self.assertRaises(tool.ContractError):
                    tool.validate_module_structure(archive)

    def test_previous_android12_calibration_requires_refresh(self):
        tool = load_refresh12_tool()
        text = BUILD_12.read_text()
        text = tool.replace_assignment(
            text, "CONFIG_HASH_CALIBRATION_SOURCE",
            tool.one_assignment(text, "CONFIG_HASH_CALIBRATION_SOURCE"),
            "forgejo-refresh-run-635-commit-bfdcb68d2852fd5158334692314684cd8f8c35ed",
        )
        self.assertTrue(tool.calibration_is_stale(text))
        text = text.replace("forgejo-refresh-run-635-", "forgejo-refresh-run-900-")
        # A matching pair alone is not evidence of a known modern calibration.
        self.assertEqual(tool.calibration_is_stale(text, nomount_approval={"nomount": tool.nomount_identity()}),
                         tool.nomount_identity()["schema_version"] == 3)
        if tool.nomount_identity()["schema_version"] == 3:
            self.assertTrue(tool.calibration_is_stale(text, nomount_approval={}))

    def test_pending_label_binds_entire_nomount_contract(self):
        tool = load_tool()
        identity = dict(tool.load_contract(CONTRACT))
        first = tool.pending_identity_label(identity)
        identity["module_asset_sha256"] = "f" * 64
        self.assertNotEqual(first, tool.pending_identity_label(identity))

    def test_contract_schema_and_provenance_binding_are_strict(self):
        tool = load_tool()
        with tempfile.TemporaryDirectory(dir=SCRATCH) as directory:
            path = pathlib.Path(directory) / "contract.json"
            for key, value in (("schema_version", float(tool.load_contract(CONTRACT)["schema_version"])), ("module_asset_size", float(tool.load_contract(CONTRACT)["module_asset_size"])),
                               ("module_build", {**tool.load_contract(CONTRACT)["module_build"], "artifact_id": 0}),
                               ("module_properties", {**tool.load_contract(CONTRACT)["module_properties"], "versionCode": "0"}),
                               ("unexpected", "field")):
                path.write_text(json.dumps({**tool.load_contract(CONTRACT), key: value}))
                with self.subTest(key=key), self.assertRaises(tool.ContractError):
                    tool.load_contract(path)
            path.write_text(CONTRACT.read_text().replace('{', '{"schema_version": 0,', 1))
            with self.assertRaises(tool.ContractError):
                tool.load_contract(path)

    def test_zip_rejects_crc_special_duplicate_and_missing_entries(self):
        tool = load_tool()
        prop = "\n".join(f"{k}={v}" for k, v in tool.load_contract(CONTRACT)["module_properties"].items())
        with tempfile.TemporaryDirectory(dir=SCRATCH) as directory:
            path = pathlib.Path(directory) / "module.zip"
            for file_type in (stat.S_IFLNK, stat.S_IFIFO, stat.S_IFCHR, stat.S_IFDIR):
                write_module_zip(path, prop)
                with zipfile.ZipFile(path, "a") as archive:
                    entry = zipfile.ZipInfo("special")
                    entry.external_attr = (file_type | 0o777) << 16
                    archive.writestr(entry, "target")
                with self.subTest(file_type=file_type), self.assertRaises(tool.ContractError):
                    tool.validate_module_structure(path)
            write_module_zip(path, prop)
            with zipfile.ZipFile(path, "a") as archive:
                archive.writestr("bin//nm-arm64", "alias")
            with self.assertRaises(tool.ContractError):
                tool.validate_module_structure(path)
            write_module_zip(path, prop)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                with zipfile.ZipFile(path, "a") as archive:
                    archive.writestr("module.prop", prop)
            with self.assertRaises(tool.ContractError):
                tool.validate_module_structure(path)
            write_module_zip(path, prop)
            raw = bytearray(path.read_bytes())
            raw[raw.index(b"PK\x01\x02") + 8] |= 1
            path.write_bytes(raw)
            with self.assertRaises(tool.ContractError):
                tool.validate_module_structure(path)
            write_module_zip(path, prop)
            raw = bytearray(path.read_bytes())
            # Corrupt the CRC in the first central directory header.
            offset = raw.index(b"PK\x01\x02") + 16
            raw[offset] ^= 1
            path.write_bytes(raw)
            with self.assertRaises(tool.ContractError):
                tool.validate_module_structure(path)
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("module.prop", prop)
            with self.assertRaises(tool.ContractError):
                tool.validate_module_structure(path)

    def test_source_cleanliness_includes_ignored_files_and_index_flags(self):
        tool = load_tool()
        for dirty, flags in (("!! kernel/src/ignored.c\n", "H kernel/src/Makefile\n"),
                             ("", "h kernel/src/Makefile\n"), ("", "S kernel/src/Makefile\n")):
            with mock.patch.object(tool.subprocess, "check_output", side_effect=[
                tool.load_contract(CONTRACT)["commit"], tool.load_contract(CONTRACT)["kernel_source_tree"], dirty, flags,
            ]) as command:
                with self.assertRaises(tool.ContractError):
                    tool.source_git_identity(ROOT)
                self.assertIn("--ignored=matching", command.call_args_list[2].args[0])

    def test_both_builds_fetch_and_verify_the_same_exact_source_and_wiring(self):
        for script in (BUILD_12, BUILD_15):
            text = script.read_text()
            with self.subTest(script=script.name):
                self.assertIn("nomount.json", text)
                self.assertIn("nomount_contract.py", text)
                self.assertIn("setup_nomount", text)
                self.assertIn("verify-source", text)
                self.assertIn("CONFIG_NOMOUNT", text)
                self.assertIn('obj-$(CONFIG_NOMOUNT) += nomount/', text)
                self.assertIn('source "fs/nomount/Kconfig"', text)
                self.assertNotIn("nomount/releases/latest", text.lower())
                self.assertNotIn("nomount dev", text.lower())
                self.assertNotIn("nomount master", text.lower())

    def test_source_verifier_requires_exact_checkout_tree_symlink_and_unique_wiring(self):
        tool = load_tool()
        contract = tool.load_contract(CONTRACT)
        with tempfile.TemporaryDirectory(dir=SCRATCH) as directory:
            root = pathlib.Path(directory)
            repository = root / "NoMount"
            source = repository / "kernel/src"
            fs = root / "common/fs"
            source.mkdir(parents=True)
            fs.mkdir(parents=True)
            (source / "Makefile").write_text("# Makefile for NoMount\n")
            (source / "Kconfig").write_text("config NOMOUNT\n")
            (fs / "nomount").symlink_to(source)
            (fs / "Makefile").write_text("obj-$(CONFIG_NOMOUNT) += nomount/\n")
            (fs / "Kconfig").write_text('source "fs/nomount/Kconfig"\n')

            def identity(_repository):
                return contract["commit"], contract["kernel_source_tree"]

            with mock.patch.object(tool, "source_git_identity", side_effect=identity):
                tool.verify_source(contract, repository, fs.parent)
            for head, tree in (("f" * 40, contract["kernel_source_tree"]),
                               (contract["commit"], "f" * 40)):
                with mock.patch.object(tool, "source_git_identity", return_value=(head, tree)):
                    with self.assertRaises(tool.ContractError):
                        tool.verify_source(contract, repository, fs.parent)

            failures = (
                lambda: (fs / "nomount").unlink(),
                lambda: (fs / "Makefile").write_text(""),
                lambda: (fs / "Kconfig").write_text(""),
                lambda: (fs / "Makefile").write_text("obj-$(CONFIG_NOMOUNT) += nomount/\n" * 2),
            )
            for mutate in failures:
                shutil.rmtree(root)
                source.mkdir(parents=True)
                fs.mkdir(parents=True)
                (source / "Makefile").write_text("# Makefile for NoMount\n")
                (source / "Kconfig").write_text("config NOMOUNT\n")
                (fs / "nomount").symlink_to(source)
                (fs / "Makefile").write_text("obj-$(CONFIG_NOMOUNT) += nomount/\n")
                (fs / "Kconfig").write_text('source "fs/nomount/Kconfig"\n')
                mutate()
                with self.assertRaises(tool.ContractError):
                    tool.verify_source(contract, repository, fs.parent)

    def test_requested_and_compiled_config_follow_family_policy(self):
        inventory = INVENTORY.read_text()
        self.assertIn('"CONFIG_NOMOUNT"', inventory)
        self.assertIn("nomount_identity", inventory)
        self.assertIn("nomount.json", inventory)
        for script in (BUILD_12, BUILD_15):
            text = script.read_text()
            with self.subTest(script=script.name):
                if script == BUILD_12:
                    self.assertIn("CONFIG_NOMOUNT=y", text)
                self.assertIn("CONFIG_NOMOUNT", text)
        self.assertIn("assert_config_enabled \"$config_file\" CONFIG_NOMOUNT", BUILD_12.read_text())
        self.assertIn('"CONFIG_NOMOUNT=y",', BUILD_15.read_text())
        self.assertIn("set_config CONFIG_NOMOUNT y", BUILD_15.read_text())

    def test_disabled_nomount_requires_explicit_compiled_n(self):
        tool = load_tool()
        tool.verify_compiled_config({"CONFIG_NOMOUNT": "n"}, "n")
        for value in ("y", "m", None):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                tool.verify_compiled_config({"CONFIG_NOMOUNT": value} if value else {}, "n")

    def test_inventory_rejects_missing_or_modular_nomount_compiled_config(self):
        tool = load_tool()
        for value in (None, "m", "n"):
            symbols = {"CONFIG_NOMOUNT": value} if value is not None else {}
            with self.subTest(value=value), self.assertRaises(SystemExit):
                tool.verify_compiled_config(symbols)
        tool.verify_compiled_config({"CONFIG_NOMOUNT": "y"})

    def test_provenance_and_compiled_inventory_bind_source_and_module_release(self):
        for script in (BUILD_12, BUILD_15):
            text = script.read_text()
            with self.subTest(script=script.name):
                self.assertIn('"nomount":', text)
                self.assertIn("module_asset_sha256", text)
                self.assertIn("kernel_source_tree", text)
                self.assertTrue(
                    "nomount_identity" in text or "compiled_config_inventory" in text
                )

    def test_module_archive_validation_is_crc_safe_path_and_metamodule_fail_closed(self):
        tool = load_tool()
        properties = tool.load_contract(CONTRACT)["module_properties"]
        good_prop = "\n".join(f"{k}={v}" for k, v in properties.items()) + "\n"
        with tempfile.TemporaryDirectory(dir=SCRATCH) as directory:
            root = pathlib.Path(directory)
            good = root / "good.zip"
            write_module_zip(good, good_prop)
            tool.validate_module_structure(good)

            cases = {
                "unsafe": (good_prop, ("../escape",)),
                "not-meta": (good_prop.replace("metamodule=true", "metamodule=false"), ()),
                "wrong-version": (good_prop.replace(f"version={properties['version']}\n", f"version={properties['version']}-wrong\n"), ()),
                "nested": (good_prop, ("NoMount-v2.0.0-release.zip",)),
            }
            for name, (prop, entries) in cases.items():
                archive = root / f"{name}.zip"
                write_module_zip(archive, prop, entries)
                with self.subTest(name=name), self.assertRaises(tool.ContractError):
                    tool.validate_module_structure(archive)

    def test_compiled_config_calibrations_are_pending_after_nomount_change(self):
        build12 = BUILD_12.read_text()
        self.assertIn(
            f'readonly CALIBRATION_SHA256="{ZERO_SHA256}"', build12
        )
        refresh12 = load_refresh12_tool()
        expected12 = {
            name: refresh12.one_assignment(build12, name)
            for name in (
                "EXPECTED_NORMAL_IMAGE_SHA256",
                "EXPECTED_NORMALIZED_CONFIG_SHA256",
            )
        }
        plan_path12 = ROOT / "reproducibility/latest-component-refresh.json"
        plan12 = json.loads(plan_path12.read_text())
        current_pending12 = refresh12.calibration_is_pending(build12)
        historical_pending12 = (
            refresh12.calibration_is_stale(build12)
            and refresh12.pending_calibration_matches_plan(build12, plan12)
        )
        if current_pending12 or historical_pending12:
            self.assertEqual(set(expected12.values()), {ZERO_SHA256})
            if plan12.get("kind") == "bakasu-migration-pending":
                from tools import bakasu_baseline
                bakasu_baseline.validate_record(ROOT, "android12-5.10", allow_pending=True)
            elif current_pending12:
                self.assertEqual(
                    refresh12.one_assignment(build12, "CONFIG_HASH_CALIBRATION_SOURCE"),
                    refresh12.pending_calibration_source(build12),
                )
            else:
                refresh12.validate_refresh_approval_evidence(
                    json.loads((ROOT / "reproducibility/latest-component-refresh-approval.json").read_text()),
                    plan12, plan_path=plan_path12, build_text=build12,
                    pending_approval=refresh12.pending_refresh_approval(plan12),
                )
        else:
            for value in expected12.values():
                self.assertRegex(value, r"\A[0-9a-f]{64}\Z")
                self.assertNotEqual(value, ZERO_SHA256)
            source = refresh12.one_assignment(
                build12, "CONFIG_HASH_CALIBRATION_SOURCE"
            )
            approval = None
            if not re.fullmatch(
                HISTORICAL_ANDROID12_CALIBRATION_SOURCE, source
            ):
                approval = json.loads(
                    (
                        ROOT
                        / "reproducibility/latest-component-refresh-approval.json"
                    ).read_text()
                )
            self.assert_android12_frozen_calibration_source(source, approval)

        target15 = json.loads(
            (ROOT / ".github/config/android15-6.6.json").read_text()
        )
        refresh15 = load_refresh15_tool()
        calibration = target15["candidate_calibration"]
        state = refresh15.calibration_state(target15)
        if state == "pending":
            self.assertEqual(calibration, refresh15.pending_calibration())
        elif state == "stale":
            plan_path = ROOT / "reproducibility/android15-6.6-component-refresh.json"
            own_plan = json.loads(plan_path.read_text())
            pair = refresh15.reviewed_nomount(own_plan)
            refresh15.committed_component_contract(own_plan, target15)
            retained_target = copy.deepcopy(target15)
            # Validate the complete request/evidence tuple before removing the
            # lifecycle marker to check the independently retained calibration.
            request = retained_target["candidate_calibration"].get("recalibration_request")
            if request is not None:
                self.assertEqual(refresh15.calibration_state(retained_target, pair), "stale")
                retained_target["candidate_calibration"].pop("recalibration_request")
            else:
                self.assertNotEqual(pair, refresh15.nomount_identity())
            retained_state = refresh15.calibration_state(retained_target, pair)
            if retained_state == "pending":
                self.assertEqual(retained_target["candidate_calibration"]["source"],
                                 refresh15.pending_calibration_source(retained_target, pair))
            else:
                self.assertEqual(retained_state, "frozen")
                approval = json.loads(
                    (ROOT / "reproducibility/android15-6.6-component-refresh-approval.json").read_text()
                )
                self.assert_android15_frozen_calibration(retained_target, approval, pair=pair)
        else:
            self.assertEqual(state, "frozen")
            approval = None
            if calibration != HISTORICAL_ANDROID15_CALIBRATION:
                approval = json.loads(
                    (
                        ROOT
                        / "reproducibility/android15-6.6-component-refresh-approval.json"
                    ).read_text()
                )
            self.assert_android15_frozen_calibration(target15, approval)

    def test_android15_baka_calibration_lifecycle_is_fail_closed(self):
        refresh = load_refresh15_tool()
        target = json.loads((ROOT / ".github/config/android15-6.6.json").read_text())
        pair = refresh.nomount_identity()
        epoch = refresh.refresh_source_contract.gki.wild_build_epoch(target)
        # Synthetic calibration is test evidence only; ownership is explicit.
        target["candidate_calibration"] = {
            "status": "frozen",
            "expected_compiled_config_sha256": "a" * 64,
            "observed_normal_image_sha256": "b" * 64,
            "source": "forgejo-refresh-run-709-commit-5b767a9c58d19c2ddaaad4e6734bc4c83d006c10",
            "build_epoch": epoch,
        }
        original = copy.deepcopy(target)
        self.assertEqual(refresh.calibration_state(target, pair, current_epoch=epoch), "frozen")
        self.assertEqual(refresh.calibration_state(target, pair, current_epoch=epoch + 1), "stale")
        self.assertEqual(target, original)
        for field, value in (
            ("status", "pending"),
            ("expected_compiled_config_sha256", ZERO_SHA256),
            ("observed_normal_image_sha256", ZERO_SHA256),
            ("source", refresh.pending_calibration_source(target, pair)),
            ("build_epoch", True),
            ("build_epoch", 0),
            ("recalibration_request", "android15-6.6-wild-default-identity-v1"),
        ):
            broken = copy.deepcopy(target)
            broken["candidate_calibration"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(refresh.RefreshError):
                refresh.calibration_state(broken, pair, current_epoch=epoch)
        target["candidate_calibration"] = refresh.pending_calibration()
        self.assertEqual(refresh.calibration_state(target, pair), "pending")
        target["candidate_calibration"]["build_epoch"] = epoch
        with self.assertRaises(refresh.RefreshError):
            refresh.calibration_state(target, pair)

    def assert_android12_frozen_calibration_source(self, source, approval, *, workspace=None):
        if re.fullmatch(HISTORICAL_ANDROID12_CALIBRATION_SOURCE, source):
            return
        if approval.get("status") == "calibration-carried-forward-unconsumed-kernel-patches":
            refresh12 = load_refresh12_tool()
            plan_path = ROOT / "reproducibility/latest-component-refresh.json"
            plan = json.loads(plan_path.read_text())
            self.assertEqual(source, approval.get("calibration_source"))
            refresh12.validate_refresh_approval_evidence(
                approval, plan, plan_path=plan_path, build_text=BUILD_12.read_text(),
                pending_approval=refresh12.pending_refresh_approval(plan),
            )
            return
        root_fields = set()
        if approval.get('root_implementation') == 'bakasu':
            # Validate the selected plan/source and build pin independently
            # of the approval being checked.
            refresh12 = load_refresh12_tool()
            binding = (refresh12.active_root_binding() if workspace is None else
                       refresh12.root_binding(
                           refresh12.bakasu_contract.active_selection(workspace, 'android12')))
            root_fields = set(binding)
            self.assertEqual({key: approval[key] for key in binding}, binding)
        self.assertEqual(
            set(approval),
            FROZEN_ANDROID12_APPROVAL_FIELDS | ({"nomount"} if "nomount" in approval else set()) | root_fields,
        )
        if "nomount" in approval:
            load_tool().validate_contract(approval["nomount"])
        forgejo_run_id = approval.get("forgejo_run_id")
        candidate_commit = approval.get("candidate_repository_commit")
        self.assertIs(type(forgejo_run_id), int)
        self.assertGreater(forgejo_run_id, 0)
        self.assertIsInstance(candidate_commit, str)
        self.assertRegex(candidate_commit, r"\A[0-9a-f]{40}\Z")
        self.assertEqual(
            source,
            f"forgejo-refresh-run-{forgejo_run_id}-commit-{candidate_commit}",
        )

    def assert_android15_frozen_calibration(self, target, approval, *, pair=None):
        calibration = target.get("candidate_calibration")
        self.assertIsInstance(calibration, dict)
        if calibration == HISTORICAL_ANDROID15_CALIBRATION:
            return

        # Production freeze retains the validated build epoch; historical
        # approvals legitimately predate that field.
        if "build_epoch" in calibration:
            refresh = load_refresh15_tool()
            try:
                self.assertEqual(refresh.calibration_state(
                    target, refresh.nomount_identity() if pair is None else pair), "frozen")
            except refresh.RefreshError as error:
                self.fail(str(error))
        self.assertEqual(set(calibration), {
            "expected_compiled_config_sha256",
            "observed_normal_image_sha256",
            "source",
        } | ({"build_epoch"} if "build_epoch" in calibration else set())
          | ({"status"} if target.get('root_implementation') == 'bakasu' else set()))
        for field in (
            "expected_compiled_config_sha256",
            "observed_normal_image_sha256",
        ):
            value = calibration.get(field)
            self.assertIsInstance(value, str)
            self.assertRegex(value, r"\A[0-9a-f]{64}\Z")
            self.assertNotEqual(value, ZERO_SHA256)

        self.assertIsInstance(approval, dict)
        expected_fields = FROZEN_ANDROID15_APPROVAL_FIELDS | ({"nomount"} if "nomount" in approval else set())
        self.assertEqual(set(approval), expected_fields)
        if "nomount" in approval:
            self.assertEqual(approval["nomount"], load_tool().load_contract(CONTRACT) if pair is None else pair)
        self.assertEqual(approval.get("schema_version"), 1)
        approving_actor = approval.get("approving_actor")
        forgejo_run_id = approval.get("forgejo_run_id")
        forgejo_run_attempt = approval.get("forgejo_run_attempt")
        candidate_commit = approval.get("candidate_repository_commit")
        self.assertIsInstance(approving_actor, str)
        self.assertRegex(approving_actor, r"\A[A-Za-z0-9_.-]{1,64}\Z")
        self.assertIs(type(forgejo_run_id), int)
        self.assertGreater(forgejo_run_id, 0)
        self.assertIs(type(forgejo_run_attempt), int)
        self.assertGreater(forgejo_run_attempt, 0)
        self.assertIsInstance(candidate_commit, str)
        self.assertRegex(candidate_commit, r"\A[0-9a-f]{40}\Z")
        for field in ("refresh_plan_sha256", "calibration_sha256"):
            value = approval.get(field)
            self.assertIsInstance(value, str)
            self.assertRegex(value, r"\A[0-9a-f]{64}\Z")
        self.assertEqual(
            approval.get("selected_source"),
            load_refresh15_tool().selected_source_identity(target),
        )
        self.assertEqual(
            calibration.get("source"),
            f"forgejo-refresh-run-{forgejo_run_id}-commit-{candidate_commit}",
        )

    def test_android12_frozen_calibration_source_formats_are_fail_closed(self):
        approval = {
            "schema_version": 1,
            "approving_actor": "forgejo.actor-1",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 591,
            "candidate_parent_commit": "c" * 40,
            "candidate_repository_commit": "d" * 40,
            "refresh_plan_sha256": "e" * 64,
            "calibration_sha256": "f" * 64,
            "selected_source": {},
            "resolved_manifest": {},
        }
        historical_source = (
            "clean-ccache-calibration-commit-"
            + "a" * 40
            + "-refresh-run-562"
        )
        live_source = "forgejo-refresh-run-591-commit-" + "d" * 40

        for source in (historical_source, live_source):
            with self.subTest(accepted=source):
                self.assert_android12_frozen_calibration_source(source, approval)

        rejected = (
            ("forgejo-refresh-run-592-commit-" + "d" * 40, approval),
            ("forgejo-refresh-run-591-commit-" + "a" * 40, approval),
            ("forgejo-run-591-commit-" + "d" * 40, approval),
            (
                "forgejo-refresh-run-0-commit-" + "d" * 40,
                {**approval, "forgejo_run_id": 0},
            ),
            (
                "forgejo-refresh-run-591-commit-" + "D" * 40,
                {**approval, "candidate_repository_commit": "D" * 40},
            ),
            (live_source, {**approval, "unexpected": None}),
        )
        for source, active_approval in rejected:
            with self.subTest(rejected=source), self.assertRaises(AssertionError):
                self.assert_android12_frozen_calibration_source(
                    source, active_approval
                )

    def test_android12_frozen_root_approval_is_bound_to_owned_selection(self):
        from tests.bakasu_source_fixture import candidate_source

        refresh = load_refresh12_tool()
        historical = refresh.root_binding()
        source = candidate_source()  # Retained bytes; synthetic version metadata.
        identity = refresh.bakasu_contract.identity(source=source)
        paths = refresh.bakasu_source.SOURCE_PATHS[:2]
        after = refresh.bakasu_source.transform(
            *(source["files"][name] for name in paths), source=source)
        proof = {name: {
            "before_sha256": source["hashes"][name],
            "after_sha256": hashlib.sha256(value.encode()).hexdigest(),
        } for name, value in zip(paths, after)}
        selection = dict(
            family="android12-5.10", source=source, identity=identity,
            transformation=proof, component=dict(
                name="BakaSU", url=identity["repository"], ref="refs/heads/main",
                old=historical["kernelsu"]["commit"], new=identity["commit"],
                relation="forward"))
        selected = dict(family="android12-5.10", root_implementation="bakasu",
                        kernelsu=identity, bakasu_source=proof)
        approval = dict.fromkeys(FROZEN_ANDROID12_APPROVAL_FIELDS)
        approval.update(forgejo_run_id=591, candidate_repository_commit="d" * 40)
        live_source = "forgejo-refresh-run-591-commit-" + "d" * 40
        with tempfile.TemporaryDirectory(dir=SCRATCH) as directory:
            root = pathlib.Path(directory)
            plan_path = root / "reproducibility/latest-component-refresh.json"
            plan_path.parent.mkdir()
            with mock.patch.object(refresh, "NOMOUNT_CONTRACT", root / ".github/config/nomount.json"), \
                    mock.patch(__name__ + ".load_refresh12_tool", return_value=refresh):
                for binding in (historical, selected):
                    plan = {**binding, "components": {"KERNELSU_COMMIT":
                        refresh.pinned_root_component() if binding is historical else selection["component"]}}
                    if binding is selected:
                        plan["root_selection"] = copy.deepcopy(selection)
                    plan_path.write_text(json.dumps(plan))
                    (root / "build-gki-5.10.sh").write_text(
                        f'readonly KERNELSU_COMMIT="{binding["kernelsu"]["commit"]}"\n')
                    with self.subTest(commit=binding["kernelsu"]["commit"]):
                        self.assert_android12_frozen_calibration_source(live_source, {**approval, **binding})
                        if binding is selected:
                            from tests.test_nomount_refresh import Android12NoMountEvidenceTests
                            result = unittest.TestResult()
                            Android12NoMountEvidenceTests(
                                'test_emitted_freeze_approval_passes_full_nomount_helper').run(result)
                            self.assertEqual(result.testsRun, 1)
                            self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
                        # Historical non-Baka fixtures retain their own ownership.
                        self.assert_android12_frozen_calibration_source(live_source, approval)
                        other = selected if binding is historical else historical
                        for field in binding:
                            bad = {**approval, **binding, field: other[field]}
                            if bad[field] == binding[field]:
                                bad[field] = "tampered"
                            with self.subTest(field=field), self.assertRaises(AssertionError):
                                self.assert_android12_frozen_calibration_source(live_source, bad)
                        with self.assertRaises(AssertionError):
                            self.assert_android12_frozen_calibration_source(
                                live_source, {**approval, **binding, "unexpected": None})
                # Matching approval/plan tampering cannot manufacture its oracle.
                plan["root_selection"]["source"]["hashes"][paths[0]] = ZERO_SHA256
                plan_path.write_text(json.dumps(plan))
                with self.assertRaises(ValueError):
                    self.assert_android12_frozen_calibration_source(live_source, {**approval, **selected})
                plan["root_selection"] = selection
                plan_path.write_text(json.dumps(plan))
                (root / "build-gki-5.10.sh").write_text(
                    f'readonly KERNELSU_COMMIT="{historical["kernelsu"]["commit"]}"\n')
                with self.assertRaises(ValueError):
                    self.assert_android12_frozen_calibration_source(live_source, {**approval, **selected})

    def test_android15_frozen_calibrations_are_historical_or_approval_bound(self):
        selected_source = {
            "source_mode": "pinned-live-lts-head",
            "branch_ref": "refs/heads/android15-6.6-lts",
            "selected_head_commit": "1" * 40,
            "source_date_epoch": 1787585936,
            "source_date_iso8601": "2026-08-24T15:38:56Z",
            "kernel_version": "6.6.142",
            "manifest_branch": "common-android15-6.6-lts",
            "manifest_head": "2" * 40,
            "patchlevel_baseline": {
                "tag": "android15-6.6.142_r00",
                "tag_ref": "refs/tags/android15-6.6.142_r00",
                "tag_object": "3" * 40,
                "peeled_commit": "4" * 40,
            },
        }
        historical = {
            "candidate_calibration": dict(HISTORICAL_ANDROID15_CALIBRATION)
        }
        live = {
            "source_mode": selected_source["source_mode"],
            "source_branch_ref": selected_source["branch_ref"],
            "selected_head_commit": selected_source["selected_head_commit"],
            "source_date_epoch": selected_source["source_date_epoch"],
            "source_date_iso8601": selected_source["source_date_iso8601"],
            "kernel_version": selected_source["kernel_version"],
            "manifest_branch": selected_source["manifest_branch"],
            "manifest_head": selected_source["manifest_head"],
            "patchlevel_baseline": selected_source["patchlevel_baseline"],
            "candidate_calibration": {
                "expected_compiled_config_sha256": "5" * 64,
                "observed_normal_image_sha256": "6" * 64,
                "source": "forgejo-refresh-run-591-commit-" + "7" * 40,
            },
        }
        approval = {
            "schema_version": 1,
            "approving_actor": "forgejo.actor-1",
            "forgejo_run_id": 591,
            "forgejo_run_attempt": 1,
            "candidate_repository_commit": "7" * 40,
            "refresh_plan_sha256": "8" * 64,
            "calibration_sha256": "9" * 64,
            "selected_source": selected_source,
        }

        self.assert_android15_frozen_calibration(historical, None)
        self.assert_android15_frozen_calibration(live, approval)

        rejected = (
            ({"candidate_calibration": {
                **HISTORICAL_ANDROID15_CALIBRATION,
                "expected_compiled_config_sha256": "a" * 64,
            }}, None),
            ({"candidate_calibration": {
                **HISTORICAL_ANDROID15_CALIBRATION,
                "unexpected": None,
            }}, None),
            ({**live, "candidate_calibration": {
                **live["candidate_calibration"], "unexpected": None}}, approval),
            ({**live, "candidate_calibration": {
                **live["candidate_calibration"],
                "expected_compiled_config_sha256": ZERO_SHA256}}, approval),
            ({**live, "candidate_calibration": {
                **live["candidate_calibration"],
                "observed_normal_image_sha256": "A" * 64}}, approval),
            ({**live, "candidate_calibration": {
                **live["candidate_calibration"],
                "source": "forgejo-refresh-run-592-commit-" + "7" * 40}}, approval),
            ({**live, "candidate_calibration": {
                **live["candidate_calibration"],
                "source": "forgejo-refresh-run-591-commit-" + "a" * 40}}, approval),
            (live, None),
            (live, {**approval, "unexpected": None}),
            (live, {**approval, "forgejo_run_id": 0}),
            (live, {**approval, "forgejo_run_attempt": 0}),
            (live, {**approval, "forgejo_run_attempt": True}),
            (live, {**approval, "approving_actor": ""}),
            (live, {**approval, "approving_actor": "forgejo/actor"}),
            (live, {**approval, "candidate_repository_commit": "A" * 40}),
            (live, {**approval, "refresh_plan_sha256": "A" * 64}),
            (live, {**approval, "calibration_sha256": "A" * 64}),
            (live, {**approval, "selected_source": {
                **selected_source, "selected_head_commit": "a" * 40}}),
        )
        for candidate, active_approval in rejected:
            with self.subTest(
                candidate=candidate, approval=active_approval
            ), self.assertRaises(AssertionError):
                self.assert_android15_frozen_calibration(
                    candidate, active_approval
                )


if __name__ == "__main__":
    unittest.main()
