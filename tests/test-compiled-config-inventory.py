#!/usr/bin/env python3
import gzip
import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "compiled-config-inventory.py"
TARGET = REPO / ".github/config/android15-6.6.json"
WORK = pathlib.Path(os.environ.get("TMPDIR", REPO / "tests")) / f"compiled-config-inventory-test-{os.getpid()}"

sys.path.insert(0, str(REPO / "tools"))
SPEC = importlib.util.spec_from_file_location("compiled_config_inventory", TOOL)
if SPEC is None or SPEC.loader is None:
    raise AssertionError("compiled config inventory tool is not importable")
inventory_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inventory_tool)


def image_with_config(config: str) -> bytes:
    return (b"prefix\0SUSFS_BUILD_IDENTITY=v2.2.0\0" + b"IKCFG_ST"
            + gzip.compress(config.encode()) + b"IKCFG_ED" + b"\0suffix")


def wild_full_config(exclude=()) -> str:
    excluded = set(exclude)
    builtins = "".join(
        f"{symbol}=y\n"
        for symbol in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        if symbol not in excluded
    )
    disabled = "".join(
        f"# {symbol} is not set\n"
        for symbol in inventory_tool.WILD_FULL_DISABLED_SYMBOLS
        if symbol not in excluded
    )
    return builtins + disabled


class CompiledConfigInventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        WORK.mkdir(parents=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(WORK, ignore_errors=True)

    def setUp(self):
        for path in WORK.iterdir():
            shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()

    def source_tree(self, target):
        source_root = WORK / "common"
        source = source_root / target["droidspaces_contract"]["source_capabilities"]["devpts_newinstance"]["path"]
        source.parent.mkdir(parents=True)
        markers = target["droidspaces_contract"]["source_capabilities"]["devpts_newinstance"]["required_unique_markers"]
        source.write_text("\n".join(markers.values()) + "\n")
        return source_root

    def banner_image(self, *banners):
        image = WORK / "Image"
        image.write_bytes(b"prefix\0" + b"\0middle\0".join(
            f"Linux version {banner}".encode() for banner in banners
        ) + b"\0suffix")
        return image

    def test_extract_banner_accepts_repeated_identical_full_banner(self):
        expected = "6.6.142-android15-8-gki"
        banner = f"{expected} (builder@host) (clang 19.0.1) #1 SMP PREEMPT"

        image = self.banner_image(banner, banner)

        self.assertEqual(inventory_tool.extract_banner(image, expected), banner)

    def test_extract_banner_rejects_absent_banner(self):
        image = WORK / "Image"
        image.write_bytes(b"image-without-a-kernel-banner")

        with self.assertRaisesRegex(RuntimeError, "embedded kernel release mismatch"):
            inventory_tool.extract_banner(image, "6.6.142-android15-8-gki")

    def test_extract_banner_rejects_wrong_release(self):
        image = self.banner_image("6.6.142-arbitrary (builder@host) (clang) #1")

        with self.assertRaisesRegex(RuntimeError, "embedded kernel release mismatch"):
            inventory_tool.extract_banner(image, "6.6.142-android15-8-gki")

    def test_extract_banner_rejects_expected_and_conflicting_releases(self):
        expected = "6.6.142-android15-8-gki"
        image = self.banner_image(
            f"{expected} (builder@host) (clang) #1",
            "6.6.142-arbitrary (builder@host) (clang) #1",
        )

        with self.assertRaisesRegex(RuntimeError, "embedded kernel release mismatch"):
            inventory_tool.extract_banner(image, expected)

    def test_extract_banner_rejects_different_full_banners_for_expected_release(self):
        expected = "6.6.142-android15-8-gki"
        image = self.banner_image(
            f"{expected} (builder@host) (clang) #1",
            f"{expected} (builder@host) (clang) #2",
        )

        with self.assertRaisesRegex(RuntimeError, "embedded kernel release mismatch"):
            inventory_tool.extract_banner(image, expected)

    def test_extract_banner_ignores_non_numeric_format_string_false_positive(self):
        expected = "5.10.266-android12-Wild"
        banner = f"{expected} (builder@host) (clang 17.0.2) #1 SMP"
        image = self.banner_image(
            banner,
            "%s format-only diagnostic",
            "6.6.142 arbitrary version-like text",
            "6.6.142arbitrary arbitrary version-like text",
        )

        self.assertEqual(inventory_tool.extract_banner(image, expected), banner)
        self.assertEqual(inventory_tool.extract_unique_banner(image), banner)

    def test_compiler_identity_parses_android_revision_and_llvm_commit(self):
        banner = (
            "6.6.142-android15-Wild (builder@host) "
            "(Android (11368308, +pgo, +bolt, +lto, +mlgo, based on r510928) "
            "clang version 18.0.0 "
            "(https://android.googlesource.com/toolchain/llvm-project "
            "477610d4d0d988e69dbc3fae4fe86bff3f07f2b5), "
            "LLD 18.0.0) #1 SMP PREEMPT"
        )

        identity = inventory_tool.parse_compiler_identity(banner)

        self.assertEqual(identity["evidence"], "embedded linux_banner")
        self.assertEqual(identity["producer"], "Android")
        self.assertEqual(identity["clang_version"], "18.0.0")
        self.assertEqual(identity["android_revision"], "r510928")
        self.assertEqual(
            identity["llvm_commit"],
            "477610d4d0d988e69dbc3fae4fe86bff3f07f2b5",
        )
        self.assertEqual(identity["lld_version"], "18.0.0")

    def test_compiler_identity_parses_zyc_llvm_commit(self):
        banner = (
            "Linux version 5.10.266-android12-Wild (builder@host) "
            "(ZyC clang version 17.0.0 "
            "(https://github.com/llvm/llvm-project "
            "c669541c969c70190933b4a16384c60de80242c0), "
            "LLD 17.0.0) #1 SMP PREEMPT"
        )

        identity = inventory_tool.parse_compiler_identity(banner)

        self.assertEqual(identity["producer"], "ZyC")
        self.assertIsNone(identity["android_revision"])
        self.assertEqual(identity["clang_version"], "17.0.0")
        self.assertEqual(
            identity["llvm_commit"],
            "c669541c969c70190933b4a16384c60de80242c0",
        )
        self.assertEqual(identity["lld_version"], "17.0.0")

    def test_compiler_identity_rejects_banner_without_clang_identity(self):
        with self.assertRaisesRegex(RuntimeError, "compiler identity"):
            inventory_tool.parse_compiler_identity(
                "6.6.142-android15-Wild (builder@host) (gcc) #1 SMP"
            )

    def test_compiled_susfs_identity_is_extracted_and_source_mismatch_rejected(self):
        image = WORK / "Image"
        image.write_bytes(b"prefix\0SUSFS_BUILD_IDENTITY=v2.2.0\0suffix")
        self.assertEqual(
            inventory_tool.extract_susfs_build_identity(image, "v2.2.0")["version"],
            "v2.2.0",
        )
        with self.assertRaisesRegex(RuntimeError, "SUSFS.*mismatch"):
            inventory_tool.extract_susfs_build_identity(image, "v9.9.9")

    def test_feature_audit_preserves_absent_disabled_module_and_builtin_states(self):
        values = {
            "CONFIG_LRU_GEN": "y",
            "CONFIG_RCU_LAZY": "n",
            "CONFIG_DAMON": "m",
            "CONFIG_PSTORE": "y",
            "CONFIG_PSTORE_RAM": "y",
        }

        audit = inventory_tool.build_feature_audit(values)

        self.assertEqual(audit["symbols"]["CONFIG_LRU_GEN"], "y")
        self.assertEqual(audit["symbols"]["CONFIG_RCU_LAZY"], "n")
        self.assertEqual(audit["symbols"]["CONFIG_DAMON"], "m")
        self.assertEqual(audit["symbols"]["CONFIG_ZRAM_MULTI_COMP"], "absent")
        self.assertEqual(audit["pstore"]["compiled_state"], "configured-built-in")
        self.assertEqual(audit["pstore"]["runtime_state"], "not-tested")
        self.assertTrue(audit["pstore"]["requires_reserved_memory_validation"])

    def test_pstore_audit_does_not_claim_runtime_from_config_only(self):
        audit = inventory_tool.build_feature_audit({
            "CONFIG_PSTORE": "y",
            "CONFIG_PSTORE_RAM": "n",
        })

        self.assertEqual(audit["pstore"]["compiled_state"], "incomplete")
        self.assertEqual(audit["pstore"]["runtime_state"], "not-tested")

    def test_nomount_overlap_contract_requires_open_redirect_disabled(self):
        values = {
            symbol: "y" for symbol in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        }
        values["CONFIG_KSU_SUSFS_OPEN_REDIRECT"] = "n"
        contract = inventory_tool.validate_wild_full_contract(values)
        self.assertEqual(
            contract["required_disabled_symbols"],
            ["CONFIG_KSU_SUSFS_OPEN_REDIRECT"],
        )
        self.assertEqual(
            contract["observed_disabled"],
            {"CONFIG_KSU_SUSFS_OPEN_REDIRECT": "n"},
        )
        values["CONFIG_KSU_SUSFS_OPEN_REDIRECT"] = "y"
        with self.assertRaisesRegex(SystemExit, "must be disabled"):
            inventory_tool.validate_wild_full_contract(values)

    def test_image_emits_human_readable_selected_symbols(self):
        config = wild_full_config() + (
            "CONFIG_IP_SET_MAX=65534\n"
            "# CONFIG_DEFAULT_BBR is not set\n"
            'CONFIG_DEFAULT_TCP_CONG="bbr3"\n'
        )
        image = WORK / "Image"
        output = WORK / "inventory.json"
        payload = image_with_config(config)
        banner = (
            b"Linux version 5.10.266-android12-Wild (builder@host) "
            b"(ZyC clang version 17.0.0 "
            b"(https://github.com/llvm/llvm-project "
            b"c669541c969c70190933b4a16384c60de80242c0)) #1 SMP\0"
        )
        image.write_bytes(b"image-only\0" + banner + payload)

        subprocess.run(
            [sys.executable, str(TOOL), str(image), str(output)],
            check=True,
            cwd=REPO,
        )

        actual = json.loads(output.read_text())
        self.assertEqual(actual["source"], "embedded IKCONFIG")
        self.assertEqual(actual["image"], "Image")
        self.assertEqual(actual["config_sha256"], hashlib.sha256(config.encode()).hexdigest())
        self.assertEqual(actual["selected_symbols"]["CONFIG_KSU"], "y")
        self.assertEqual(actual["selected_symbols"]["CONFIG_IP_SET_MAX"], "65534")
        self.assertEqual(actual["selected_symbols"]["CONFIG_TCP_CONG_BBR"], "y")
        self.assertEqual(actual["selected_symbols"]["CONFIG_TCP_CONG_BBR3"], "y")
        self.assertEqual(actual["selected_symbols"]["CONFIG_DEFAULT_BBR"], "n")
        self.assertEqual(actual["selected_symbols"]["CONFIG_DEFAULT_BBR3"], "y")
        self.assertEqual(actual["selected_symbols"]["CONFIG_DEFAULT_TCP_CONG"], '"bbr3"')
        self.assertEqual(actual["selected_symbols"]["CONFIG_USER_NS"], "y")
        self.assertEqual(actual["selected_symbols"]["CONFIG_LRU_GEN"], "absent")
        self.assertEqual(actual["feature_audit"]["symbols"]["CONFIG_RCU_LAZY"], "absent")
        self.assertEqual(actual["feature_audit"]["pstore"]["runtime_state"], "not-tested")
        self.assertIsNone(actual["compiler_identity"]["android_revision"])
        self.assertEqual(actual["compiler_identity"]["producer"], "ZyC")
        self.assertEqual(actual["compiler_identity"]["clang_version"], "17.0.0")
        self.assertEqual(
            actual["compiler_identity"]["llvm_commit"],
            "c669541c969c70190933b4a16384c60de80242c0",
        )
        self.assertEqual(actual["wild_full_contract"]["status"], "satisfied")
        self.assertEqual(actual["susfs_compiled_identity"]["version"], "v2.2.0")

    def test_target_contract_is_y_in_image_and_inventory_is_identity_bound(self):
        target = json.loads(TARGET.read_text())
        symbols = [
            symbol
            for group in target["droidspaces_contract"]["config_groups"].values()
            for symbol in group
        ]
        compiled = wild_full_config() + "".join(
            f"{symbol}=y\n" for symbol in symbols
            if symbol not in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        )
        banner = f'Linux version {target["build_identity"]["kernel_release"]} (builder@host) ({target["official_toolchain"]["clang_version"]}) #1 SMP PREEMPT\0'.encode()
        image = WORK / "Image"
        output = WORK / "inventory.json"
        image.write_bytes(b"image\0" + banner + image_with_config(compiled))
        repository_commit = "a" * 40
        source_root = self.source_tree(target)

        subprocess.run(
            [sys.executable, str(TOOL), str(image), str(output),
             str(TARGET), repository_commit, str(source_root)],
            check=True,
            cwd=REPO,
        )

        actual = json.loads(output.read_text())
        self.assertEqual(actual["observed_compiled_config"], {symbol: "y" for symbol in symbols})
        self.assertIn("CONFIG_IP_NF_TARGET_REJECT", actual["observed_compiled_config"])
        self.assertTrue(set(symbols).issubset(actual["selected_symbols"]))
        self.assertEqual(actual["droidspaces_contract"], target["droidspaces_contract"])
        self.assertEqual(actual["droidspaces_contract"]["symbol_mappings"], {
            "CONFIG_NETFILTER_XT_TARGET_REJECT": "CONFIG_IP_NF_TARGET_REJECT",
        })
        documented_symbol = next(iter(actual["droidspaces_contract"]["symbol_mappings"]))
        self.assertNotIn(documented_symbol, actual["observed_compiled_config"])
        capability = actual["observed_source_capabilities"]["devpts_newinstance"]
        self.assertEqual(capability["path"], "fs/devpts/inode.c")
        self.assertTrue(capability["observed"])
        self.assertTrue(all(count == 1 for count in capability["unique_marker_occurrences"].values()))
        identity = actual["build_identity"]
        self.assertEqual(identity["repository_commit"], repository_commit)
        self.assertEqual(identity["selected_head_commit"], target["selected_head_commit"])
        self.assertEqual(identity["official_toolchain"], target["official_toolchain"])
        self.assertEqual(identity["lto_mode"], "full")
        self.assertEqual(identity["page_size_kib"], 4)
        self.assertEqual(actual["kernel_release"], target["build_identity"]["kernel_release"])
        self.assertIn(target["official_toolchain"]["clang_version"], actual["kernel_banner"])
        self.assertIsNone(actual["compiler_identity"]["android_revision"])
        self.assertEqual(actual["compiler_identity"]["llvm_commit"], "3dea0aa8f4607888d0c32cd7a691d8090b1b73c7")
        self.assertEqual(actual["compiler_identity"]["expected_toolchain_name"], "zyc-clang-18.0.0git-20240124")
        self.assertEqual(actual["compiler_identity"]["verification"], "matched")
        for key, value in target["build_identity"].items():
            self.assertEqual(identity[key], value)

    def test_target_inventory_rejects_wrong_embedded_compiler(self):
        target = json.loads(TARGET.read_text())
        symbols = [
            symbol
            for group in target["droidspaces_contract"]["config_groups"].values()
            for symbol in group
        ]
        compiled = wild_full_config() + "".join(
            f"{symbol}=y\n" for symbol in symbols
            if symbol not in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        )
        wrong = (
            f'Linux version {target["build_identity"]["kernel_release"]} '
            "(builder@host) (Android (13290119, based on r547379) "
            "clang version 20.0.0) #1 SMP\0"
        ).encode()
        image = WORK / "Image"
        output = WORK / "inventory.json"
        image.write_bytes(wrong + image_with_config(compiled))
        source_root = self.source_tree(target)

        result = subprocess.run(
            [sys.executable, str(TOOL), str(image), str(output),
             str(TARGET), "a" * 40, str(source_root)],
            check=False,
            capture_output=True,
            text=True,
            cwd=REPO,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("embedded compiler identity mismatch", result.stderr)
        self.assertFalse(output.exists())

    def test_wild_full_contract_fails_closed_when_a_symbol_is_not_builtin(self):
        missing = "CONFIG_FUSE_BPF"
        config = wild_full_config({missing}) + f"# {missing} is not set\n"
        image = WORK / "Image"
        output = WORK / "inventory.json"
        image.write_bytes(image_with_config(config))

        result = subprocess.run(
            [sys.executable, str(TOOL), str(image), str(output)],
            check=False,
            capture_output=True,
            text=True,
            cwd=REPO,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"{missing}=n", result.stderr)
        self.assertFalse(output.exists())

    def test_target_contract_fails_closed_when_a_compiled_symbol_is_not_y(self):
        target = json.loads(TARGET.read_text())
        symbols = [
            symbol
            for group in target["droidspaces_contract"]["config_groups"].values()
            for symbol in group
        ]
        missing = symbols[-1]
        compiled = wild_full_config({missing}) + "".join(
            f"{symbol}=y\n" for symbol in symbols[:-1]
            if symbol not in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        ) + f"# {missing} is not set\n"
        image = WORK / "Image"
        output = WORK / "inventory.json"
        banner = f'Linux version {target["build_identity"]["kernel_release"]} (builder@host) (clang) #1\0'.encode()
        payload = banner + image_with_config(compiled)
        image.write_bytes(payload)
        source_root = self.source_tree(target)

        result = subprocess.run(
            [sys.executable, str(TOOL), str(image), str(output),
             str(TARGET), "a" * 40, str(source_root)],
            check=False,
            capture_output=True,
            text=True,
            cwd=REPO,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"compiled config is not built-in y: {missing}=n", result.stderr)
        self.assertFalse(output.exists())

    def test_target_inventory_rejects_wrong_embedded_release(self):
        target = json.loads(TARGET.read_text())
        symbols = [
            symbol
            for group in target["droidspaces_contract"]["config_groups"].values()
            for symbol in group
        ]
        compiled = wild_full_config() + "".join(
            f"{symbol}=y\n" for symbol in symbols
            if symbol not in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        )
        bad = b"Linux version 6.6.142-arbitrary (builder@host) (clang) #1\0"
        image = WORK / "Image"
        output = WORK / "inventory.json"
        image.write_bytes(bad + image_with_config(compiled))
        source_root = self.source_tree(target)

        result = subprocess.run(
            [sys.executable, str(TOOL), str(image), str(output),
             str(TARGET), "a" * 40, str(source_root)],
            check=False,
            capture_output=True,
            text=True,
            cwd=REPO,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("embedded kernel release mismatch", result.stderr)
        self.assertFalse(output.exists())

    def test_target_inventory_fails_closed_when_source_capability_is_absent(self):
        target = json.loads(TARGET.read_text())
        symbols = [
            symbol
            for group in target["droidspaces_contract"]["config_groups"].values()
            for symbol in group
        ]
        compiled = wild_full_config() + "".join(
            f"{symbol}=y\n" for symbol in symbols
            if symbol not in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        )
        banner = (
            f'Linux version {target["build_identity"]["kernel_release"]} '
            f'(builder@host) ({target["official_toolchain"]["clang_version"]}) '
            '#1 SMP PREEMPT\0'
        ).encode()
        image = WORK / "Image"
        output = WORK / "inventory.json"
        image.write_bytes(banner + image_with_config(compiled))
        source_root = self.source_tree(target)
        source = source_root / target["droidspaces_contract"]["source_capabilities"]["devpts_newinstance"]["path"]
        source.write_text(source.read_text().replace("case Opt_newinstance:", "", 1))

        result = subprocess.run(
            [sys.executable, str(TOOL), str(image), str(output),
             str(TARGET), "a" * 40, str(source_root)],
            check=False,
            capture_output=True,
            text=True,
            cwd=REPO,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mount_option_handler", result.stderr)
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
