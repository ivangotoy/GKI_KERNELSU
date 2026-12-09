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
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "compiled-config-inventory.py"
WORK = pathlib.Path(os.environ.get("TMPDIR", REPO / "tests")) / f"compiled-config-inventory-test-{os.getpid()}"

sys.path.insert(0, str(REPO))
from tests.bakasu_producer_fixture import historical_workspace

sys.path.insert(0, str(REPO / "tools"))
SPEC = importlib.util.spec_from_file_location("compiled_config_inventory", TOOL)
if SPEC is None or SPEC.loader is None:
    raise AssertionError("compiled config inventory tool is not importable")
inventory_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inventory_tool)


def generated_release(target):
    return target["build_identity"]["kernel_release"]


def image_with_config(config: str, *, workspace, family) -> bytes:
    identity = inventory_tool.bakasu_contract.workspace_profile(workspace, family)["kernelsu_identity"]
    return ((identity["full_version"].encode() + b"\0prefix\0SUSFS_BUILD_IDENTITY=v2.2.0\0") + b"IKCFG_ST"
            + gzip.compress(config.encode()) + b"IKCFG_ED" + b"\0suffix")


def wild_full_config(exclude=(), *, targeted=False) -> str:
    excluded = set(exclude)
    excluded.update(("CONFIG_CFS_BANDWIDTH", "CONFIG_CGROUP_PIDS"))
    builtins = "".join(
        f"{symbol}=y\n"
        for symbol in (*inventory_tool.WILD_FULL_BUILTIN_SYMBOLS,
                       *inventory_tool.DROIDSPACES_LIMIT_SYMBOLS)
        if symbol not in excluded
    )
    disabled = "".join(
        f"# {symbol} is not set\n"
        for symbol in inventory_tool.WILD_FULL_DISABLED_SYMBOLS
        if symbol not in excluded
    )
    for symbol in ("CONFIG_CFS_BANDWIDTH", "CONFIG_CGROUP_PIDS"):
        if symbol not in exclude:
            disabled += f"# {symbol} is not set\n"
    return builtins + disabled + 'CONFIG_KSU_TOOLKIT_SUPPORT=y\n# CONFIG_KSU_MULTI_MANAGER_SUPPORT is not set\nCONFIG_LOCALVERSION="-4k"\nCONFIG_ARM64_4K_PAGES=y\n'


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
        self.workspace = WORK / "historical"
        self.workspace.mkdir()
        historical_workspace(self.workspace)
        self.target_path = self.workspace / ".github/config/android15-6.6.json"

    def source_tree(self, target):
        source_root = WORK / "common"
        source = source_root / target["droidspaces_contract"]["source_capabilities"]["devpts_newinstance"]["path"]
        source.parent.mkdir(parents=True)
        markers = target["droidspaces_contract"]["source_capabilities"]["devpts_newinstance"]["required_unique_markers"]
        source.write_text("\n".join(markers.values()) + "\n")
        (source_root / "Makefile").write_text(
            f"VERSION = 6\nPATCHLEVEL = 6\nSUBLEVEL = {target['sublevel']}\nEXTRAVERSION =\n")
        (source_root / "build.config.common").write_text("BRANCH=android15-6.6\nKMI_GENERATION=8\n")
        return source_root

    def invoke_target(self, image, output, repository_commit, source_root, git_status=""):
        # Own the tool workspace and historical pending profile together; only
        # Git transport is synthetic. Source, config and banner checks stay real.
        def git(command, **kwargs):
            if command[3:] == ["rev-parse", "HEAD"]:
                return "b" * 40 + "\n"
            if command[3:] == ["status", "--porcelain", "--untracked-files=no"]:
                return git_status
            raise AssertionError(command)
        with mock.patch.object(inventory_tool, "__file__", str(self.workspace / "tools" / TOOL.name)), \
                mock.patch.object(inventory_tool, "NOMOUNT_CONTRACT", self.workspace / ".github/config/nomount.json"), \
                mock.patch.object(inventory_tool.bakasu_contract, "RECORD", self.workspace / "reproducibility/android15-6.6-bakasu.json"), \
                mock.patch.object(inventory_tool.gki_6_6_contract.subprocess, "check_output", side_effect=git), \
                mock.patch.object(sys, "argv", [str(TOOL), str(image), str(output), str(self.target_path), repository_commit, str(source_root)]), \
                mock.patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "1788582000"}):
            try:
                return subprocess.CompletedProcess([], inventory_tool.main(), "", "")
            except (SystemExit, RuntimeError) as error:
                return subprocess.CompletedProcess([], 1, "", str(error))

    def banner_image(self, *banners):
        image = WORK / "Image"
        image.write_bytes(b"prefix\0" + b"\0middle\0".join(
            f"Linux version {banner}".encode() for banner in banners
        ) + b"\0suffix")
        return image

    def test_diagnostic_policy_requires_explicit_disabled_ikconfig(self):
        base = wild_full_config({"CONFIG_NOMOUNT"})
        values = inventory_tool.parse_symbols(base + "# CONFIG_NOMOUNT is not set\n")
        audit = inventory_tool.validate_wild_full_contract(values, "n")
        self.assertEqual(audit["observed_disabled"], {"CONFIG_NOMOUNT": "n"})
        self.assertNotIn("CONFIG_NOMOUNT", audit["required_builtin_symbols"])
        for line in ("", "CONFIG_NOMOUNT=y\n", "CONFIG_NOMOUNT=m\n"):
            with self.subTest(line=line), self.assertRaises(SystemExit):
                inventory_tool.validate_wild_full_contract(inventory_tool.parse_symbols(base + line), "n")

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

    def test_nomount_contract_requires_open_redirect_builtin(self):
        values = {symbol: "y" for symbol in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS}
        contract = inventory_tool.validate_wild_full_contract(values)
        self.assertIn("CONFIG_KSU_SUSFS_OPEN_REDIRECT", contract["required_builtin_symbols"])
        self.assertEqual(contract["required_disabled_symbols"], [])
        for value in ("n", "m", "absent"):
            values["CONFIG_KSU_SUSFS_OPEN_REDIRECT"] = value
            with self.subTest(value=value), self.assertRaisesRegex(SystemExit, "built-in"):
                inventory_tool.validate_wild_full_contract(values)

    def test_image_emits_human_readable_selected_symbols(self):
        config = wild_full_config() + (
            "CONFIG_IP_SET_MAX=65534\n"
            "# CONFIG_DEFAULT_BBR is not set\n"
            'CONFIG_DEFAULT_TCP_CONG="bbr3"\n'
        )
        image = WORK / "Image"
        output = WORK / "inventory.json"
        payload = image_with_config(config, workspace=REPO, family="android12")
        banner = (
            b"Linux version 5.10.266-android12-Wild (builder@host) "
            b"(Android (10087095, based on r487747c) clang version 17.0.2 "
            b"(https://android.googlesource.com/toolchain/llvm-project "
            b"d9f89f4d16663d5012e5c09495f3b30ece3d2362)) #1 SMP\0"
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
        self.assertEqual(actual["compiler_identity"]["android_revision"], "r487747c")
        self.assertEqual(actual["compiler_identity"]["clang_version"], "17.0.2")
        self.assertEqual(actual["wild_full_contract"]["status"], "satisfied")
        self.assertEqual(actual["susfs_compiled_identity"]["version"], "v2.2.0")

    def test_target_contract_is_y_in_image_and_inventory_is_identity_bound(self):
        target = json.loads(self.target_path.read_text())
        symbols = [
            symbol
            for group in target["droidspaces_contract"]["config_groups"].values()
            for symbol in group
        ]
        compiled = wild_full_config(targeted=True) + "".join(
            f"{symbol}=y\n" for symbol in symbols
            if symbol not in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        )
        banner = f'Linux version {generated_release(target)} (builder@host) ({target["official_toolchain"]["clang_version"]}) #1 SMP PREEMPT Sat Sep  5 04:20:00 UTC 2026\0'.encode()
        image = WORK / "Image"
        output = WORK / "inventory.json"
        image.write_bytes(b"image\0" + banner + image_with_config(compiled, workspace=self.workspace, family="android15"))
        repository_commit = "a" * 40
        source_root = self.source_tree(target)

        result = self.invoke_target(image, output, repository_commit, source_root)
        self.assertEqual(result.returncode, 0, result.stderr)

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
        self.assertEqual(actual["kernel_release"], generated_release(target))
        self.assertIn(target["official_toolchain"]["clang_version"], actual["kernel_banner"])
        self.assertEqual(actual["compiler_identity"]["android_revision"], None)
        self.assertEqual(actual["compiler_identity"]["llvm_commit"], "3dea0aa8f4607888d0c32cd7a691d8090b1b73c7")
        self.assertEqual(actual["compiler_identity"]["expected_toolchain_name"], "zyc-clang-18.0.0git-20240124")
        self.assertEqual(actual["compiler_identity"]["verification"], "matched")
        for key, value in target["build_identity"].items():
            self.assertEqual(identity[key], value)

    def test_target_inventory_rejects_source_integrity_mismatches(self):
        target = json.loads(self.target_path.read_text())
        compiled = wild_full_config(targeted=True) + "".join(
            f"{symbol}=y\n" for group in target["droidspaces_contract"]["config_groups"].values()
            for symbol in group if symbol not in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        )
        banner = f'Linux version {generated_release(target)} (builder@host) ({target["official_toolchain"]["clang_version"]}) #1 SMP PREEMPT Sat Sep  5 04:20:00 UTC 2026\0'.encode()
        image, output = WORK / "Image", WORK / "inventory.json"
        image.write_bytes(banner + image_with_config(compiled, workspace=self.workspace, family="android15"))
        source_root = self.source_tree(target)
        for path, old, new, status, error in (
            ('Makefile', 'VERSION = 6', 'VERSION = 5', '', 'kernel version'),
            ('Makefile', 'PATCHLEVEL = 6', 'PATCHLEVEL = 7', '', 'kernel version'),
            ('Makefile', f"SUBLEVEL = {target['sublevel']}", 'SUBLEVEL = 0', '', 'kernel version'),
            ('Makefile', 'EXTRAVERSION =', 'EXTRAVERSION = -custom', '', 'EXTRAVERSION'),
            ('build.config.common', 'android15', 'android14', '', 'Android/KMI'),
            ('build.config.common', '=8', '=9', '', 'Android/KMI'),
            ('Makefile', '', '', ' M Makefile', 'source is dirty'),
        ):
            with self.subTest(path=path, new=new, status=status):
                source_file = source_root / path
                original = source_file.read_text()
                source_file.write_text(original.replace(old, new))
                result = self.invoke_target(image, output, "a" * 40, source_root, status)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)
                self.assertFalse(output.exists())
                source_file.write_text(original)

    def test_target_inventory_rejects_wrong_embedded_compiler(self):
        target = json.loads(self.target_path.read_text())
        symbols = [
            symbol
            for group in target["droidspaces_contract"]["config_groups"].values()
            for symbol in group
        ]
        compiled = wild_full_config(targeted=True) + "".join(
            f"{symbol}=y\n" for symbol in symbols
            if symbol not in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        )
        wrong = (
            f'Linux version {generated_release(target)} '
            "(builder@host) (Android (13290119, based on r547379) "
            "clang version 20.0.0) #1 SMP Sat Sep  5 04:20:00 UTC 2026\0"
        ).encode()
        image = WORK / "Image"
        output = WORK / "inventory.json"
        image.write_bytes(wrong + image_with_config(compiled, workspace=self.workspace, family="android15"))
        source_root = self.source_tree(target)

        result = self.invoke_target(image, output, "a" * 40, source_root)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("embedded compiler identity mismatch", result.stderr)
        self.assertFalse(output.exists())

    def test_wild_full_contract_fails_closed_when_a_symbol_is_not_builtin(self):
        missing = "CONFIG_FUSE_BPF"
        config = wild_full_config({missing}) + f"# {missing} is not set\n"
        image = WORK / "Image"
        output = WORK / "inventory.json"
        image.write_bytes(image_with_config(config, workspace=REPO, family="android12"))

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
        target = json.loads(self.target_path.read_text())
        symbols = [
            symbol
            for group in target["droidspaces_contract"]["config_groups"].values()
            for symbol in group
        ]
        missing = symbols[-1]
        compiled = wild_full_config({missing}, targeted=True) + "".join(
            f"{symbol}=y\n" for symbol in symbols[:-1]
            if symbol not in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        ) + f"# {missing} is not set\n"
        image = WORK / "Image"
        output = WORK / "inventory.json"
        banner = f'Linux version {generated_release(target)} (builder@host) (clang) #1\0'.encode()
        payload = banner + image_with_config(compiled, workspace=self.workspace, family="android15")
        image.write_bytes(payload)
        source_root = self.source_tree(target)

        result = self.invoke_target(image, output, "a" * 40, source_root)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"compiled config is not built-in y: {missing}=n", result.stderr)
        self.assertFalse(output.exists())

    def test_target_inventory_rejects_wrong_embedded_release(self):
        target = json.loads(self.target_path.read_text())
        symbols = [
            symbol
            for group in target["droidspaces_contract"]["config_groups"].values()
            for symbol in group
        ]
        compiled = wild_full_config(targeted=True) + "".join(
            f"{symbol}=y\n" for symbol in symbols
            if symbol not in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        )
        bad = b"Linux version 6.6.142-arbitrary (builder@host) (clang) #1 Sat Sep  5 04:20:00 UTC 2026\0"
        image = WORK / "Image"
        output = WORK / "inventory.json"
        image.write_bytes(bad + image_with_config(compiled, workspace=self.workspace, family="android15"))
        source_root = self.source_tree(target)

        result = self.invoke_target(image, output, "a" * 40, source_root)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("kernel release does not match Wild identity", result.stderr)
        self.assertFalse(output.exists())

    def test_target_inventory_fails_closed_when_source_capability_is_absent(self):
        target = json.loads(self.target_path.read_text())
        symbols = [
            symbol
            for group in target["droidspaces_contract"]["config_groups"].values()
            for symbol in group
        ]
        compiled = wild_full_config(targeted=True) + "".join(
            f"{symbol}=y\n" for symbol in symbols
            if symbol not in inventory_tool.WILD_FULL_BUILTIN_SYMBOLS
        )
        banner = (
            f'Linux version {generated_release(target)} '
            f'(builder@host) ({target["official_toolchain"]["clang_version"]}) '
            '#1 SMP PREEMPT Sat Sep  5 04:20:00 UTC 2026\0'
        ).encode()
        image = WORK / "Image"
        output = WORK / "inventory.json"
        image.write_bytes(banner + image_with_config(compiled, workspace=self.workspace, family="android15"))
        source_root = self.source_tree(target)
        source = source_root / target["droidspaces_contract"]["source_capabilities"]["devpts_newinstance"]["path"]
        source.write_text(source.read_text().replace("case Opt_newinstance:", "", 1))

        result = self.invoke_target(image, output, "a" * 40, source_root)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mount_option_handler", result.stderr)
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
