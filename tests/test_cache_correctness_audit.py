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

    def evidence(self, suffix="", family="a15"):
        compiled = WORK / f"compiled{suffix}.json"
        provenance = WORK / f"provenance{suffix}.json"
        package = WORK / f"kernel{suffix}.zip"
        selected = {"CONFIG_NOMOUNT": "y", "CONFIG_KSU": "y", "CONFIG_KSU_SUSFS": "y", "CONFIG_BBG": "y", "CONFIG_DEFAULT_TCP_CONG": '"bbr3"'}
        selected.update(CONFIG_KSU_MULTI_MANAGER_SUPPORT="n", CONFIG_KSU_TOOLKIT_SUPPORT="y")
        feature_symbols = {"CONFIG_PSTORE": "y", "CONFIG_PSTORE_RAM": "y", "CONFIG_ZRAM": "y"}
        nomount = json.loads((REPO / ".github/config/nomount.json").read_text())
        susfs = json.loads((REPO / ".github/config/susfs-patches.json").read_text())
        requested = "n" if family == "a15" else "y"
        selected["CONFIG_NOMOUNT"] = requested
        compiled.write_text(json.dumps({
            "kernelsu_identity": {"source": audit_tool.bakasu_contract.identity(),
                                  "compiled_full_version": audit_tool.bakasu_contract.identity()["full_version"]},
            **({"nomount_requested_value": requested} if family == "a15" else {}),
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
            "susfs_patches": susfs,
            "wild_full_contract": {
                "status": "satisfied",
                "required_builtin_symbols": (["CONFIG_NOMOUNT"] if requested == "y" else []) + ["CONFIG_KSU", "CONFIG_KSU_SUSFS_OPEN_REDIRECT"],
                "required_disabled_symbols": ["CONFIG_NOMOUNT"] if requested == "n" else [],
                "observed": {**({"CONFIG_NOMOUNT": "y"} if requested == "y" else {}), "CONFIG_KSU": "y", "CONFIG_KSU_SUSFS_OPEN_REDIRECT": "y"},
                "observed_disabled": {"CONFIG_NOMOUNT": "n"} if requested == "n" else {},
            },
        }, sort_keys=True))
        provenance.write_text(json.dumps({
            **({"nomount_requested_value": requested} if family == "a15" else {}),
            "repository_commit": "d" * 40,
            "normal_image_sha256": "5" * 64,
            "build_identity": {"kernel_release": "6.6.142-android15-Wild" if family == "a15" else "5.10.269-android12-Wild"},
            "dependencies": {
                "bakasu": audit_tool.bakasu_contract.identity()["commit"],
                "susfs": "f" * 40,
                "baseband_guard": "1" * 40,
                "nomount": nomount,
                "susfs_patches": susfs,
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
        self.assertEqual(snapshot["provenance"]["dependencies"]["bakasu"],
                         audit_tool.bakasu_contract.identity()["commit"])
        self.assertEqual(snapshot["provenance"]["image_sha256"], "5" * 64)
        self.assertEqual(set(snapshot["package"]["entries"]), {"Image", "anykernel.sh"})
        audit_tool.compare_snapshots(snapshot, copy.deepcopy(snapshot))

    def test_nomount_policy_roundtrip_for_both_families(self):
        for family in ("a12", "a15"):
            with self.subTest(family=family):
                paths = self.evidence(family=family)
                clean = audit_tool.build_snapshot(*paths)
                cached = audit_tool.build_snapshot(*paths)
                self.assertEqual(clean["compiled_config"]["selected_symbols"]["CONFIG_NOMOUNT"],
                                 "n" if family == "a15" else "y")
                audit_tool.compare_snapshots(json.loads(json.dumps(clean)), cached)

    def test_nomount_policy_missing_mismatched_and_invalid_evidence(self):
        for family in ("a12", "a15"):
            mutations = [
                lambda c, p: c["selected_symbols"].update(CONFIG_NOMOUNT="absent"),
                lambda c, p: c.update(nomount_requested_value="m"),
                lambda c, p: p.update(nomount_requested_value=None),
                lambda c, p: p.update(nomount_requested_value="n" if family == "a12" else "y"),
            ]
            mutations.extend(lambda c, p, name=name: c["selected_symbols"].update({name: "n"})
                             for name in audit_tool.ROOT_SYMBOLS - {"CONFIG_NOMOUNT"})
            if family == "a15":
                mutations.extend([
                    lambda c, p: c.pop("nomount_requested_value"),
                    lambda c, p: p.pop("nomount_requested_value"),
                    lambda c, p: (c.pop("nomount_requested_value"), p.pop("nomount_requested_value")),
                    lambda c, p: c["selected_symbols"].update(CONFIG_NOMOUNT="y"),
                    lambda c, p: p["build_identity"].update(kernel_release="5.10.269-android12-Wild"),
                    lambda c, p: c["wild_full_contract"].update(required_disabled_symbols=[], observed_disabled={}),
                ])
            else:
                mutations.append(lambda c, p: c["selected_symbols"].update(CONFIG_NOMOUNT="n"))
            for index, mutate in enumerate(mutations):
                with self.subTest(family=family, mutation=index):
                    compiled, provenance, package = self.evidence(family=family)
                    c, p = json.loads(compiled.read_text()), json.loads(provenance.read_text())
                    mutate(c, p)
                    compiled.write_text(json.dumps(c))
                    provenance.write_text(json.dumps(p))
                    with self.assertRaises(audit_tool.AuditError):
                        audit_tool.build_snapshot(compiled, provenance, package)

    def test_snapshot_policy_cannot_be_removed_or_changed_on_both_sides(self):
        for field in ("compiled_config", "provenance"):
            for requested in (None, "y", "m"):
                with self.subTest(field=field, requested=requested):
                    snapshot = self.snapshot()
                    if requested is None:
                        del snapshot[field]["nomount_requested_value"]
                    else:
                        snapshot[field]["nomount_requested_value"] = requested
                    with self.assertRaises(audit_tool.AuditError):
                        audit_tool.compare_snapshots(snapshot, copy.deepcopy(snapshot))

    def test_snapshot_rejects_wild_full_disabled_contract_drift(self):
        mutations = (
            lambda contract: contract.update(required_disabled_symbols=["CONFIG_KSU_SUSFS_OPEN_REDIRECT"]),
            lambda contract: contract["observed_disabled"].update(
                CONFIG_KSU_SUSFS_OPEN_REDIRECT="y"
            ),
            lambda contract: contract["observed"].update(CONFIG_KSU_SUSFS_OPEN_REDIRECT="n"),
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

    def test_shared_nomount_snapshot_is_accepted_and_old_or_mismatched_identity_rejected(self):
        identity = json.loads((REPO / ".github/config/nomount.json").read_text())
        self.assertEqual(audit_tool._validate_nomount(identity), identity)
        old = copy.deepcopy(audit_tool.nomount_contract.LEGACY_CONTRACT)
        for candidate in (old, {**identity, "module_asset_sha256": "a" * 64},
                          {**identity, "module_build": {**identity["module_build"], "head_sha": "f" * 40}}):
            with self.subTest(candidate=candidate), self.assertRaises(audit_tool.AuditError):
                audit_tool._validate_nomount(candidate)

    def test_schema_less_snapshots_are_rejected(self):
        with self.assertRaisesRegex(audit_tool.AuditError, "schema"):
            audit_tool.compare_snapshots({}, {})

    def test_arbitrary_nested_compiled_values_are_rejected(self):
        mutations = (
            ("selected_symbols", [], "selected_symbols"),
            ("compiler_identity", {"producer": "anything"}, "compiler_identity"),
            ("feature_audit", {"pstore": {"runtime_state": "sure"}}, "feature_audit"),
            ("nomount_identity", {"commit": "c" * 40}, "nomount_identity"),
            ("susfs_patches", {"commit": "c" * 40}, "cache snapshot BakaSU root identity malformed"),
            ("wild_full_contract", {"status": "trust-me"}, "wild_full_contract"),
        )
        for field, value, diagnostic in mutations:
            with self.subTest(field=field):
                snapshot = self.snapshot()
                snapshot["compiled_config"][field] = value
                with self.assertRaisesRegex(audit_tool.AuditError, diagnostic):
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
