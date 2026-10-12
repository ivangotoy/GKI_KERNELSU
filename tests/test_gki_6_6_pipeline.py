#!/usr/bin/env python3
import copy
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import tempfile
import textwrap
import unittest
import uuid
import xml.etree.ElementTree as ET
from unittest import mock

try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
TARGET = ROOT / ".github/config/android15-6.6.json"
SCRIPT = ROOT / "build-gki-6.6.sh"
REFRESH_EVIDENCE = ROOT / "reproducibility/android15-6.6-component-refresh.json"

from tools import refresh_android15_6_6_components as refresh_tool

EXPECTED_DROIDSPACES_GROUPS = {
    "gki_required": sorted({
        "CONFIG_SYSVIPC", "CONFIG_POSIX_MQUEUE", "CONFIG_IPC_NS", "CONFIG_PID_NS",
        "CONFIG_DEVTMPFS", "CONFIG_NETFILTER_XT_MATCH_ADDRTYPE",
    }),
    "gki_optional_recommended": sorted({
        "CONFIG_USER_NS",
        "CONFIG_IP_NF_TARGET_REJECT", "CONFIG_NETFILTER_XT_TARGET_LOG",
        "CONFIG_NETFILTER_XT_MATCH_RECENT", "CONFIG_IP_SET", "CONFIG_IP_SET_HASH_IP",
        "CONFIG_IP_SET_HASH_NET", "CONFIG_NETFILTER_XT_SET", "CONFIG_TMPFS_POSIX_ACL",
        "CONFIG_TMPFS_XATTR",
    }),
}

EXPECTED_SYMBOL_MAPPINGS = {
    "CONFIG_NETFILTER_XT_TARGET_REJECT": "CONFIG_IP_NF_TARGET_REJECT",
}

