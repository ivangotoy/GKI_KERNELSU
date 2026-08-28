#!/usr/bin/env python3
"""Behavioral contract tests for the shared pinned NoMount integration."""

import importlib.util
import json
import os
import pathlib
import shutil
import tempfile
import unittest
import zipfile


ROOT = pathlib.Path(__file__).resolve().parents[1]
CACHE_ROOT = pathlib.Path(os.environ.get("XDG_CACHE_HOME", pathlib.Path.home() / ".cache"))
SCRATCH = pathlib.Path(
    os.environ.get("GKI_TEST_DISK_ROOT", CACHE_ROOT / "codex-work/gki-nomount/tests")
)
CONTRACT = ROOT / ".github/config/nomount-v2.0.0.json"
TOOL = ROOT / "tools/nomount_contract.py"
BUILD_12 = ROOT / "build-gki-5.10.sh"
BUILD_15 = ROOT / "build-gki-6.6.sh"
INVENTORY = ROOT / "tools/compiled-config-inventory.py"
REFRESH_12 = ROOT / "tools/refresh_android12_components.py"
REFRESH_15 = ROOT / "tools/refresh_android15_6_6_components.py"
ZERO_SHA256 = "0" * 64

EXPECTED_IDENTITY = {
    "repository": "https://github.com/maxsteeel/nomount.git",
    "tag": "v2.0.0",
    "tag_ref": "refs/tags/v2.0.0",
    "commit": "b8d268353b4e7ecc53c67d1816a626b7d6579201",
    "kernel_source_tree": "f092832e80ea071eb4be31eab02c68d7897cca3e",
    "module_asset_url": "https://github.com/maxsteeel/nomount/releases/download/v2.0.0/NoMount-v2.0.0-release.zip",
    "module_asset_sha256": "874d4c97d2b44a675f23edeadba27739e2f6a2a76ae1021a03dc699fc80817e2",
    "module_artifact_name": "NoMount-v2.0.0-release",
}


def load_tool():
    spec = importlib.util.spec_from_file_location("nomount_contract", TOOL)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load NoMount contract tool")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_refresh12_tool():
    spec = importlib.util.spec_from_file_location(
        "refresh_android12_components", REFRESH_12
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load Android 12 refresh tool")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_refresh15_tool():
    spec = importlib.util.spec_from_file_location(
        "refresh_android15_6_6_components", REFRESH_15
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load Android 15 refresh tool")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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

    def test_one_shared_exact_release_identity_rejects_floats_and_mismatches(self):
        self.assertTrue(CONTRACT.is_file(), "shared NoMount contract is missing")
        data = json.loads(CONTRACT.read_text())
        self.assertEqual(data, {"schema_version": 1, **EXPECTED_IDENTITY})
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
            self.assertEqual(refresh.NOMOUNT_IDENTITY, data)

        for key, bad in (
            ("tag", "latest"),
            ("tag_ref", "refs/heads/dev"),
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

    def test_both_builds_fetch_and_verify_the_same_exact_source_and_wiring(self):
        for script in (BUILD_12, BUILD_15):
            text = script.read_text()
            with self.subTest(script=script.name):
                self.assertIn("nomount-v2.0.0.json", text)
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
        contract = {"schema_version": 1, **EXPECTED_IDENTITY}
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

            tool.source_git_identity = identity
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

    def test_requested_and_compiled_config_are_both_fail_closed_builtin_y(self):
        inventory = INVENTORY.read_text()
        self.assertIn('"CONFIG_NOMOUNT"', inventory)
        self.assertIn("nomount_identity", inventory)
        self.assertIn("nomount-v2.0.0.json", inventory)
        for script in (BUILD_12, BUILD_15):
            text = script.read_text()
            with self.subTest(script=script.name):
                self.assertIn("CONFIG_NOMOUNT=y", text)
                self.assertIn("CONFIG_NOMOUNT", text)
        self.assertIn("assert_config_enabled \"$config_file\" CONFIG_NOMOUNT", BUILD_12.read_text())
        self.assertIn('"CONFIG_NOMOUNT=y",', BUILD_15.read_text())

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
        good_prop = (
            "id=nomount\nmetamodule=true\nname=NoMount\n"
            "version=v2.0.0\nversionCode=291\nauthor=maxsteeel\n"
            "description=test\n"
        )
        with tempfile.TemporaryDirectory(dir=SCRATCH) as directory:
            root = pathlib.Path(directory)
            good = root / "good.zip"
            write_module_zip(good, good_prop)
            tool.validate_module_structure(good)

            cases = {
                "unsafe": (good_prop, ("../escape",)),
                "not-meta": (good_prop.replace("metamodule=true", "metamodule=false"), ()),
                "wrong-version": (good_prop.replace("v2.0.0", "dev"), ()),
                "nested": (good_prop, ("NoMount-v2.0.0-release.zip",)),
            }
            for name, (prop, entries) in cases.items():
                archive = root / f"{name}.zip"
                write_module_zip(archive, prop, entries)
                with self.subTest(name=name), self.assertRaises(tool.ContractError):
                    tool.validate_module_structure(archive)

    def test_compiled_config_calibrations_are_frozen_or_pending(self):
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
        if refresh12.calibration_is_pending(build12):
            self.assertEqual(set(expected12.values()), {ZERO_SHA256})
            self.assertEqual(
                refresh12.one_assignment(
                    build12, "CONFIG_HASH_CALIBRATION_SOURCE"
                ),
                refresh12.pending_calibration_source(build12),
            )
        else:
            for value in expected12.values():
                self.assertRegex(value, r"\A[0-9a-f]{64}\Z")
                self.assertNotEqual(value, ZERO_SHA256)
            source = refresh12.one_assignment(
                build12, "CONFIG_HASH_CALIBRATION_SOURCE"
            )
            approval = json.loads(
                (ROOT / "reproducibility/latest-component-refresh-approval.json").read_text()
            )
            self.assertEqual(
                source,
                "component-refresh-run-"
                f"{approval['refresh_run_id']}-commit-"
                f"{approval['candidate_repository_commit']}",
            )

        target15 = json.loads(
            (ROOT / ".github/config/android15-6.6.json").read_text()
        )
        refresh15 = load_refresh15_tool()
        calibration = target15["candidate_calibration"]
        state = refresh15.calibration_state(target15)
        if state == "pending":
            self.assertEqual(calibration, {
                "expected_compiled_config_sha256": ZERO_SHA256,
                "observed_normal_image_sha256": ZERO_SHA256,
                "source": refresh15.pending_calibration_source(target15),
            })
        else:
            self.assertEqual(state, "frozen")
            self.assertNotEqual(
                calibration["expected_compiled_config_sha256"], ZERO_SHA256
            )
            self.assertNotEqual(
                calibration["observed_normal_image_sha256"], ZERO_SHA256
            )
            self.assertRegex(
                calibration["source"],
                r"\Acomponent-refresh-run-[0-9]+-commit-[0-9a-f]{40}\Z",
            )


if __name__ == "__main__":
    unittest.main()
