#!/usr/bin/env python3
import copy
import importlib.util
import json
import os
import pathlib
import shutil
import unittest
import zipfile

REPO = pathlib.Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "cache-correctness-audit.py"
WORK = pathlib.Path(os.environ.get("TMPDIR", REPO / "tests")) / f"cache-correctness-test-{os.getpid()}"

SPEC = importlib.util.spec_from_file_location("cache_correctness_audit", TOOL)
if SPEC is None or SPEC.loader is None:
    raise AssertionError("cache correctness tool is not importable")
audit_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit_tool)


class CacheCorrectnessAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        WORK.mkdir(parents=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(WORK, ignore_errors=True)

    def setUp(self):
        for path in WORK.iterdir():
            shutil.rmtree(path) if path.is_dir() else path.unlink()

    def evidence(self, suffix=""):
        compiled = WORK / f"compiled{suffix}.json"
        provenance = WORK / f"provenance{suffix}.json"
        package = WORK / f"kernel{suffix}.zip"
        selected = {"CONFIG_NOMOUNT": "y", "CONFIG_KSU": "y", "CONFIG_KSU_SUSFS": "y", "CONFIG_BBG": "y", "CONFIG_DEFAULT_TCP_CONG": '"bbr3"'}
        feature_symbols = {"CONFIG_PSTORE": "y", "CONFIG_PSTORE_RAM": "y", "CONFIG_ZRAM": "y"}
        nomount = {
            "schema_version": 1, "repository": "https://github.com/maxsteeel/nomount.git",
            "tag": "v2.0.0", "tag_ref": "refs/tags/v2.0.0", "commit": "c" * 40,
            "kernel_source_tree": "3" * 40, "module_artifact_name": "NoMount-v2.0.0-release",
            "module_asset_url": "https://github.com/maxsteeel/nomount/releases/download/v2.0.0/NoMount-v2.0.0-release.zip",
            "module_asset_sha256": "4" * 64,
        }
        compiled.write_text(json.dumps({
            "config_sha256": "a" * 64,
            "selected_symbols": selected,
            "compiler_identity": {
                "evidence": "embedded linux_banner", "producer": "Android",
                "android_revision": "r510928", "clang_version": "18.0.0",
                "llvm_commit": "b" * 40, "lld_version": None,
                "banner": "6.6.142-android15-Wild (Android based on r510928) clang version 18.0.0 toolchain/llvm-project " + "b" * 40,
            },
            "feature_audit": {
                "evidence_level": "compiled config symbol state",
                "symbols": feature_symbols,
                "pstore": {"compiled_state": "configured-built-in", "runtime_state": "not-tested", "requires_reserved_memory_validation": True, "runtime_claim_from_config": False},
            },
            "nomount_identity": nomount,
            "wild_full_contract": {
                "status": "satisfied",
                "required_builtin_symbols": ["CONFIG_NOMOUNT", "CONFIG_KSU"],
                "required_disabled_symbols": ["CONFIG_KSU_SUSFS_OPEN_REDIRECT"],
                "observed": {"CONFIG_NOMOUNT": "y", "CONFIG_KSU": "y"},
                "observed_disabled": {"CONFIG_KSU_SUSFS_OPEN_REDIRECT": "n"},
            },
        }, sort_keys=True))
        provenance.write_text(json.dumps({
            "repository_commit": "d" * 40,
            "normal_image_sha256": "5" * 64,
            "build_identity": {"kernel_release": "6.6.142-android15-Wild"},
            "dependencies": {
                "kernelsu_next": "e" * 40,
                "susfs": "f" * 40,
                "baseband_guard": "1" * 40,
                "nomount": nomount,
            },
            "selected_linker": {"evidence": "pinned build-tool provenance", "version": "LLD 18.0.0"},
            "source": {"selected_head_commit": "2" * 40},
        }, sort_keys=True))
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("Image", b"kernel-image")
            archive.writestr("anykernel.sh", b"#!/bin/sh\n")
        return compiled, provenance, package

    def snapshot(self):
        return audit_tool.build_snapshot(*self.evidence())

    def zyc_identity(self):
        llvm_commit = "c669541c969c70190933b4a16384c60de80242c0"
        return {
            "evidence": "embedded linux_banner", "producer": "ZyC",
            "android_revision": None, "clang_version": "17.0.0",
            "llvm_commit": llvm_commit, "lld_version": "17.0.0",
            "banner": f"5.10.266-android12-Wild (builder@host) (ZyC clang version 17.0.0 (https://github.com/llvm/llvm-project {llvm_commit}), LLD 17.0.0) #1 SMP PREEMPT",
        }

    def verified_zyc_identity(self, generation):
        identities = {
            17: {
                "expected_toolchain_name": "zyc-clang-17.0.0-20230725",
                "clang_version": "17.0.0",
                "llvm_commit": "c669541c969c70190933b4a16384c60de80242c0",
                "lld_version": "17.0.0",
                "expected_lld_version": "LLD 17.0.0 (compatible with GNU linkers)",
            },
            18: {
                "expected_toolchain_name": "zyc-clang-18.0.0git-20240124",
                "clang_version": "18.0.0git",
                "llvm_commit": "3dea0aa8f4607888d0c32cd7a691d8090b1b73c7",
                "lld_version": "18.0.0",
                "expected_lld_version": "LLD 18.0.0 (compatible with GNU linkers)",
            },
        }
        pinned = identities[generation]
        return {
            "evidence": "embedded linux_banner", "producer": "ZyC",
            "android_revision": None, "clang_version": pinned["clang_version"],
            "llvm_commit": pinned["llvm_commit"], "lld_version": pinned["lld_version"],
            "banner": (
                "Linux version test (builder@host) "
                f"(ZyC clang version {pinned['clang_version']} "
                f"(https://github.com/llvm/llvm-project {pinned['llvm_commit']}), "
                f"LLD {pinned['lld_version']}) #1 SMP PREEMPT"
            ),
            "expected_toolchain_name": pinned["expected_toolchain_name"],
            "expected_lld_version": pinned["expected_lld_version"],
            "linker_evidence": "selected build provenance; linker is not required in linux_banner",
            "verification": "matched",
        }

    def test_snapshot_binds_strict_compiled_provenance_and_package_identities(self):
        snapshot = self.snapshot()
        self.assertEqual(snapshot["compiled_config"]["config_sha256"], "a" * 64)
        self.assertEqual(snapshot["compiled_config"]["compiler_identity"]["android_revision"], "r510928")
        self.assertEqual(snapshot["provenance"]["dependencies"]["kernelsu_next"], "e" * 40)
        self.assertEqual(snapshot["provenance"]["image_sha256"], "5" * 64)
        self.assertEqual(set(snapshot["package"]["entries"]), {"Image", "anykernel.sh"})
        audit_tool.compare_snapshots(snapshot, copy.deepcopy(snapshot))

    def test_snapshot_rejects_wild_full_disabled_contract_drift(self):
        mutations = (
            lambda contract: contract.update(required_disabled_symbols=[]),
            lambda contract: contract["observed_disabled"].update(
                CONFIG_KSU_SUSFS_OPEN_REDIRECT="y"
            ),
            lambda contract: contract.update(observed_disabled={}),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                snapshot = self.snapshot()
                mutate(snapshot["compiled_config"]["wild_full_contract"])
                with self.assertRaisesRegex(audit_tool.AuditError, "wild_full_contract"):
                    audit_tool.compare_snapshots(snapshot, copy.deepcopy(snapshot))

    def test_snapshot_accepts_exact_zyc_compiler_identity(self):
        compiled, provenance, package = self.evidence()
        compiled_evidence = json.loads(compiled.read_text())
        compiled_evidence["compiler_identity"] = self.zyc_identity()
        compiled.write_text(json.dumps(compiled_evidence, sort_keys=True))

        snapshot = audit_tool.build_snapshot(compiled, provenance, package)

        self.assertEqual(snapshot["compiled_config"]["compiler_identity"], self.zyc_identity())

    def test_snapshot_accepts_verified_exact_zyc17_and_zyc18_identities(self):
        for generation in (17, 18):
            with self.subTest(generation=generation):
                snapshot = self.snapshot()
                identity = self.verified_zyc_identity(generation)
                snapshot["compiled_config"]["compiler_identity"] = identity
                audit_tool.compare_snapshots(snapshot, copy.deepcopy(snapshot))

    def test_snapshot_rejects_unpinned_or_mismatched_verified_zyc_identity(self):
        mutations = {
            "generic_unpinned": lambda identity: identity.update(
                expected_toolchain_name="zyc-clang-18"
            ),
            "wrong_expected_toolchain": lambda identity: identity.update(
                expected_toolchain_name="zyc-clang-17.0.0-20230725"
            ),
            "wrong_expected_lld": lambda identity: identity.update(
                expected_lld_version="LLD 18.0.0"
            ),
            "wrong_linker_evidence": lambda identity: identity.update(
                linker_evidence="linux_banner"
            ),
            "wrong_verification": lambda identity: identity.update(
                verification="unmatched"
            ),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label):
                snapshot = self.snapshot()
                snapshot["compiled_config"]["compiler_identity"] = self.verified_zyc_identity(18)
                mutate(snapshot["compiled_config"]["compiler_identity"])
                with self.assertRaisesRegex(audit_tool.AuditError, "compiler_identity"):
                    audit_tool.compare_snapshots(snapshot, copy.deepcopy(snapshot))

    def test_snapshot_rejects_zyc_android_revision_or_missing_banner_binding(self):
        mutations = (
            lambda identity: identity.update(android_revision="r510928"),
            lambda identity: identity.update(banner="ZyC clang version 17.0.0 LLD 17.0.0"),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                snapshot = self.snapshot()
                snapshot["compiled_config"]["compiler_identity"] = self.zyc_identity()
                mutate(snapshot["compiled_config"]["compiler_identity"])
                with self.assertRaisesRegex(audit_tool.AuditError, "compiler_identity"):
                    audit_tool.compare_snapshots(snapshot, copy.deepcopy(snapshot))

    def test_schema_less_snapshots_are_rejected(self):
        with self.assertRaisesRegex(audit_tool.AuditError, "schema"):
            audit_tool.compare_snapshots({}, {})

    def test_arbitrary_nested_compiled_values_are_rejected(self):
        mutations = (
            ("selected_symbols", []),
            ("compiler_identity", {"producer": "anything"}),
            ("feature_audit", {"pstore": {"runtime_state": "sure"}}),
            ("nomount_identity", {"commit": "c" * 40}),
            ("wild_full_contract", {"status": "trust-me"}),
        )
        for field, value in mutations:
            with self.subTest(field=field):
                snapshot = self.snapshot()
                snapshot["compiled_config"][field] = value
                with self.assertRaisesRegex(audit_tool.AuditError, field):
                    audit_tool.compare_snapshots(snapshot, copy.deepcopy(snapshot))

    def test_invalid_provenance_identity_and_extra_key_are_rejected(self):
        for mutate in (
            lambda p: p["provenance"]["dependencies"].update(susfs="not-a-commit"),
            lambda p: p["provenance"].update(extra=True),
            lambda p: p["provenance"].update(repository_commit="0" * 39),
        ):
            snapshot = self.snapshot()
            mutate(snapshot)
            with self.assertRaisesRegex(audit_tool.AuditError, "provenance|commit"):
                audit_tool.compare_snapshots(snapshot, copy.deepcopy(snapshot))

    def test_negative_sizes_invalid_modes_and_unsafe_paths_are_rejected(self):
        mutations = (
            lambda p: p["package"].update(size=-1),
            lambda p: p["package"]["entries"]["Image"].update(size=-1),
            lambda p: p["package"]["entries"]["Image"].update(mode=-1),
            lambda p: p["package"]["entries"]["Image"].update(mode=0o7777),
            lambda p: p["package"]["entries"].update({"../Image": p["package"]["entries"].pop("Image")}),
            lambda p: p["package"]["entries"].update({"\\evil": p["package"]["entries"].pop("Image")}),
        )
        for mutate in mutations:
            snapshot = self.snapshot()
            mutate(snapshot)
            with self.assertRaisesRegex(audit_tool.AuditError, "package|path|size|mode"):
                audit_tool.compare_snapshots(snapshot, copy.deepcopy(snapshot))

    def test_boolean_numeric_fields_and_extra_entry_keys_are_rejected(self):
        for mutate in (
            lambda p: p["package"].update(size=True),
            lambda p: p["package"]["entries"]["Image"].update(size=False),
            lambda p: p["package"]["entries"]["Image"].update(mode=True),
            lambda p: p["package"]["entries"]["Image"].update(extra="forbidden"),
        ):
            snapshot = self.snapshot()
            mutate(snapshot)
            with self.assertRaisesRegex(audit_tool.AuditError, "package"):
                audit_tool.compare_snapshots(snapshot, copy.deepcopy(snapshot))

    def test_unsafe_zip_path_is_rejected_during_snapshot(self):
        compiled, provenance, package = self.evidence()
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("../Image", b"kernel")
        with self.assertRaisesRegex(audit_tool.AuditError, "unsafe.*path"):
            audit_tool.build_snapshot(compiled, provenance, package)

    def test_changed_semantic_evidence_is_rejected_after_schema_validation(self):
        clean = self.snapshot()
        cached = copy.deepcopy(clean)
        cached["compiled_config"]["config_sha256"] = "9" * 64
        with self.assertRaisesRegex(audit_tool.AuditError, "compiled_config.config_sha256"):
            audit_tool.compare_snapshots(clean, cached)


if __name__ == "__main__":
    unittest.main()