EXPECTED_SOURCE_CAPABILITIES = {
    "devpts_newinstance": {
        "path": "fs/devpts/inode.c",
        "required_unique_markers": {
            "filesystem_mount_hook": ".mount\t\t= devpts_mount,",
            "mount_option_handler": "case Opt_newinstance:",
            "mount_option_token": "{Opt_newinstance, \"newinstance\"},",
            "private_instance_mount": "return mount_nodev(fs_type, flags, data, devpts_fill_super);",
            "private_instance_semantics": "Mount a new (private) instance of devpts.  PTYs created in this",
        },
    },
}


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Gki66PipelineContract(unittest.TestCase):
    def test_selinux_linkage_precedes_susfs_and_pointer_rewrite_follows(self):
        text = SCRIPT.read_text()
        linkage = 'python3 "$REPO_ROOT/tools/selinux_hide_compat.py" --linkage \\\n  "$KERNEL_DIR/KernelSU-Next/kernel/feature/selinux_hide.c"'
        pointer = 'python3 "$REPO_ROOT/tools/selinux_hide_compat.py" \\\n  "$KERNEL_DIR/KernelSU-Next/kernel/feature/selinux_hide.c"'
        self.assertEqual(text.count(linkage), 1)
        self.assertEqual(text.count(pointer), 1)
        self.assertNotIn('patches/static.patch', text)
        susfs = text.index('apply_patch_exact "$COMMON_DIR" "$BUILD_ROOT/susfs-source-context.patch"')
        self.assertLess(text.index(linkage), susfs)
        self.assertLess(susfs, text.index(pointer))
        self.assertIn('CONFIG_KSU_SUSFS CONFIG_KSU_SUSFS_SUS_PATH', text)

    def test_nomount_setup_enables_config_and_keeps_source_wiring(self):
        text = SCRIPT.read_text()
        setup = text.split("setup_nomount() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("clone_exact", setup)
        self.assertIn("verify-source", setup)
        self.assertIn("set_config CONFIG_NOMOUNT y", setup)
        self.assertIn("set_config CONFIG_KSU_SUSFS_OPEN_REDIRECT y", setup)
        enable = "set_config() {" + text.split("set_config() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
        with tempfile.TemporaryDirectory() as directory:
            common = pathlib.Path(directory)
            config = common / "arch/arm64/configs/gki_defconfig"
            config.parent.mkdir(parents=True)
            for initial in ("CONFIG_NOMOUNT=y\n", "CONFIG_NOMOUNT=m\n", "", "# CONFIG_NOMOUNT is not set\n"):
                config.write_text(initial + "CONFIG_KSU=y\n")
                subprocess.run(["bash", "-euc", enable + "set_config CONFIG_NOMOUNT y"],
                               env=dict(os.environ, COMMON_DIR=str(common)), check=True)
                self.assertEqual(config.read_text().splitlines().count("CONFIG_NOMOUNT=y"), 1)
                self.assertNotIn("# CONFIG_NOMOUNT is not set", config.read_text())
                self.assertIn("CONFIG_KSU=y", config.read_text())

    def committed_component_contract(self):
        data = json.loads(TARGET.read_text())
        evidence = json.loads(REFRESH_EVIDENCE.read_text())
        refresh_tool.validate_config(data)
        return data, refresh_tool.committed_component_contract(evidence, data)

    def protected_export_block(self, text):
        marker = "# Bazel protected-export handling from live WildKernels. ABI compare bypass remains disabled.\n"
        start = text.index(marker)
        end = text.index("\n# Generic GKI does not include vendor-specific device stubs.", start)
        return text[start:end]

    def assert_protected_exports_removed(self, modules, build):
        assignment = "    protected_modules = [mod for mod in all_gki_modules if mod not in unprotected_modules]"
        self.assertEqual(modules.count(assignment), 1)
        namespace = {
            "get_gki_modules_list": lambda arch: ["protected.ko", "unprotected.ko"],
            "get_kunit_modules_list": lambda arch: [],
            "_COMMON_UNPROTECTED_MODULES_LIST": ["unprotected.ko"],
        }
        function = modules[modules.index("def get_gki_protected_modules_list("):]
        exec(function, namespace)
        self.assertEqual(namespace["get_gki_protected_modules_list"]("arm64"), ["protected.ko"])
        with tempfile.TemporaryDirectory() as directory:
            common = pathlib.Path(directory)
            (common / "android").mkdir()
            (common / "modules.bzl").write_text(modules)
            (common / "BUILD.bazel").write_text(build)
            exports = common / "android/abi_gki_protected_exports_aarch64"
            exports.write_text("protected_symbol\n")
            sentinel = common / "android/abi_gki_aarch64"
            sentinel.write_text("keep_abi_checks\n")
            for _ in range(2):
                result = subprocess.run(
                    ["bash", "-euo", "pipefail", "-c", self.protected_export_block(SCRIPT.read_text())],
                    env=dict(os.environ, COMMON_DIR=str(common)), capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(list((common / "android").glob("abi_gki_protected_exports_*")))
                self.assertEqual(sentinel.read_text(), "keep_abi_checks\n")
                expected_build = "".join(
                    line for line in build.splitlines(keepends=True)
                    if '"protected_exports_list": "android/abi_gki_protected_exports_aarch64"' not in line
                )
                self.assertEqual((common / "BUILD.bazel").read_text(), expected_build)
                transformed = (common / "modules.bzl").read_text()
                self.assertEqual(transformed, modules.replace(assignment, "    protected_modules = []"))
                exec(transformed[transformed.index("def get_gki_protected_modules_list("):], namespace)
                self.assertEqual(namespace["get_gki_protected_modules_list"]("arm64"), [])

    def test_protected_modules_indented_source_is_cleared(self):
        # Exact excerpts from common d8db4cf8c94dfd1f15b856d1ed22e355fddf1ce6.
        # Source transformation evidence only; this does not execute a kernel build.
        modules = '''def get_gki_protected_modules_list(arch = None):
    all_gki_modules = get_gki_modules_list(arch) + get_kunit_modules_list(arch)
    unprotected_modules = _COMMON_UNPROTECTED_MODULES_LIST
    protected_modules = [mod for mod in all_gki_modules if mod not in unprotected_modules]
    return protected_modules
'''
        build = '''        "trim_nonlisted_kmi": True,
        "protected_exports_list": "android/abi_gki_protected_exports_aarch64",
        "protected_modules_list": ":gki_aarch64_protected_modules",
'''
        self.assert_protected_exports_removed(modules, build)

    def test_protected_modules_postcondition_rejects_ineffective_sed(self):
        with tempfile.TemporaryDirectory() as directory:
            common = pathlib.Path(directory)
            (common / "modules.bzl").write_text("    protected_modules = [mod for mod in all_gki_modules]\n")
            (common / "BUILD.bazel").write_text("# no protected exports\n")
            result = subprocess.run(
                ["bash", "-euo", "pipefail", "-c",
                 "sed() { return 0; }\n" + self.protected_export_block(SCRIPT.read_text())],
                env=dict(os.environ, COMMON_DIR=str(common)), capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("protected_modules was not set to []", result.stderr)

    def assert_valid_calibration(self, calibration):
        base_keys = {
            "expected_compiled_config_sha256",
            "observed_normal_image_sha256",
            "source",
        }
        self.assertIn(set(calibration), (base_keys, base_keys | {"recalibration_request"}, base_keys | {"build_epoch"}))
        if "recalibration_request" in calibration:
            self.assertIn(
                calibration["recalibration_request"],
                (refresh_tool.BUILD_CONTRACT_RECALIBRATION_REQUEST, "android15-6.6-wild-default-identity-v1"),
            )
        expected = calibration["expected_compiled_config_sha256"]
        observed_image = calibration["observed_normal_image_sha256"]
        source = calibration["source"]
        self.assertRegex(expected, r"^[0-9a-f]{64}$")
        self.assertRegex(observed_image, r"^[0-9a-f]{64}$")
        if expected == "0" * 64:
            self.assertEqual(observed_image, "0" * 64)
            target = json.loads(TARGET.read_text())
            pair = refresh_tool.committed_nomount()
            self.assertEqual(source, refresh_tool.pending_calibration_source(target, pair))
        else:
            self.assertNotEqual(observed_image, "0" * 64)
            self.assertRegex(source, r"^forgejo(?:-refresh)?-run-[0-9]+-commit-[0-9a-f]{40}$")

    def test_target_is_exact_live_lts_head_boundary(self):
        data, component_contract = self.committed_component_contract()
        self.assertEqual(data["target"], "generic-android-gki-6.6")
        self.assertEqual(data["version"], "android15-6.6")
        self.assertEqual(data["kernel_version"], f"6.6.{data['sublevel']}")
        self.assertGreaterEqual(data["sublevel"], 142)
        self.assertNotIn("os_patch_level", data)
        self.assertEqual(data["source_mode"], "pinned-live-lts-head")
        self.assertEqual(data["source_branch_ref"], "refs/heads/android15-6.6-lts")
        evidence = json.loads(REFRESH_EVIDENCE.read_text())
        self.assertEqual(refresh_tool.selected_source_identity(data), evidence["selected_source"])
        self.assertEqual(data["patchlevel_baseline"], {
            "tag": "android15-6.6.142_r00",
            "tag_ref": "refs/tags/android15-6.6.142_r00",
            "tag_object": "28753897204dc59c4c79f00e7dfc3f3d5e2068d6",
            "peeled_commit": "1782065b5f3dad41d3785247e50820553c3473e6",
        })
        self.assertEqual(data["manifest_branch"], "common-android15-6.6-lts")
        self.assertEqual(data["manifest_head"], "a669ea9178b4538fd7e701fee316c6531e5d6804")
        self.assertEqual(data["kmi_generation"], 8)
        self.assertEqual(data["page_size_kib"], 4)
        self.assertEqual(data["wild_feature_reference_commit"], "785114abfa66dd8a86aa01a3f61a5942f238f3d7")
        self.assertEqual(data["wild_updates_through_commit"], "e0ecd61219baaa0c3eae821246e31136302fd0dc")
        self.assertEqual(data["wild_updates_through_date"], "2026-10-01")
        self.assertEqual(data["wild_release_reference"]["sha256"], "b1e1022f5ededf9ebb30cd8c8f2abb92c8ce264838908aad636ee5c6d1e7ad7c")
        self.assertEqual(data["repo_launcher"]["commit"], "97dc5c1bd9527c2abe2183b16a4b7ef037dc34a7")
        self.assertEqual(data["repo_launcher"]["sha256"], "6cba294d6218bbd4a1500598207b3979c752c7a122aef9429e4d7fef688833b5")
        identity = data["kernelsu_identity"]
        self.assertEqual(identity, component_contract["kernelsu_identity"])

    def test_all_moving_dependencies_are_pinned(self):
        data, component_contract = self.committed_component_contract()
        self.assertEqual(set(data["dependencies"]), {
            "kernel_patches", "anykernel3", "kernelsu_next", "kernelsu_base",
            "susfs", "baseband_guard", "droidspaces"})
        for value in data["dependencies"].values():
            self.assertRegex(value, r"^[0-9a-f]{40}$")
        self.assertEqual(data["dependencies"], component_contract["dependencies"])

    def test_canonical_droidspaces_contract_has_exact_pinned_identities_and_groups(self):
        data = json.loads(TARGET.read_text())
        contract = data["droidspaces_contract"]
        self.assertEqual(set(contract), {
            "source_commit", "document", "kmi_patch", "policy", "config_groups",
            "source_capabilities", "symbol_mappings"})
        self.assertEqual(contract["source_commit"], data["dependencies"]["droidspaces"])
        from tools import gki_6_6_contract
        # Exact current document identity comes from its reviewed persisted plan.
        reviewed_plan = json.loads(REFRESH_EVIDENCE.read_text())
        gki_6_6_contract.validate_target(data, refresh_plan=reviewed_plan)
        self.assertEqual(contract["kmi_patch"], {
            "path": "Documentation/resources/kernel-patches/GKI/below-kernel-6.12/001.GKI-below-6.12-fix_sysvipc_kabi_6_7_8.patch",
            "sha256": "47fc945b2d73d9737d56c0f1c3a74cda0a95c30f9dc1b1abe546fa48940c4460",
            "kernel_series": "below-6.12",
            "kmi_generations": [6, 7, 8],
        })
        self.assertEqual(contract["policy"], {
            "requested_value": "y",
            "all_requests_built_in": True,
            "ordinary_abi_compare_bypass": False,
            "promotion_requires": "device boot/vendor-module and droidspaces-check validation",
            "build_evidence_claims_device_runtime_validation": False,
        })
        expected_nat6_groups = {
            **EXPECTED_DROIDSPACES_GROUPS,
            "gki_optional_recommended": sorted(
                EXPECTED_DROIDSPACES_GROUPS["gki_optional_recommended"] + [
                    "CONFIG_IP6_NF_NAT", "CONFIG_IP6_NF_TARGET_MASQUERADE"]),
        }
        expected_macvlan_groups = {
            **expected_nat6_groups,
            "gki_optional_recommended": sorted(
                expected_nat6_groups["gki_optional_recommended"] + ["CONFIG_MACVLAN"]),
        }
        reviewed_source = reviewed_plan["droidspaces_source_contract"]["new"]
        self.assertEqual(contract["document"], {
            key: reviewed_source["document"][key] for key in ("path", "sha256")})
        self.assertEqual(contract["document"]["path"], "Documentation/Kernel-Configuration.md")
        expected_groups = (expected_macvlan_groups if "CONFIG_MACVLAN" in
                           contract["config_groups"]["gki_optional_recommended"]
                           else expected_nat6_groups if "CONFIG_IP6_NF_NAT" in
                           contract["config_groups"]["gki_optional_recommended"]
                           else EXPECTED_DROIDSPACES_GROUPS)
        self.assertEqual(reviewed_source["projection"],
                         gki_6_6_contract.reviewed_document_projection(expected_groups))
        self.assertEqual(contract["config_groups"], expected_groups)
        self.assertEqual(contract["symbol_mappings"], EXPECTED_SYMBOL_MAPPINGS)
        self.assertEqual(contract["source_capabilities"], EXPECTED_SOURCE_CAPABILITIES)
        flattened = [item for group in contract["config_groups"].values() for item in group]
        self.assertEqual([len(contract["config_groups"][name]) for name in (
            "gki_required", "gki_optional_recommended")],
            [len(expected_groups[name]) for name in ("gki_required", "gki_optional_recommended")])
        self.assertEqual(len(flattened), sum(map(len, expected_groups.values())))
        self.assertEqual(len(flattened), len(set(flattened)))
        for excluded in ("CONFIG_CFS_BANDWIDTH", "CONFIG_CGROUP_PIDS", "CONFIG_BRIDGE_NETFILTER", "CONFIG_NF_TABLES"):
            self.assertNotIn(excluded, flattened)
        self.assertIn("CONFIG_IP_NF_TARGET_REJECT", flattened)
        self.assertNotIn(next(iter(contract["symbol_mappings"])), flattened)

    def test_canonical_daily_build_identity_and_calibration(self):
        data = json.loads(TARGET.read_text())
        self.assertEqual(data["build_identity"], refresh_tool.derived_build_identity(data))
        self.assert_valid_calibration(data["candidate_calibration"])
        self.assertIn(
            refresh_tool.calibration_state(data), {"pending", "frozen", "stale"}
        )
        self.assertEqual(data["build_profile"]["image_payloads"], ["Image"])

    def test_canonical_calibration_retained_after_sibling_advance(self):
        from tests import refresh_lifecycle_fixture as fixture
        from tests import test_refresh_android15_6_6_components as refresh_tests
        frozen = json.loads(TARGET.read_text())
        evidence = json.loads(REFRESH_EVIDENCE.read_text())
        old_pair = refresh_tool.reviewed_nomount(evidence)
        # Synthetic successor identity only; no module or calibration build.
        new_pair = copy.deepcopy(old_pair)
        new_pair.update(schema_version=3, commit="1" * 40, kernel_source_tree="2" * 40)
        code = str(int(old_pair["module_properties"]["versionCode"]) + 1)
        version = old_pair["module_properties"]["version"].split(" ")[0]
        name = f"NoMount-{version}-dev-{new_pair['commit'][:7]}-{code}"
        new_pair["module_properties"].update(
            version=f"{version} ({code}-{new_pair['commit'][:7]}-dev)", versionCode=code)
        new_pair["module_build"].update(
            head_sha=new_pair["commit"], head_branch="dev", workflow_path=".github/workflows/build.yml",
            workflow_name="build module", artifact_digest="sha256:" + new_pair["module_asset_sha256"])
        new_pair.update(
            module_artifact_name=name, module_asset_path=f"resources/nomount/{name}.zip",
            module_asset_url=f"https://nightly.link/maxsteeel/nomount/actions/runs/{new_pair['module_build']['run_id']}/{name}.zip")
        refresh_tool.nomount_contract.validate_contract(new_pair)
        pending = copy.deepcopy(frozen)
        pending["candidate_calibration"] = {
            "expected_compiled_config_sha256": "0" * 64,
            "observed_normal_image_sha256": "0" * 64,
            "source": refresh_tool.pending_calibration_source(pending, old_pair),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / ".github/config/android15-6.6.json"
            shared = target.with_name("nomount.json")
            plan = root / "reproducibility/android15-6.6-component-refresh.json"
            target.parent.mkdir(parents=True)
            plan.parent.mkdir()
            plan.write_text(json.dumps(evidence))
            with mock.patch(__name__ + ".TARGET", target), \
                    mock.patch(__name__ + ".REFRESH_EVIDENCE", plan), \
                    mock.patch.object(refresh_tool, "NOMOUNT_CONTRACT", shared), \
                    mock.patch.object(fixture.a15, "NOMOUNT_CONTRACT", shared), \
                    mock.patch.object(refresh_tests.tool, "NOMOUNT_CONTRACT", shared):
                for label, pair, data, state in (
                    ("pending before", old_pair, pending, "pending"),
                    ("pending after", new_pair, pending, "stale"),
                    ("frozen after", new_pair, frozen, "stale"),
                ):
                    with self.subTest(case=label):
                        shared.write_text(json.dumps(pair))
                        target.write_text(json.dumps(data))
                        refresh_tool.committed_component_contract(evidence, data)
                        self.assertEqual(refresh_tool.calibration_state(data), state)
                        self.test_canonical_daily_build_identity_and_calibration()
                        self.test_normalized_config_calibration_is_fail_closed()
                self.assertIs(fixture.a15, refresh_tests.tool)
                self.assertEqual(fixture.a15.nomount_identity(), new_pair)
                self.assertEqual(refresh_tool.calibration_state(frozen), "stale")
                # Execute the ordinary build's actual stale-rejection branch.
                guard = SCRIPT.read_text().split('case "$CALIBRATION_STATE" in', 1)[1].split('esac', 1)[0]
                rejected = subprocess.run(
                    ["bash", "-c", 'case "$CALIBRATION_STATE" in' + guard + 'esac'],
                    env=dict(os.environ, CALIBRATION_STATE="stale"), capture_output=True, text=True)
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn("build contract calibration is stale", rejected.stderr)
                for key, value in (
                    ("source", "malformed-pending"),
                    ("source", pending["candidate_calibration"]["source"] + "-altered"),
                    ("expected_compiled_config_sha256", "bad-hash"),
                    ("expected_compiled_config_sha256", "1" * 64),
                    ("observed_normal_image_sha256", "1" * 64),
                    ("unexpected", True),
                    ("recalibration_request", "altered"),
                    ("recalibration_request", refresh_tool.BUILD_CONTRACT_RECALIBRATION_REQUEST),
                ):
                    with self.subTest(key=key, value=value):
                        invalid = copy.deepcopy(pending)
                        invalid["candidate_calibration"][key] = value
                        target.write_text(json.dumps(invalid))
                        with self.assertRaises((AssertionError, refresh_tool.RefreshError)):
                            self.test_canonical_daily_build_identity_and_calibration()
                        with self.assertRaises(refresh_tool.RefreshError):
                            refresh_tool.calibration_state(invalid)



    def test_all_manifest_projects_are_frozen(self):
        data, _ = self.committed_component_contract()
        manifest = ROOT / data["resolved_manifest"]["path"]
        self.assertFalse(manifest.is_symlink())
        self.assertEqual(sha256(manifest), data["resolved_manifest"]["sha256"])
        projects = list(ET.parse(manifest).getroot().iter("project"))
        self.assertEqual(len(projects), 33)
        common = [p for p in projects if p.get("name") == "kernel/common" and p.get("path") == "common"]
        self.assertEqual(len(common), 1)
        self.assertEqual(common[0].get("revision"), data["selected_head_commit"])
        self.assertEqual(common[0].get("upstream"), "android15-6.6-lts")
        self.assertEqual(common[0].get("dest-branch"), "android15-6.6-lts")
        for project in projects:
            self.assertRegex(project.get("revision", ""), r"^[0-9a-f]{40}$")

    def test_host_manifest_ownership_rejects_unexpected_files_and_symlinks(self):
        validator = (ROOT / "tests/validate-host-build.sh").read_text()
        code = validator.split("<<'PYMANIFEST'\n", 1)[1].split("\nPYMANIFEST", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            workspace = pathlib.Path(directory)
            for source in [TARGET, REFRESH_EVIDENCE, *TARGET.parent.joinpath("manifests").iterdir()]:
                dest = workspace / source.relative_to(ROOT)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(source.read_bytes())
            env = dict(os.environ, PYTHONPATH=str(ROOT / "tools"))
            def run():
                return subprocess.run(["python3", "-c", code], cwd=workspace, env=env,
                                      capture_output=True, text=True)
            self.assertEqual(run().returncode, 0)
            extra = workspace / ".github/config/manifests/unexpected.xml"
            extra.write_text("unexpected")
            self.assertNotEqual(run().returncode, 0)
            extra.unlink()
            extra.symlink_to(TARGET)
            self.assertNotEqual(run().returncode, 0)

    def test_script_is_fail_closed_and_disk_backed(self):
        text = SCRIPT.read_text()
        self.assertIn("set -Eeuo pipefail", text)
        self.assertIn("trap cleanup EXIT", text)
        self.assertIn("BUILD_OWNED=0", text)
        self.assertLess(text.index("flock -n 9"), text.index("trap cleanup EXIT"))
        self.assertLess(text.index("BUILD_OWNED=1"), text.index("trap cleanup EXIT"))
        self.assertIn('[[ ! -e "$BUILD_ROOT" && ! -L "$BUILD_ROOT" ]]', text)
        self.assertIn('[[ ! -L "$LOCK_DIR" && ! -L "$LOCK_FILE" && ! -L "$BAZEL_CACHE" ]]', text)
        self.assertIn("flock", text)
        self.assertIn("df -P -T", text)
        self.assertIn("findmnt -no SOURCE,FSTYPE", text)
        self.assertIn("unsupported backing source rejected", text)
        self.assertIn("unsupported disk filesystem rejected", text)
        self.assertNotIn('overlay)', text)
        self.assertNotIn("TOOLCHAIN_CACHE_DIR", text)
        self.assertIn('require_free_space "$REPO_ROOT"', text)
        self.assertIn('require_free_space "$BAZEL_CACHE"', text)
        self.assertIn('export TMPDIR="$BUILD_ROOT/tmp"', text)
        self.assertNotIn('BUILD_ROOT="/tmp', text)
        self.assertNotIn("/dev/shm", text)
        self.assertIn('*)\n      echo "ERROR: unsupported disk filesystem rejected', text)
        self.assertIn('BUILD_ROOT="${GKI_BUILD_ROOT:-${HOST_CACHE_ROOT}/gki/gki-build-${CONFIG_KERNEL_VERSION}-lts-head-${CONFIG_SOURCE_SHORT}-r510928-fulllto}"', text)

    def test_droidspaces_exact_pin_is_compared_to_moving_main(self):
        text = SCRIPT.read_text()
        self.assertIn(
            "https://github.com/ravindu644/Droidspaces-OSS.git|refs/heads/main|$DROIDSPACES_COMMIT",
            text,
        )
        self.assertIn(
            'clone_exact https://github.com/ravindu644/Droidspaces-OSS.git "$DROIDSPACES_COMMIT" "$DROIDSPACES_DIR"',
            text,
        )
        self.assertIn(
            'gki_6_6_contract.py" "${SOURCE_CONTRACT_ARGS[@]}" verify-pinned "$TARGET_CONFIG" "$DROIDSPACES_DIR"',
            text,
        )

    def test_script_verifies_exact_live_lts_branch_head_and_source_identity(self):
        text = SCRIPT.read_text()
        resolver = (ROOT / "tools/android15_6_6_release_resolver.py").read_text()
        self.assertIn("git -c credential.helper= -c http.extraheader= ls-remote --refs", text)
        self.assertIn('ls_remote_with_retry https://android.googlesource.com/kernel/common.git "$SOURCE_BRANCH_REF"', text)
        self.assertIn("--expected-branch-ref", text)
        self.assertIn("--expected-head", text)
        self.assertEqual(text.count("verify_component_freshness "), 3)
        self.assertIn('[[ "$SOURCE_MODE" == "pinned-live-lts-head"', text)
        self.assertIn('"$SOURCE_BRANCH_REF" == "refs/heads/android15-6.6-lts"', text)
        self.assertIn('"$SELECTED_HEAD_COMMIT" =~ ^[0-9a-f]{40}$', text)
        self.assertIn('"$BUILD_IDENTITY_SOURCE_SHORT" == "${SELECTED_HEAD_COMMIT:0:7}"', text)
        self.assertIn('"$PATCHLEVEL_BASELINE_TAG" == "android15-6.6.142_r00"', text)
        self.assertIn('"$KMI_GENERATION" == "8" && "$PAGE_SIZE_KIB" == "4"', text)
        self.assertIn("pinned Android15 LTS version/KMI/manifest boundary changed", text)
        self.assertIn("selected live LTS branch head advanced or changed", resolver)
        self.assertNotIn("family-latest", resolver)
        self.assertNotIn("refs/tags/", resolver)
        self.assertIn("--config-name < /dev/null", text)
        self.assertIn('CONFIG_MANIFEST_RELATIVE', text)
        self.assertIn("resolved-manifest.xml", text)
        self.assertIn('python3 "$REPO_ROOT/tools/verify_manifest_source.py"', text)
        self.assertIn("resolved project checkout mismatch",
                      (ROOT / "tools/verify_manifest_source.py").read_text())
        self.assertIn('MANIFEST_BRANCH="$(json_value manifest_branch)"', text)
        self.assertIn('MANIFEST_HEAD="$(json_value manifest_head)"', text)
        self.assertIn('-b "$MANIFEST_BRANCH"', text)
        self.assertIn('"^SUBLEVEL = ${KERNEL_SUBLEVEL}$"', text)
        self.assertIn('KERNEL_RELEASE="$(json_value build_identity.kernel_release)"', text)
        self.assertIn('SELECTED_SOURCE_DATE_EPOCH="$(json_value source_date_epoch)"', text)
        self.assertIn('SELECTED_SOURCE_DATE_ISO8601="$(json_value source_date_iso8601)"', text)
        self.assertIn('date -u -d "@${SOURCE_DATE_EPOCH}"', text)

    def test_repo_launcher_transports(self):
        source = SCRIPT.read_text()
        if "download_repo_launcher() {" in source:
            body = ("download_repo_launcher() {" + source.split("download_repo_launcher() {", 1)[1]
                    .split("\n}\n", 1)[0] + "\n}\ndownload_repo_launcher\n")
            self.assertIn('download_repo_launcher\nexport PATH=', source)
        else:
            # Run against the original downloader to demonstrate the regression.
            body = source.split('REPO_LAUNCHER="$BUILD_ROOT/bin/repo"\n', 1)[1].split('export PATH=', 1)[0]
        payload = b"#!/bin/sh\necho 'repo launcher version 2.54'\n"
        pin = json.loads(TARGET.read_text())["repo_launcher"]["commit"]
        primary = f"https://gerrit.googlesource.com/git-repo/+/{pin}/repo?format=TEXT"
        mirror = f"https://raw.githubusercontent.com/GerritCodeReview/git-repo/{pin}/repo"
        cases = [("ok", "unused", True), ("503", "ok", True)]
        cases += [(mode, "unused", False) for mode in ("corrupt", "partial", "malformed", "empty")]
        cases += [("503", mode, False) for mode in ("corrupt", "partial", "empty", "503", "interrupted")]
        for first, second, success in cases:
            with self.subTest(primary=first, mirror=second), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                (root / "payload").write_bytes(payload)
                curl = root / "curl"
                curl.write_text(r'''#!/usr/bin/env python3
import base64, os, pathlib, sys
url = sys.argv[-1]
root = pathlib.Path(os.environ["CASE_ROOT"])
with (root / "calls").open("a") as stream:
    stream.write(url + "\n")
primary = "googlesource.com" in url
mode = os.environ["PRIMARY" if primary else "MIRROR"]
data = (root / "payload").read_bytes()
if mode == "503":
    print("curl: (22) HTTP 503", file=sys.stderr)
    sys.exit(22)
if mode in ("partial", "interrupted"): data = data[:12]
if mode == "corrupt": data = b"#!/bin/sh\ntouch " + str(root / "executed").encode() + b"\n"
if mode == "empty": data = b""
if primary: data = base64.b64encode(data)
if mode == "malformed": data = b"not base64!"
sys.stdout.buffer.write(data)
sys.exit(18 if mode == "interrupted" else 0)
''')
                curl.chmod(0o700)
                env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
                           CASE_ROOT=str(root), PRIMARY=first, MIRROR=second,
                           REPO_LAUNCHER=str(root / "repo"), REPO_LAUNCHER_COMMIT=pin,
                           REPO_LAUNCHER_SHA256=hashlib.sha256(payload).hexdigest())
                result = subprocess.run(["bash", "-euo", "pipefail", "-c", body],
                                        env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode == 0, success, result.stderr)
                self.assertEqual((root / "calls").read_text().splitlines(),
                                 [primary, mirror] if first == "503" else [primary])
                self.assertFalse((root / "executed").exists())
                if success:
                    self.assertEqual((root / "repo").read_bytes(), payload)
                    self.assertEqual(subprocess.check_output([str(root / "repo"), "version"], text=True).strip(),
                                     "repo launcher version 2.54")
                else:
                    self.assertFalse((root / "repo").exists())
                self.assertFalse((root / "repo.download").exists())

    def test_repo_bootstrap_generated_argv_disables_clone_bundles(self):
        text = SCRIPT.read_text()
        init = text[text.index('timeout 3m repo init \\\n'):text.index('\nif [[ -d "$KERNEL_CACHE/.repo"')]
        sync = next(line.strip() for line in text.splitlines() if 'timeout 50m repo sync ' in line)
        data, _ = self.committed_component_contract()
        header = ('set -Eeuo pipefail\n'
                  'timeout() { python3 -c \'import json,sys; print(json.dumps(sys.argv[1:]))\' "$@"; }\n'
                  'MANIFEST_BRANCH=' + shlex.quote(data['manifest_branch']) + '\n'
                  'REPO_LAUNCHER_COMMIT=' + shlex.quote(data['repo_launcher']['commit']) + '\n')
        result = subprocess.run(['bash', '-c', header + init + '\n' + sync],
                                capture_output=True, text=True, check=True)
        init_args, sync_args = map(json.loads, result.stdout.splitlines())
        self.assertEqual(init_args[:3], ['3m', 'repo', 'init'])
        self.assertEqual(sync_args[:3], ['50m', 'repo', 'sync'])
        self.assertEqual(init_args[init_args.index('-b') + 1], data['manifest_branch'])
        self.assertIn('--repo-rev=' + data['repo_launcher']['commit'], init_args)
        for args in (init_args, sync_args):
            self.assertEqual(args.count('--no-clone-bundle'), 1)
        self.assertNotIn("6.6.139", text)
        self.assertNotIn("2026-07_r4", text)
        self.assertNotIn("6.6.102", text)
        self.assertNotIn("2025-10_r7", text)

    def test_two_performance_patches_are_pinned_applied_and_recorded(self):
        data = json.loads(TARGET.read_text())
        expected = [
            {
                "path": "common/mem_opt_prefetch.patch",
                "sha256": "da6572571b56afe8d6d0aac34727a362770bfbd32359e2fd13b1c00be2063ee4",
                "application_mode": "direct",
            },
            {
                "path": "common/clear_page_16bytes_align.patch",
                "sha256": "a4058de7b35494e88d58e5b74142fecde8c15d81bd0bf5307544b01225ce9bcc",
                "application_mode": "android15-6.6-symbol-port",
            },
        ]
        self.assertEqual(data["build_profile"]["performance_patches"], expected)

        text = SCRIPT.read_text()
        self.assertIn("build_profile.performance_patches.0.path", text)
        self.assertIn("build_profile.performance_patches.0.sha256", text)
        self.assertIn("build_profile.performance_patches.0.application_mode", text)
        self.assertIn("build_profile.performance_patches.1.path", text)
        self.assertIn("build_profile.performance_patches.1.sha256", text)
        self.assertIn("build_profile.performance_patches.1.application_mode", text)
        self.assertIn("performance patch identity mismatch", text)
        self.assertIn('apply_patch_exact "$COMMON_DIR" "$PREFETCH_PATCH"', text)
        self.assertIn('apply_clear_page_alignment_port "$COMMON_DIR" "$ALIGN_PATCH"', text)
        self.assertIn('SYM_FUNC_START(__pi_clear_page)', text)
        self.assertIn('clear_page alignment port target mismatch', text)
        self.assertLess(text.index('apply_patch_exact "$COMMON_DIR" "$PREFETCH_PATCH"'), text.index('apply_clear_page_alignment_port "$COMMON_DIR" "$ALIGN_PATCH"'))
        self.assertLess(text.index('apply_clear_page_alignment_port "$COMMON_DIR" "$ALIGN_PATCH"'), text.index("git -C \"$COMMON_DIR\" add -A"))
        self.assertIn('"performance_patches": [', text)
        self.assertIn('"application_mode": os.environ["PREFETCH_PATCH_MODE"]', text)
        self.assertIn('"application_mode": os.environ["ALIGN_PATCH_MODE"]', text)
        self.assertNotIn('"performance_patches": False', text)

    def test_candidate_manifest_is_restored_after_cache_seed(self):
        text = SCRIPT.read_text()
        cache_seed = text.index("CACHE_SEED")
        restore = text.index("install_pinned_manifest", cache_seed)
        self.assertLess(text.index('rsync -a --delete "$KERNEL_CACHE/" "$KERNEL_DIR/"'), restore)
        self.assertLess(restore, text.index("if verify_resolved_manifest; then"))

    def test_script_builds_and_packages_exactly_one_image(self):
        text = SCRIPT.read_text()
        self.assertEqual(text.count("tools/bazel build"), 1)
        self.assertIn("//common:kernel_aarch64/Image", text)
        self.assertIn("build.config.gki.aarch64", text)
        self.assertIn("POST_DEFCONFIG_CMDS=true", text)
        self.assertNotIn("check_defconfig", text)
        self.assertIn("CONFIG_CIFS_XATTR=y", text)
        self.assertNotIn("CONFIG_CIFS_XATTR=ys", text)
        self.assertNotIn("kernel/module/version.c", text)
        self.assertNotIn("Bypass" + "-Image", text)
        self.assertNotIn("bypass" + ".patch", text)
        self.assertIn('image_payloads != ["Image"]', text)
        self.assertIn("KBUILD_BUILD_TIMESTAMP", text)
        self.assertIn('KSUN_VERSION="$(json_value kernelsu_identity.version)"', text)
        self.assertIn('KSUN_TAG="$(json_value kernelsu_identity.tag)"', text)
        self.assertNotIn("sed -i '/test -f \\.git\\/shallow", text)
        self.assertIn('clone_exact_full https://github.com/vc-teahouse/Baseband-guard.git', text)
        bbg_clone = text.index('clone_exact_full https://github.com/vc-teahouse/Baseband-guard.git')
        bbg_attest = text.index('python3 "$BBG_CONTRACT_TOOL" verify-source', bbg_clone)
        self.assertNotIn('Baseband-guard/Makefile', text[bbg_attest:])
        self.assertIn("CONFIG_ARM64_4K_PAGES=y", text)
        self.assertIn("CONFIG_ARM64_16K_PAGES", text)
        self.assertIn("CONFIG_KSU=y", text)
        self.assertIn("CONFIG_KSU_SUSFS=y", text)
        self.assertIn("CONFIG_BBG=y", text)
        self.assertIn("CONFIG_DEBUG_INFO_BTF=y", text)
        self.assertIn('"# CONFIG_DEFAULT_BBR is not set",', text)
        self.assertIn('"CONFIG_DEFAULT_BBR3=y",', text)
        self.assertIn("'CONFIG_DEFAULT_TCP_CONG=\"bbr3\"',", text)
        networking = text[
            text.index("# Wild networking profile"):
            text.index("# DroidSpaces KMI-generation")
        ]
        self.assertIn("CONFIG_TCP_CONG_BBR=y", networking)
        self.assertIn("set_config CONFIG_TCP_CONG_BBR3 y", networking)
        self.assertIn("disable_config CONFIG_DEFAULT_BBR", networking)
        self.assertIn("set_config CONFIG_DEFAULT_BBR3 y", networking)
        self.assertIn(
            "set_config CONFIG_DEFAULT_TCP_CONG '\"bbr3\"'", networking
        )
        self.assertNotIn("CONFIG_DEFAULT_BBR=y", networking)
        self.assertNotIn('CONFIG_DEFAULT_TCP_CONG="bbr"', networking)

    def test_run_scoped_signing_key_is_reused_without_publication(self):
        text = SCRIPT.read_text()
        self.assertIn('SIGNING_KEY_CACHE="$BAZEL_CACHE/.gki-run-signing-key.pem"', text)
        self.assertIn('prepare_run_signing_key() {', text)
        self.assertEqual(text.count('prepare_run_signing_key\n'), 1)
        self.assertLess(text.index('prepare_run_signing_key\n'), text.index('git -C "$COMMON_DIR" add -A'))
        self.assertIn('openssl pkey -in "$SIGNING_KEY_CACHE" -noout', text)
        self.assertIn('openssl x509 -in "$SIGNING_KEY_CACHE" -noout', text)
        self.assertIn("-subj '/CN=Run scoped kernel key/'", text)
        self.assertIn("-addext 'keyUsage=digitalSignature'", text)
        self.assertIn("-addext 'authorityKeyIdentifier=keyid:always'", text)
        self.assertIn('openssl pkey -in "$SIGNING_KEY_CACHE" -pubout', text)
        self.assertIn('openssl x509 -in "$SIGNING_KEY_CACHE" -pubkey -noout', text)
        self.assertIn('local target="$COMMON_DIR/certs/run_signing_key.pem"', text)
        self.assertIn('install -m 600 "$SIGNING_KEY_CACHE" "$target"', text)
        self.assertIn('module_signing_key = "//common:certs/run_signing_key.pem"', text)
        self.assertIn('git -C "$COMMON_DIR" check-ignore -q certs/run_signing_key.pem', text)
        self.assertIn('private_output = \'            "certs/signing_key.pem",\\n\'', text)
        self.assertIn('Kleaf still exports the generated private key', text)
        self.assertNotIn('signing_key.pem', text[text.index('export OUTPUT_PROVENANCE'):])

        start = text.index('prepare_run_signing_key() {')
        end = text.index('\n}\n\n', start) + 2
        function = text[start:end]
        root = pathlib.Path(os.environ.get('GKI_TEST_DISK_ROOT', os.environ["TMPDIR"])) / f'gki-6.6-key-{uuid.uuid4().hex}'
        cache = root / 'cache'
        kernel = root / 'kernel'
        common = kernel / 'common'
        certs = common / 'certs'
        cache.mkdir(parents=True, mode=0o700)
        certs.mkdir(parents=True, mode=0o700)
        subprocess.run(['git', 'init', '-q', str(common)], check=True)
        repo_git = kernel / '.repo/projects/common.git'
        repo_git.parent.mkdir(parents=True)
        (common / '.git').rename(repo_git)
        (common / '.git').symlink_to('../.repo/projects/common.git')
        self.assertTrue((common / '.git').is_symlink())
        kleaf = kernel / 'build/kernel/kleaf/common_kernels.bzl'
        kleaf.parent.mkdir(parents=True)
        kleaf.write_text(
            'def fixture():\n'
            '    kernel_build(\n'
            '        name = name,\n'
            '        srcs = [name + "_sources"],\n'
            '        implicit_outs = [\n'
            '            "certs/signing_key.pem",\n'
            '            "certs/signing_key.x509",\n'
            '        ],\n'
            '        outs = outs,\n'
            '    )\n'
        )
        (certs / 'x509.genkey').write_text(
            '[ req ]\n'
            'default_bits = 2048\n'
            'distinguished_name = req_distinguished_name\n'
            'prompt = no\n'
            'string_mask = utf8only\n'
            'x509_extensions = myexts\n'
            '[ req_distinguished_name ]\n'
            'CN = Run scoped kernel key\n'
            '[ myexts ]\n'
            'basicConstraints=critical,CA:FALSE\n'
            'keyUsage=digitalSignature\n'
            'subjectKeyIdentifier=hash\n'
            'authorityKeyIdentifier=keyid\n'
        )

        def invoke():
            script = (
                'set -Eeuo pipefail\n'
                'die() { printf "ERROR: %s\\n" "$*" >&2; exit 1; }\n'
                f'BAZEL_CACHE={str(cache)!r}\n'
                'SIGNING_KEY_CACHE="$BAZEL_CACHE/.gki-run-signing-key.pem"\n'
                f'KERNEL_DIR={str(kernel)!r}\n'
                f'COMMON_DIR={str(common)!r}\n'
                'SIGNING_KEY_SHA256=""\n'
                + function
                + '\nprepare_run_signing_key\n'
                + 'printf "%s\\n" "$SIGNING_KEY_SHA256"\n'
            )
            return subprocess.run(['bash', '-c', script], text=True, capture_output=True)

        try:
            first = invoke()
            self.assertEqual(first.returncode, 0, first.stderr)
            key = cache / '.gki-run-signing-key.pem'
            target = certs / 'run_signing_key.pem'
            first_bytes = key.read_bytes()
            first_hash = first.stdout.strip()
            self.assertEqual(target.read_bytes(), first_bytes)
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)
            certificate = subprocess.run(
                ['openssl', 'x509', '-in', str(key), '-noout', '-text'],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            for marker in (
                'CA:FALSE', 'Digital Signature',
                'X509v3 Subject Key Identifier',
                'X509v3 Authority Key Identifier',
            ):
                self.assertIn(marker, certificate)
            key_public = subprocess.run(
                ['openssl', 'pkey', '-in', str(key), '-pubout'],
                check=True,
                capture_output=True,
            ).stdout
            cert_public = subprocess.run(
                ['openssl', 'x509', '-in', str(key), '-pubkey', '-noout'],
                check=True,
                capture_output=True,
            ).stdout
            self.assertEqual(key_public, cert_public)
            self.assertIn(
                'module_signing_key = "//common:certs/run_signing_key.pem"',
                kleaf.read_text(),
            )
            self.assertNotIn('"certs/signing_key.pem"', kleaf.read_text())
            self.assertIn('"certs/signing_key.x509"', kleaf.read_text())
            ignored = subprocess.run(
                ['git', '-C', str(common), 'check-ignore', '-q', 'certs/run_signing_key.pem']
            )
            self.assertEqual(ignored.returncode, 0)
            subprocess.run(['git', '-C', str(common), 'add', '-A'], check=True)
            tracked = subprocess.run(
                ['git', '-C', str(common), 'ls-files', 'certs/run_signing_key.pem'],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertEqual(tracked, '')

            target.unlink()
            second = invoke()
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(key.read_bytes(), first_bytes)
            self.assertEqual(target.read_bytes(), first_bytes)
            self.assertEqual(second.stdout.strip(), first_hash)

            target.unlink()
            exclude = common / '.git/info/exclude'
            exclude_bytes = exclude.read_bytes()
            redirected = root / 'redirected-exclude'
            redirected.write_bytes(b'must-survive\n')
            exclude.unlink()
            exclude.symlink_to(redirected)
            rejected_exclude = invoke()
            self.assertNotEqual(rejected_exclude.returncode, 0)
            self.assertEqual(redirected.read_bytes(), b'must-survive\n')
            self.assertFalse(target.exists())
            exclude.unlink()
            exclude.write_bytes(exclude_bytes)

            info = common / '.git/info'
            info_real = common / '.git/info.real'
            info.rename(info_real)
            info_redirect = root / 'info-redirect'
            info_redirect.mkdir()
            info.symlink_to(info_redirect, target_is_directory=True)
            rejected_info = invoke()
            self.assertNotEqual(rejected_info.returncode, 0)
            self.assertFalse(target.exists())
            info.unlink()
            info_real.rename(info)

            key.unlink()
            key.symlink_to(certs / 'x509.genkey')
            rejected = invoke()
            self.assertNotEqual(rejected.returncode, 0)
            self.assertFalse(target.exists())
        finally:
            shutil.rmtree(root)

    def test_live_git_probes_use_bounded_retry(self):
        text = SCRIPT.read_text()
        quote = chr(34)
        start = text.index("ls_remote_with_retry() {")
        end = text.index("\n}\n\nverify_component_freshness()", start)
        retry = text[start:end]
        self.assertIn("local attempt=1 output status", retry)
        self.assertIn("while true; do", retry)
        self.assertIn("timeout 90s git -c credential.helper= -c http.extraheader= ls-remote --refs", retry)
        self.assertIn("test " + quote + "$attempt" + quote + " -lt 5 || return " + quote + "$status" + quote, retry)
        self.assertIn("sleep 30", retry)
        self.assertIn("attempt=$((attempt + 1))", retry)
        self.assertEqual(text.count("spec=" + quote + "$(ls_remote_with_retry " + quote + "$url" + quote + " " + quote + "$ref" + quote + ")" + quote), 1)
        self.assertIn("ls_remote_with_retry https://android.googlesource.com/kernel/common.git " + quote + "$SOURCE_BRANCH_REF" + quote, text)

    def test_script_consumes_contract_structurally_and_preserves_abi_gates(self):
        text = SCRIPT.read_text()
        validate = 'python3 "$REPO_ROOT/tools/gki_6_6_contract.py" "${SOURCE_CONTRACT_ARGS[@]}" validate "$TARGET_CONFIG"'
        requests = 'python3 "$REPO_ROOT/tools/gki_6_6_contract.py" "${SOURCE_CONTRACT_ARGS[@]}" requests "$TARGET_CONFIG"'
        verify = 'python3 "$REPO_ROOT/tools/gki_6_6_contract.py" "${SOURCE_CONTRACT_ARGS[@]}" verify-pinned "$TARGET_CONFIG" "$DROIDSPACES_DIR"'
        verify_source = 'python3 "$REPO_ROOT/tools/gki_6_6_contract.py" "${SOURCE_CONTRACT_ARGS[@]}" verify-source "$TARGET_CONFIG" "$COMMON_DIR"'
        self.assertIn(validate, text)
        self.assertIn(requests, text)
        self.assertIn(verify, text)
        self.assertIn(verify_source, text)
        self.assertLess(text.index(validate), text.index("verify_component_freshness pre_build"))
        self.assertLess(text.index(verify), text.index('apply_patch_exact "$COMMON_DIR" "$DROIDSPACES_KMI_PATCH"'))
        self.assertLess(text.index(requests), text.index('git -C "$COMMON_DIR" add -A'))
        self.assertLess(text.index(verify_source), text.index('git -C "$COMMON_DIR" add -A'))
        self.assertLess(text.index(verify_source), text.index("tools/bazel build"))
        self.assertIn("while IFS=$'\\t' read -r group symbol value", text)
        self.assertIn('set_config "$symbol" "$value"', text)
        self.assertIn("CONFIG_BINFMT_MISC CONFIG_BINFMT_SCRIPT CONFIG_BINFMT_ELF", text)
        self.assertIn('"abi_compare_bypass": False', text)

    def test_script_passes_target_and_repository_identity_to_compiled_inventory(self):
        text = SCRIPT.read_text()
        self.assertIn(
            'compiled-config-inventory.py" "$image" "$OUTPUT_CONFIG" '
            '"$TARGET_CONFIG" "$REPOSITORY_COMMIT" "$COMMON_DIR"',
            text,
        )
        self.assertLess(text.index("extract_and_verify_config"), text.index("CONFIG_SHA256="))

    def test_normalized_config_calibration_is_fail_closed(self):
        data = json.loads(TARGET.read_text())

        def assert_supported(candidate):
            calibration = candidate["candidate_calibration"]
            self.assert_valid_calibration(calibration)
            state = refresh_tool.calibration_state(candidate)
            if state == "frozen":
                canonical_source = "forgejo-run-579-commit-7c41d4ecbc593b29f486e780fcbd8aa171e21cd1"
                if calibration["source"] == canonical_source:
                    self.assertEqual(calibration, {
                        "expected_compiled_config_sha256": "836005683a91a76334d35cc15de6052efa15f7f661a7f07b431633be7b3b6dd1",
                        "observed_normal_image_sha256": "be81f1c65e84deb47005e2ddb8e79bbabbeac108c82c0b06832ae4fde6305283",
                        "source": canonical_source,
                    })
                else:
                    self.assertRegex(
                        calibration["source"],
                        r"^forgejo-refresh-run-[0-9]+-commit-[0-9a-f]{40}$",
                    )
                    evidence = json.loads(REFRESH_EVIDENCE.read_text())
                    refresh_tool.committed_component_contract(evidence, candidate)
            elif state == "pending":
                self.assertEqual(calibration, {
                    "expected_compiled_config_sha256": "0" * 64,
                    "observed_normal_image_sha256": "0" * 64,
                    "source": refresh_tool.pending_calibration_source(candidate),
                })
                # Pending zeros are valid only for the exact committed candidate
                # bound to the complete generated refresh evidence.
                evidence = json.loads(REFRESH_EVIDENCE.read_text())
                refresh_tool.committed_component_contract(evidence, candidate)
            elif state == "stale":
                if "recalibration_request" in calibration:
                    self.assertIn(
                        calibration["recalibration_request"],
                        (refresh_tool.BUILD_CONTRACT_RECALIBRATION_REQUEST, "android15-6.6-wild-default-identity-v1"),
                    )
                    self.assertNotEqual(calibration["expected_compiled_config_sha256"], "0" * 64)
                    self.assertNotEqual(calibration["observed_normal_image_sha256"], "0" * 64)
                else:
                    evidence = json.loads(REFRESH_EVIDENCE.read_text())
                    pair = refresh_tool.reviewed_nomount(evidence)
                    self.assertNotEqual(pair, refresh_tool.nomount_identity())
                    refresh_tool.committed_component_contract(evidence, candidate)
                    self.assertIn(refresh_tool.calibration_state(candidate, nomount=pair),
                                  {"pending", "frozen"})
            else:
                self.fail(f"unexpected calibration state: {state}")

        assert_supported(data)
        refreshed = json.loads(json.dumps(data))
        refreshed["candidate_calibration"] = {
            "expected_compiled_config_sha256": "1" * 64,
            "observed_normal_image_sha256": "2" * 64,
            "source": "forgejo-refresh-run-477-commit-" + "3" * 40,
        }
        assert_supported(refreshed)

        text = SCRIPT.read_text()
        self.assertNotIn("candidate_calibration.expected_normal_image_sha256", text)
        self.assertIn("candidate_calibration.expected_compiled_config_sha256", text)
        self.assertIn("candidate_calibration.observed_normal_image_sha256", text)
        self.assertIn("candidate_calibration.source", text)
        self.assertIn("official Clang 18 Full LTO calibration required", text)
        self.assertIn("image=$NORMAL_IMAGE_SHA256", text)
        self.assertIn("config=$CONFIG_SHA256", text)
        self.assertIn("calibration_source=$CONFIG_CALIBRATION_SOURCE", text)
        self.assertLess(text.index('CONFIG_SHA256="$('), text.index("official Clang 18 Full LTO calibration required"))
        self.assertLess(text.index("official Clang 18 Full LTO calibration required"), text.index("export OUTPUT_ZIP SOURCE_DATE_EPOCH"))
        self.assertIn('"compiled_config_calibration": {', text)
        self.assertIn('"actual_normal_image_sha256": os.environ["NORMAL_IMAGE_SHA256"]', text)
        self.assertIn('"observed_normal_image_sha256": os.environ["OBSERVED_NORMAL_IMAGE_SHA256"]', text)
        self.assertIn('"expected_config_sha256": os.environ["EXPECTED_CONFIG_SHA256"]', text)
        self.assertIn('"actual_config_sha256": os.environ["CONFIG_SHA256"]', text)
        self.assertIn('"source": os.environ["CONFIG_CALIBRATION_SOURCE"]', text)
        self.assertIn('python3 - "$GKI_REFRESH_PLAN_FILE" "$REPO_ROOT"', text)
        self.assertIn('["git", "-C", sys.argv[2], "rev-parse", "HEAD"]', text)
        self.assertNotIn('subprocess.check_output(["git", "rev-parse", "HEAD"]', text)

    def test_frozen_calibration_contract_is_accepted(self):
        data = json.loads(TARGET.read_text())
        data["candidate_calibration"] = {
            "expected_compiled_config_sha256": "1" * 64,
            "observed_normal_image_sha256": "2" * 64,
            "source": "forgejo-refresh-run-123456-commit-" + "a" * 40,
            "build_epoch": 1788582000,
        }
        self.assert_valid_calibration(data["candidate_calibration"])
        refresh_tool.refresh_source_contract.gki.validate_target(data)

    def test_wild_timestamp_shell_uses_one_capture_for_all_build_dates(self):
        text = SCRIPT.read_text()
        capture = text.split("# Direct builds use the validated monthly build epoch.", 1)[1].split("\n", 1)[1].split('if [[ "$SOURCE_ONLY" == 0 ]]', 1)[0]
        dates = text.split('FIXED_GIT_DATE="', 1)[1].split('if [[ "$SOURCE_ONLY" == 1 ]]', 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / '.github/config/android15-6.6.json'
            target.parent.mkdir(parents=True)
            target.write_text(json.dumps({'os_patch_level': '2025-10'}))
            command = capture + 'FIXED_GIT_DATE="' + dates + "python3 -c 'import os,json; print(json.dumps({k:os.environ[k] for k in (\"SOURCE_DATE_EPOCH\", \"KBUILD_BUILD_TIMESTAMP\", \"GIT_AUTHOR_DATE\", \"GIT_COMMITTER_DATE\")}))'"
            locales = subprocess.check_output(['locale', '-a'], text=True).splitlines()
            environments = [{}] + [{'LC_ALL': name} for name in locales
                                   if name not in ('C', 'POSIX') and not name.startswith('C.')]
            for locale_env in environments:
                with self.subTest(locale=locale_env.get('LC_ALL', 'inherited')):
                    result = subprocess.run(['bash', '-euo', 'pipefail', '-c', command],
                        env={**{k: v for k, v in os.environ.items() if not k.startswith('GKI_RELEASE_')},
                             **locale_env, 'REPO_ROOT': str(ROOT), 'TARGET_CONFIG': str(target), 'SOURCE_ONLY': '0'},
                        capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    values = json.loads(result.stdout)
                    self.assertEqual(values['SOURCE_DATE_EPOCH'], '1759638000')
                    self.assertEqual(values['KBUILD_BUILD_TIMESTAMP'], 'Sun Oct 05 04:20:00 UTC 2025')
                    self.assertEqual(values['GIT_AUTHOR_DATE'], '2025-10-05T04:20:00Z')
                    self.assertEqual(values['GIT_COMMITTER_DATE'], values['GIT_AUTHOR_DATE'])
        self.assertEqual(text.count('print(wild_build_epoch('), 1)

    def test_calibration_contract_rejects_nonexact_shape(self):
        valid = {
            "expected_compiled_config_sha256": "1" * 64,
            "observed_normal_image_sha256": "2" * 64,
            "source": "forgejo-refresh-run-123456-commit-" + "a" * 40,
        }
        for mutate in (
            lambda calibration: calibration.update(unexpected="value"),
        ):
            calibration = dict(valid)
            mutate(calibration)
            with self.subTest(calibration=calibration), self.assertRaises(AssertionError):
                self.assert_valid_calibration(calibration)

    def test_exact_official_clang_fulllto_is_requested_verified_and_recorded(self):
        data = json.loads(TARGET.read_text())
        self.assertEqual(data["official_toolchain"].get("name"), "clang-r510928")
        self.assertEqual(data["build_profile"].get("lto_mode"), "full")

        text = SCRIPT.read_text()
        self.assertIn(
            'ARTIFACT="$(json_value build_identity.artifact_stem)"',
            text,
        )
        self.assertIn('LTO_MODE="$(json_value build_profile.lto_mode)"', text)
        self.assertIn('[[ "$LTO_MODE" == "full" ]]', text)
        self.assertEqual(text.count('--lto="$LTO_MODE"'), 1)
        for required in (
            '"CONFIG_LTO=y"',
            '"CONFIG_LTO_CLANG=y"',
            '"CONFIG_LTO_CLANG_FULL=y"',
            '"# CONFIG_LTO_CLANG_THIN is not set"',
            '"# CONFIG_LTO_NONE is not set"',
        ):
            self.assertIn(required, text)
        self.assertIn(
            'forbidden = (\n'
            '    "CONFIG_LTO_NONE=y",\n'
            '    "CONFIG_LTO_CLANG_THIN=y",\n'
            '    "CONFIG_DEFAULT_BBR=y",\n'
            "    'CONFIG_DEFAULT_TCP_CONG=\"bbr\"',\n"
            ')',
            text,
        )
        self.assertIn('"lto_mode": os.environ["LTO_MODE"]', text)

        inventory = (ROOT / "tools/compiled-config-inventory.py").read_text()
        for symbol in (
            '"CONFIG_LTO_NONE"',
            '"CONFIG_LTO_CLANG"',
            '"CONFIG_LTO_CLANG_THIN"',
            '"CONFIG_LTO_CLANG_FULL"',
        ):
            self.assertIn(symbol, inventory)

    def test_exact_official_clang_is_verified_and_recorded(self):
        data = json.loads(TARGET.read_text())
        self.assertEqual(
            data["official_toolchain"],
            {
                "name": "clang-r510928",
                "selection": "manifest-prebuilt",
                "source_repository_commit": "62dc563017359bca29c4a08f5f27d8ecae763462",
                "toolchain_tree": "59e32846f81c481717f686f631936c12b3ce3445",
                "llvm_commit": "477610d4d0d988e69dbc3fae4fe86bff3f07f2b5",
                "clang_sha256": "dc739fc44bb889146bd47732912cad457200af7de7c2fb5a7509b7a9974d6d67",
                "clang_binary_sha256": "76a620d8177fb973af7470a54d3b57f328e8dc1693d6017dab0d1496435fe271",
                "lld_sha256": "27fdf99341929eab1f615a3172169b8dadd117b76a05b0abfa0a21873d1626a0",
                "clang_version": "Android (11368308, +pgo, +bolt, +lto, +mlgo, based on r510928) clang version 18.0.0 (https://android.googlesource.com/toolchain/llvm-project 477610d4d0d988e69dbc3fae4fe86bff3f07f2b5)",
                "lld_version": "LLD 18.0.0 (compatible with GNU linkers)"
            },
        )

        text = SCRIPT.read_text()
        for key in (
            "official_toolchain.name",
            "official_toolchain.selection",
            "official_toolchain.source_repository_commit",
            "official_toolchain.llvm_commit",
            "official_toolchain.toolchain_tree",
            "official_toolchain.clang_sha256",
            "official_toolchain.lld_sha256",
            "official_toolchain.clang_version",
            "official_toolchain.lld_version",
        ):
            self.assertIn(key, text)
        self.assertIn("verify_official_toolchain()", text)
        self.assertIn('[[ "$TOOLCHAIN_NAME" == "clang-r510928"', text)
        self.assertIn("CLANG_VERSION=r510928", text)
        self.assertIn("official compiler selector changed", text)
        self.assertIn("official compiler registration changed", text)
        self.assertIn('"$toolchain_root/bin/clang" --version', text)
        self.assertIn('"$toolchain_root/bin/ld.lld" --version', text)
        self.assertNotIn("official clang-r510928 compiler is absent from kernel banner", text)
        self.assertIn('"compiler_identity": compiled_inventory["compiler_identity"]', text)
        self.assertIn('"selected_linker": {', text)
        self.assertLess(text.index('KERNEL_BANNER="$('), text.index("official Clang 18 Full LTO calibration required"))
        self.assertIn('"artifact_status": "official-toolchain-candidate"', text)
        self.assertIn('"official_toolchain": {', text)
        self.assertNotIn("experimental_toolchain", text)
        self.assertNotIn("GKI-toolchain-cache", text)
        self.assertNotIn("prepare_experimental_toolchain", text)
        self.assertNotIn("build_file_compatibility", text)

    def test_script_emits_verifiable_artifact_and_provenance(self):
        text = SCRIPT.read_text()
        self.assertIn("compiled-config-inventory.py", text)
        self.assertIn("provenance.json", text)
        self.assertIn("ZIP_METHOD_DEFLATED = 8", text)
        self.assertIn("ZIP_COMPRESSION_LEVEL = 9", text)
        self.assertIn("zlib.compressobj(ZIP_COMPRESSION_LEVEL, zlib.DEFLATED, -15)", text)
        self.assertIn("info.compress_type != zipfile.ZIP_DEFLATED", text)
        self.assertNotIn("ZIP_METHOD_STORED", text)
        self.assertNotIn("zipfile.ZIP_STORED", text)
        self.assertIn("canonical_mode", text)
        self.assertNotIn("source.stat().st_mode", text)
        self.assertIn("unzip -t", text)
        self.assertIn("sha256sum", text)
        self.assertIn("repository_commit", text)
        self.assertIn('"mode": os.environ["SOURCE_MODE"]', text)
        self.assertIn('"branch_ref": os.environ["SOURCE_BRANCH_REF"]', text)
        self.assertIn('"selected_head_commit": os.environ["SELECTED_HEAD_COMMIT"]', text)
        self.assertIn('"patchlevel_baseline": {', text)
        self.assertIn("normal_image_sha256", text)
        self.assertNotIn("bypass" + "_image_sha256", text)
        self.assertIn("package_sha256", text)
        self.assertIn('"resolved_manifest": {', text)
        self.assertIn('"manifest_branch": os.environ["MANIFEST_BRANCH"]', text)
        self.assertIn('"manifest_head": os.environ["MANIFEST_HEAD"]', text)
        self.assertIn('"repo_launcher": {', text)
        self.assertIn('cd "$KERNEL_DIR" && tools/bazel version', text)
        self.assertIn('image_payloads != ["Image"]', text)
        self.assertIn('"refresh_plan_sha256": os.environ["REFRESH_PLAN_SHA256"]', text)
        self.assertIn('"refresh_approval_sha256": os.environ["REFRESH_APPROVAL_SHA256"]', text)
        self.assertIn('"calibration_sha256": os.environ["CALIBRATION_EVIDENCE_SHA256"]', text)
        self.assertIn('"zip_method": "deflated"', text)
        self.assertIn('"zip_compression_level": 9', text)


    def test_provenance_carries_full_contract_observation_identity_and_candidate_policy(self):
        text = SCRIPT.read_text()
        self.assertIn('compiled_inventory = json.load(open(os.environ["OUTPUT_CONFIG"]', text)
        self.assertIn('"build_identity": compiled_inventory["build_identity"]', text)
        self.assertIn('"droidspaces_contract": compiled_inventory["droidspaces_contract"]', text)
        self.assertIn('"observed_compiled_config": compiled_inventory["observed_compiled_config"]', text)
        self.assertIn('"observed_source_capabilities": compiled_inventory["observed_source_capabilities"]', text)
        provenance_source = text.split('"source": {', 1)[1].split('"resolved_manifest": {', 1)[0]
        self.assertIn('"source_date_epoch": int(os.environ["SELECTED_SOURCE_DATE_EPOCH"])', provenance_source)
        self.assertIn('"source_date_iso8601": os.environ["SELECTED_SOURCE_DATE_ISO8601"]', provenance_source)
        self.assertIn('"promotion_requires": "device boot/vendor-module and droidspaces-check validation"', text)
        self.assertIn('"device_runtime_validated": False', text)
        self.assertIn('"network_and_container_status": "source-and-build-verified candidate"', text)
        self.assertIn('"abi_runtime_compatibility_validated": False', text)
        self.assertIn('"abi_compare_bypass": False', text)
        calibration_block = text.split('"kind": "android15-6.6-calibration"', 1)[1].split("terminal_reason", 1)[0]
        self.assertIn('"droidspaces_contract": config["droidspaces_contract"]', calibration_block)
        self.assertIn('"build_identity": config["build_identity"]', calibration_block)
        refresh = (ROOT / "tools/refresh_android15_6_6_components.py").read_text()
        self.assertIn('result.get("droidspaces_contract") != config["droidspaces_contract"]', refresh)
        self.assertIn('result.get("build_identity") != config["build_identity"]', refresh)


class ComponentFreshnessExecutionTests(unittest.TestCase):
    def invoke(self, component="nomount", response=None, failures=0, phase="pre_build", source=None, droidspaces_status=0, nomount_status=""):
        source = SCRIPT.read_text() if source is None else source
        config = json.loads(TARGET.read_text())
        nomount = json.loads((ROOT / ".github/config/nomount.json").read_text())
        rows = {name: [meta["url"], meta["ref"], config["dependencies"][name]] for name, meta in refresh_tool.COMPONENTS.items()}
        rows.update(kernelsu_tag=[config["kernelsu_official_sync"]["repository"], "refs/tags/" + config["kernelsu_identity"]["tag"], config["kernelsu_identity"]["tag_object"]],
                    nomount=[nomount["repository"], nomount["source_ref"], nomount["commit"]])
        with tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"]) as directory:
            root = pathlib.Path(directory)
            fixture = {"rows": list(rows.values()), "target": rows[component][:2], "response": response, "failures": failures}
            (root / "fixture.json").write_text(json.dumps(fixture))
            (root / "trace.jsonl").write_text("")
            (root / "git").write_text('''#!/usr/bin/python3
import json, os, pathlib, sys
root = pathlib.Path(os.environ["FIXTURE_ROOT"])
f = json.loads((root / "fixture.json").read_text())
args = sys.argv[1:]
assert args[:5] == ["-c", "credential.helper=", "-c", "http.extraheader=", "ls-remote"]
assert args[5] == "--refs"
assert sys.stdin.buffer.read() == b"", "probe consumed loop stdin"
previous = [json.loads(line) for line in (root / "trace.jsonl").read_text().splitlines()]
with (root / "trace.jsonl").open("a") as out: out.write(json.dumps(args[-2:]) + "\\n")
if args[-2:] == f["target"]:
    if previous.count(args[-2:]) < f["failures"]: sys.exit(42)
    if f["response"] is not None:
        sys.stdout.write(f["response"])
        sys.exit(0)
row, = [r for r in f["rows"] if r[:2] == args[-2:]]
print(row[2] + "\\t" + row[1])
''')
            (root / "git").chmod(0o700)
            (root / "sleep").write_text("#!/bin/sh\nexit 0\n")
            (root / "sleep").chmod(0o700)
            loaders = source[source.index("json_value() {"):source.index("resolve_official_tool() {")]
            start = source.index("component_freshness_failure() {") if "component_freshness_failure() {" in source else source.index("ls_remote_with_retry() {")
            functions = source[start:source.index("\nclone_exact() {")]
            assignments = source[source.index('KERNEL_PATCHES_COMMIT="$(json_value'):source.index('NOMOUNT_KERNEL_SOURCE_TREE="$(json_value')]
            script = "set -Eeuo pipefail\n" + loaders + assignments + functions + '''
python3() {
  if [[ "$1" == */kernelsu_official_freshness.py ]]; then
    [[ "$*" == *"--phase $PHASE"* && "$*" == *"--family android15"* ]] || return 1
    printf 'KernelSU consumed proof checked\\n'
  elif [[ "$1" == */droidspaces_semantic_freshness.py ]]; then
    [[ "$2" == --workspace && "$3" == "$REPO_ROOT" && "$4" == --live && "$5" =~ ^[0-9a-f]{40}$ ]] || return 1
    printf 'DroidSpaces consumed proof checked %s\\n' "$5"
    return "$DROIDSPACES_STATUS"
  elif [[ "$1" == */nomount_refresh.py ]]; then
    [[ "$2" == --contract && "$3" == "$NOMOUNT_CONTRACT" && "$4" == --live ]] || return 1
    printf 'NoMount consumed proof checked %s\\n' "$5"
    if [[ -n "$NOMOUNT_STATUS" ]]; then return "$NOMOUNT_STATUS"; fi
    command python3 "$@"
  else
    [[ "$2" == freshness ]]
  fi
}
verify_selected_lts_head() { printf 'LTS checked\\n'; }
url=sentinel ref=sentinel expected=sentinel actual=sentinel attempt=sentinel output=sentinel status=sentinel
verify_component_freshness "$PHASE"
[[ "$url:$ref:$expected:$actual:$attempt:$output:$status" == sentinel:sentinel:sentinel:sentinel:sentinel:sentinel:sentinel ]]
'''
            env = {**os.environ, "RELEASE_MODE": "rolling", "PATH": str(root) + ":/usr/bin:/bin", "FIXTURE_ROOT": str(root), "REPO_ROOT": str(ROOT), "BUILD_ROOT": str(root),
                   "TARGET_CONFIG": str(TARGET), "NOMOUNT_CONTRACT": str(ROOT / ".github/config/nomount.json"), "PHASE": phase, "DROIDSPACES_STATUS": str(droidspaces_status), "NOMOUNT_STATUS": str(nomount_status)}
            result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=15)
            trace = [json.loads(line) for line in (root / "trace.jsonl").read_text().splitlines()]
        return result, trace, rows

    def test_all_phases_preserve_stdin_loop_and_caller_state(self):
        for phase in ("pre_build", "post_compile", "pre_package"):
            result, trace, rows = self.invoke(phase=phase, failures=2)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(trace), 11)
            self.assertEqual(set(map(tuple, trace)), {tuple(row[:2]) for row in rows.values()})
            self.assertIn("LTS checked", result.stdout)
            self.assertIn("KernelSU consumed proof checked", result.stdout)

    def test_droidspaces_forward_proof_runs_and_fails_closed_at_all_three_phases(self):
        live = "e" * 40
        for phase in ("pre_build", "post_compile", "pre_package"):
            for status in (0, 1):
                result, _, _ = self.invoke("droidspaces", live + "\trefs/heads/main\n",
                                           phase=phase, droidspaces_status=status)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn("DroidSpaces consumed proof checked " + live, result.stdout)
                if status:
                    self.assertIn(f"phase={phase} component=droidspaces reason=drift", result.stderr)
                    self.assertNotIn("LTS checked", result.stdout)

    def test_nomount_semantic_proof_controls_all_three_phases(self):
        live = "007f933dfd17be68a7ca2ce7f7117eed78b084ef"
        for phase in ("pre_build", "post_compile", "pre_package"):
            for status in (0, 1):
                result, _, _ = self.invoke(response=live + "\trefs/heads/dev\n", phase=phase, nomount_status=status)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn("NoMount consumed proof checked " + live, result.stdout)
                if status:
                    self.assertIn(f"phase={phase} component=nomount reason=drift", result.stderr)
                    self.assertNotIn("LTS checked", result.stdout)

    def test_dev_collisions_drift_malformed_and_transport_are_distinct(self):
        # Official ancestry/tree/tag negatives use real Git in test_kernelsu_official_freshness.
        for component in ("kernelsu_base", "nomount"):
            _, _, rows = self.invoke(component)
            sha, ref = rows[component][2], rows[component][1]
            drift = ("0" if sha[0] != "0" else "1") + sha[1:]
            cases = [(drift + "\t" + ref + "\n", 0, "drift"), (None, 5, "transport")]
            cases += [(value, 0, "malformed") for value in ("", "secret-canary\n", sha + " " + ref + "\n", sha + "\trefs/heads/other\n", (sha + "\t" + ref + "\n") * 2)]
            for response, failures, reason in cases:
                with self.subTest(component=component, reason=reason, response=response):
                    result, trace, _ = self.invoke(component, response, failures)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"ERROR: component freshness: phase=pre_build component={component} reason={reason}", result.stderr)
                    self.assertNotIn("secret-canary", result.stderr)
                    self.assertNotIn("LTS checked", result.stdout)
                    self.assertEqual(trace.count(rows[component][:2]), 5 if failures else 1)



if __name__ == "__main__":
    unittest.main()
