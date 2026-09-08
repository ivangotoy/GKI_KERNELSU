#!/usr/bin/env python3
import copy
import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TARGET = ROOT / ".github/config/android15-6.6.json"
TOOL = ROOT / "tools/gki_6_6_contract.py"
WORK = pathlib.Path(os.environ.get("TMPDIR", ROOT / "tests")) / f".gki-6.6-contract-test-{os.getpid()}"

SPEC = importlib.util.spec_from_file_location("gki_6_6_contract", TOOL)
if SPEC is None or SPEC.loader is None:
    raise AssertionError("Generic GKI 6.6 contract tool is not importable")
contract_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(contract_tool)


class GKI66ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        WORK.mkdir()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(WORK, ignore_errors=True)

    def setUp(self):
        self.data = json.loads(TARGET.read_text())

    def assert_rejected(self, mutate, message):
        candidate = copy.deepcopy(self.data)
        mutate(candidate)
        with self.assertRaisesRegex(contract_tool.ContractError, message):
            contract_tool.validate_target(candidate)

    def test_valid_target_emits_all_structural_requests_in_group_order(self):
        contract_tool.validate_target(self.data)
        requests = contract_tool.contract_requests(self.data)
        self.assertEqual(len(requests), 16)
        self.assertEqual([group for group, _, _ in requests].count("gki_required"), 6)
        self.assertEqual([group for group, _, _ in requests].count("gki_optional_recommended"), 10)
        self.assertTrue(all(value == "y" for _, _, value in requests))
        self.assertEqual(len({symbol for _, symbol, _ in requests}), len(requests))
        symbols = {symbol for _, symbol, _ in requests}
        self.assertIn("CONFIG_IP_NF_TARGET_REJECT", symbols)
        self.assertTrue({"CONFIG_CGROUP_PIDS", "CONFIG_BRIDGE_NETFILTER", "CONFIG_NF_TABLES"}.isdisjoint(symbols))
        self.assertEqual(self.data["droidspaces_contract"]["symbol_mappings"], {
            "CONFIG_NETFILTER_XT_TARGET_REJECT": "CONFIG_IP_NF_TARGET_REJECT",
        })
        self.assertNotIn(next(iter(self.data["droidspaces_contract"]["symbol_mappings"])), symbols)

    def test_rejects_malformed_duplicate_non_config_and_non_y_requests(self):
        mutations = (
            (lambda value: value["droidspaces_contract"]["config_groups"].update(extra=[]), "group schema"),
            (lambda value: value["droidspaces_contract"]["config_groups"]["gki_required"].append("CONFIG_SYSVIPC"), "duplicate"),
            (lambda value: value["droidspaces_contract"]["config_groups"]["gki_optional_recommended"].__setitem__(0, "USER_NS"), "CONFIG_"),
            (lambda value: value["droidspaces_contract"]["policy"].update(requested_value="m"), "built-in y"),
            (lambda value: value["droidspaces_contract"]["config_groups"]["gki_optional_recommended"].reverse(), "deterministic"),
            (lambda value: value["droidspaces_contract"].update(symbol_mappings={}), "symbol mapping"),
            (lambda value: value["droidspaces_contract"]["symbol_mappings"].update({
                next(iter(value["droidspaces_contract"]["symbol_mappings"])):
                "CONFIG_NETFILTER_XT_TARGET_LOG"
            }), "symbol mapping"),
            (lambda value: value["droidspaces_contract"]["source_capabilities"]["devpts_newinstance"].update(path="fs/devpts/other.c"), "capability"),
        )
        for mutate, message in mutations:
            with self.subTest(message=message):
                self.assert_rejected(mutate, message)

    def test_rejects_contract_identity_membership_and_build_identity_drift(self):
        mutations = (
            lambda value: value["droidspaces_contract"].update(source_commit="0dca598d53100cdc227fda0748d40dabdc2d0649"),
            lambda value: value["droidspaces_contract"]["document"].update(path="Documentation/moving.md"),
            lambda value: value["droidspaces_contract"]["kmi_patch"].update(sha256="0" * 64),
            lambda value: value["droidspaces_contract"]["config_groups"]["gki_required"].remove("CONFIG_SYSVIPC"),
            lambda value: value["droidspaces_contract"]["config_groups"].update(
                gki_optional_recommended=sorted(
                    value["droidspaces_contract"]["config_groups"]["gki_optional_recommended"]
                    + ["CONFIG_NF_TABLES"])),
            lambda value: value["kernelsu_identity"].update(version=33248),
            lambda value: value["dependencies"].update(kernelsu_next="0" * 40),
            lambda value: value["droidspaces_contract"]["source_capabilities"]["devpts_newinstance"]["required_unique_markers"].update(extra="weak"),
            lambda value: value["build_identity"].update(profile="benchmark"),
            lambda value: value["build_identity"].update(source_short="arbitrary"),
            lambda value: value["build_identity"].update(kernel_release="6.6.142-free-form"),
            lambda value: value["build_identity"].update(artifact_stem="gki-arbitrary"),
            lambda value: value["official_toolchain"].update(name="clang-moving"),
            lambda value: value["build_profile"].update(lto_mode="thin"),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.assert_rejected(mutate, "identity|membership|boundary")

    def test_rejects_wild_review_release_official_sync_and_manager_drift(self):
        mutations = (
            lambda value: value.update(wild_feature_reference_commit="0" * 40),
            lambda value: value.update(wild_updates_through_commit="0" * 40),
            lambda value: value.update(wild_updates_through_date="2026-08-12"),
            lambda value: value["wild_release_reference"].update(release="r4"),
            lambda value: value["kernelsu_official_sync"].update(
                repository="https://github.com/pershoot/KernelSU-Next.git"),
            lambda value: value["kernelsu_official_sync"].update(branch="main"),
            lambda value: value["kernelsu_official_sync"].update(commit="0" * 40),
            lambda value: value["kernelsu_official_sync"].update(version_offset=0),
            lambda value: value["kernelsu_official_sync"].update(
                manager_workflow="unreviewed.yml"),
            lambda value: value["kernelsu_official_sync"].update(manager_run_id=1),
            lambda value: value["kernelsu_official_sync"].update(
                manager_url="https://example.invalid/run"),
            lambda value: value["dependencies"].update(kernelsu_base="0" * 40),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.assert_rejected(
                    mutate,
                    "reviewed-through|release reference|official-sync|manager|component",
                )

    def test_devpts_newinstance_source_capability_is_strict_and_fail_closed(self):
        capability = self.data["droidspaces_contract"]["source_capabilities"]
        checkout = WORK / self._testMethodName
        source = checkout / "fs/devpts/inode.c"
        source.parent.mkdir(parents=True)
        markers = capability["devpts_newinstance"]["required_unique_markers"]
        source.write_text("\n".join(markers.values()) + "\n")

        evidence = contract_tool.verify_source_capabilities(checkout, capability)

        observed = evidence["devpts_newinstance"]
        self.assertEqual(observed["path"], "fs/devpts/inode.c")
        self.assertTrue(observed["observed"])
        self.assertEqual(observed["unique_marker_occurrences"], {name: 1 for name in markers})

        source.write_text(source.read_text().replace(markers["mount_option_handler"], "", 1))
        with self.assertRaisesRegex(contract_tool.ContractError, "mount_option_handler.*exactly once"):
            contract_tool.verify_source_capabilities(checkout, capability)
        source.write_text("\n".join(markers.values()) + "\n" + markers["mount_option_handler"] + "\n")
        with self.assertRaisesRegex(contract_tool.ContractError, "mount_option_handler.*exactly once"):
            contract_tool.verify_source_capabilities(checkout, capability)

    def test_pinned_checkout_verifier_accepts_exact_bytes_and_rejects_drift(self):
        checkout = WORK / "checkout"
        checkout.mkdir()
        document = checkout / "Documentation/Kernel-Configuration.md"
        patch = checkout / "Documentation/resources/kernel-patches/GKI/below-kernel-6.12/fix.patch"
        document.parent.mkdir(parents=True)
        patch.parent.mkdir(parents=True)
        document.write_bytes(b"pinned guide bytes\n")
        patch.write_bytes(b"pinned patch bytes\n")
        fixture = {
            "document": {"path": document.relative_to(checkout).as_posix(),
                         "sha256": hashlib.sha256(document.read_bytes()).hexdigest()},
            "kmi_patch": {"path": patch.relative_to(checkout).as_posix(),
                          "sha256": hashlib.sha256(patch.read_bytes()).hexdigest()},
        }
        verified = contract_tool.verify_pinned_files(checkout, fixture)
        self.assertEqual(verified, {"document": document, "kmi_patch": patch})
        patch.write_bytes(b"drifted patch bytes\n")
        with self.assertRaisesRegex(contract_tool.ContractError, "SHA-256 mismatch"):
            contract_tool.verify_pinned_files(checkout, fixture)
        patch.unlink()
        patch.symlink_to(document)
        with self.assertRaisesRegex(contract_tool.ContractError, "regular non-symlink"):
            contract_tool.verify_pinned_files(checkout, fixture)


if __name__ == "__main__":
    unittest.main()
