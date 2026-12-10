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
import sys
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
WORKFLOW = ROOT / ".forgejo/workflows/build-gki-6.6.yml"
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
    pass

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

    def reviewed_plan(self):
        evidence = json.loads(REFRESH_EVIDENCE.read_text())
        if evidence.get('kind') == 'bakasu-migration-pending':
            from tools import bakasu_baseline
            from tests import refresh_lifecycle_fixture
            bakasu_baseline.validate_record(ROOT, 'android15-6.6', allow_pending=True)
            with self.assertRaisesRegex(ValueError, 'migration-pending'):
                bakasu_baseline.validate_record(ROOT, 'android15-6.6', allow_pending=False)
            return refresh_lifecycle_fixture.plan('a15')
        return evidence

    def committed_component_contract(self):
        data = json.loads(TARGET.read_text())
        refresh_tool.validate_config(data)
        return data, refresh_tool.committed_component_contract(self.reviewed_plan(), data)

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
        from tools import bakasu_contract
        try:
            state = bakasu_contract.calibration_state({'candidate_calibration': calibration})
        except ValueError as error:
            self.fail(str(error))
        if state == 'pending':
            self.assertEqual(calibration, refresh_tool.pending_calibration())
        else:
            self.assertEqual(calibration['status'], 'frozen')
            self.assertRegex(calibration['source'], r'^forgejo-refresh-run-[1-9][0-9]*-commit-[0-9a-f]{40}$')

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
        self.assertEqual(data["wild_updates_through_commit"], "222173a6397e27bcc6461d4600c3ecb5d8ac61da")
        self.assertEqual(data["wild_updates_through_date"], "2026-10-24")
        self.assertEqual(data["wild_release_reference"]["sha256"], "b1e1022f5ededf9ebb30cd8c8f2abb92c8ce264838908aad636ee5c6d1e7ad7c")
        self.assertEqual(data["repo_launcher"]["commit"], "97dc5c1bd9527c2abe2183b16a4b7ef037dc34a7")
        self.assertEqual(data["repo_launcher"]["sha256"], "6cba294d6218bbd4a1500598207b3979c752c7a122aef9429e4d7fef688833b5")
        identity = data["kernelsu_identity"]
        self.assertEqual(identity, component_contract["kernelsu_identity"])

    def test_all_moving_dependencies_are_pinned(self):
        data, component_contract = self.committed_component_contract()
        self.assertEqual(set(data["dependencies"]), {
            "kernel_patches", "anykernel3", "bakasu",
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
        reviewed_plan = self.reviewed_plan()
        from tools import refresh_android15_6_6_components as producer
        with tempfile.TemporaryDirectory() as directory:
            workspace = pathlib.Path(directory)
            with unittest.mock.patch.object(producer, 'NOMOUNT_CONTRACT', workspace / '.github/config/nomount.json'):
                pair = reviewed_plan['nomount']['new']
                for relative in ('build-gki-5.10.sh', 'build-gki-6.6.sh',
                                 '.github/config/android15-6.6.json',
                                 '.github/config/susfs-patches.json',
                                 data['resolved_manifest']['path']):
                    target = workspace / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(ROOT / relative, target)
                (workspace / '.github/config/nomount.json').write_text(json.dumps(pair))
                gki_6_6_contract.validate_target(data, refresh_plan=reviewed_plan, workspace=workspace)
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
        from tests.bakasu_producer_fixture import frozen_workspace
        from tools import refresh_android15_6_6_components as producer
        from tools import bakasu_baseline
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            frozen_workspace(root, 'a15')
            profile = root / '.github/config/android15-6.6.json'
            report = root / 'reproducibility/android15-6.6-component-refresh.json'
            approval = report.with_name('android15-6.6-component-refresh-approval.json')
            shared = profile.with_name('nomount.json')
            frozen = json.loads(profile.read_text())
            plan = json.loads(report.read_text())
            old = json.loads(shared.read_text())
            new = copy.deepcopy(old)
            new.update(commit='1' * 40, kernel_source_tree='2' * 40)
            code = str(int(old['module_properties']['versionCode']) + 1)
            version = old['module_properties']['version'].split(' ')[0]
            name = f"NoMount-{version}-dev-{new['commit'][:7]}-{code}"
            new['module_properties'].update(version=f"{version} ({code}-{new['commit'][:7]}-dev)", versionCode=code)
            new['module_build'].update(head_sha=new['commit'], head_branch='dev')
            new.update(module_artifact_name=name, module_asset_path=f'resources/nomount/{name}.zip',
                module_asset_url=f"https://nightly.link/maxsteeel/nomount/actions/runs/{new['module_build']['run_id']}/{name}.zip")
            producer.nomount_contract.validate_contract(new)
            before = report.read_bytes(), approval.read_bytes()
            with mock.patch.object(producer, 'NOMOUNT_CONTRACT', shared):
                bakasu_baseline.validate_record(root, 'android15-6.6', allow_pending=False)
                shared.write_text(json.dumps(new))
                for state in ('pending', 'frozen'):
                    data = copy.deepcopy(frozen)
                    if state == 'pending': data['candidate_calibration'] = producer.pending_calibration()
                    producer.committed_component_contract(plan, data)
                    self.assertEqual(producer.calibration_state(data), 'stale')
                    self.assertEqual(producer.calibration_state(data, nomount=old), state)
                with self.assertRaises((ValueError, RuntimeError)):
                    bakasu_baseline.validate_record(root, 'android15-6.6', allow_pending=False)
                self.assertEqual(before, (report.read_bytes(), approval.read_bytes()))
                for field, value in (('source', 'malformed'), ('build_epoch', True),
                                     ('expected_compiled_config_sha256', '0' * 64),
                                     ('observed_normal_image_sha256', '0' * 64),
                                     ('recalibration_request', 'removed-next-repair')):
                    bad = copy.deepcopy(frozen)
                    bad['candidate_calibration'][field] = value
                    with self.subTest(field=field), self.assertRaises(producer.RefreshError):
                        producer.calibration_state(bad)
            guard = SCRIPT.read_text().split('case "$CALIBRATION_STATE" in', 1)[1].split('esac', 1)[0]
            rejected = subprocess.run(['bash', '-c', 'case "$CALIBRATION_STATE" in' + guard + 'esac'],
                env=dict(os.environ, CALIBRATION_STATE='stale'), capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('build contract calibration is stale', rejected.stderr)

    pass

    pass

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
            from tests.bakasu_producer_fixture import frozen_workspace
            frozen_workspace(workspace, 'a12')
            frozen_workspace(workspace, 'a15')
            for source in TARGET.parent.joinpath("manifests").iterdir():
                dest = workspace / source.relative_to(ROOT)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(source.read_bytes())
            env = dict(os.environ, GKI_VALIDATION_FAMILY='android15-6.6')
            for name in ('PYTHONPATH', 'GKI_REFRESH_PLAN_FILE', 'GKI_REFRESH_PLAN_SHA256'):
                env.pop(name, None)
            code = f"import sys; sys.path.insert(0, {str(ROOT / 'tools')!r})\n" + code
            def run():
                return subprocess.run(["python3", "-c", code, "true"], cwd=workspace, env=env,
                                      capture_output=True, text=True)
            self.assertEqual((checked := run()).returncode, 0, checked.stderr)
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
        self.assertIn("GKI_TOOLCHAIN_CACHE_DIR", text)
        self.assertIn('require_free_space "$REPO_ROOT"', text)
        self.assertIn('require_free_space "$BAZEL_CACHE"', text)
        self.assertIn('export TMPDIR="$BUILD_ROOT/tmp"', text)
        self.assertNotIn('BUILD_ROOT="/tmp', text)
        self.assertNotIn("/dev/shm", text)
        self.assertIn('*)\n      echo "ERROR: unsupported disk filesystem rejected', text)
        self.assertIn('BUILD_ROOT="${GKI_BUILD_ROOT:-${HOST_CACHE_ROOT}/gki/gki-build-${CONFIG_KERNEL_VERSION}-lts-head-${CONFIG_SOURCE_SHORT}-zyc18-fulllto}"', text)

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
        self.assertLess(text.index('rsync -a --delete --exclude=/.repo/repo/ "$KERNEL_CACHE/" "$KERNEL_DIR/"'), restore)
        self.assertLess(restore, text.index("if verify_resolved_manifest; then"))

    def test_script_builds_and_packages_exactly_one_image(self):
        text = SCRIPT.read_text()
        self.assertEqual(text.count("tools/bazel --batch build"), 1)
        self.assertIn("//common:kernel_aarch64/Image", text)
        self.assertIn("build.config.gki.aarch64", text)
        self.assertIn("POST_DEFCONFIG_CMDS=true", text)
        self.assertNotIn("check_defconfig", text)
        self.assertIn("CONFIG_CIFS_XATTR=y", text)
        self.assertNotIn("CONFIG_CIFS_XATTR=ys", text)
        self.assertNotIn("kernel/module/version.c", text)
        self.assertNotIn(("Bypass" + "-Image"), text)
        self.assertNotIn(("bypass" + ".patch"), text)
        self.assertIn('image_payloads != ["Image"]', text)
        self.assertIn("KBUILD_BUILD_TIMESTAMP", text)
        self.assertIn('bakasu_contract.py', text)
        self.assertEqual(json.loads(TARGET.read_text())['kernelsu_identity'],
                         refresh_tool.bakasu_contract.workspace_profile(ROOT, 'android15')['kernelsu_identity'])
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
        self.assertLess(text.index(verify_source), text.index("tools/bazel --batch build"))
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

        self.assert_valid_calibration(data['candidate_calibration'])
        refresh_tool.committed_component_contract(self.reviewed_plan(), data)
        from tests.bakasu_producer_fixture import frozen_workspace
        with tempfile.TemporaryDirectory() as directory:
            workspace = pathlib.Path(directory)
            frozen_workspace(workspace, 'a15')
            frozen = json.loads((workspace / '.github/config/android15-6.6.json').read_text())
            self.assert_valid_calibration(frozen['candidate_calibration'])
            for field in ('expected_compiled_config_sha256', 'observed_normal_image_sha256'):
                bad = copy.deepcopy(frozen['candidate_calibration'])
                bad[field] = '0' * 64
                with self.subTest(field=field), self.assertRaises(AssertionError):
                    self.assert_valid_calibration(bad)

        text = SCRIPT.read_text()
        self.assertNotIn("candidate_calibration.expected_normal_image_sha256", text)
        self.assertIn("candidate_calibration.expected_compiled_config_sha256", text)
        self.assertIn("candidate_calibration.observed_normal_image_sha256", text)
        self.assertIn("candidate_calibration.source", text)
        inventory_source = (ROOT / 'tools/compiled-config-inventory.py').read_text()
        self.assertIn('gki_6_6_contract.verify_compiled_calibration(target, image_config)', inventory_source)
        self.assertLess(inventory_source.index('verify_compiled_calibration(target, image_config)'),
                        inventory_source.index('    inventory = {'))
        self.assertLess(text.index('extract_and_verify_config "$ANYKERNEL_DIR/Image"'),
                        text.index('tools/gki_archive_provenance.py'))
        from tools import gki_6_6_contract as gate
        raw = b'CONFIG_KSU=y\n'
        frozen['candidate_calibration']['expected_compiled_config_sha256'] = hashlib.sha256(raw).hexdigest()
        gate.verify_compiled_calibration(frozen, raw)
        with self.assertRaisesRegex(gate.ContractError, 'compiled config differs'):
            gate.verify_compiled_calibration(frozen, raw + b'CONFIG_NOMOUNT=n\n')
        # Execute the inventory CLI on actual embedded config bytes: mismatch
        # must fail before an inventory can become packaging authority.
        import gzip
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / '.github/config/android15-6.6.json'
            target.parent.mkdir(parents=True)
            target.write_text(json.dumps(frozen))
            image = root / 'Image'
            image.write_bytes(b'SUSFS_BUILD_IDENTITY=v2.2.0\0IKCFG_ST' +
                gzip.compress(raw + b'CONFIG_NOMOUNT=n\n') + b'IKCFG_ED')
            output = root / 'inventory.json'
            result = subprocess.run([sys.executable, str(ROOT / 'tools/compiled-config-inventory.py'),
                str(image), str(output), str(target), 'a' * 40, str(root)],
                capture_output=True, text=True, timeout=30)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('compiled config differs from frozen Baka calibration', result.stderr)
            self.assertFalse(output.exists())
        pending = copy.deepcopy(frozen)
        pending['candidate_calibration'] = refresh_tool.pending_calibration()
        gate.verify_compiled_calibration(pending, raw)
        self.assertIn('"compiled_config_calibration": {', text)
        self.assertIn('"actual_normal_image_sha256": os.environ["NORMAL_IMAGE_SHA256"]', text)
        self.assertIn('"observed_normal_image_sha256": os.environ["OBSERVED_NORMAL_IMAGE_SHA256"]', text)
        self.assertIn('"expected_config_sha256": os.environ["EXPECTED_CONFIG_SHA256"]', text)
        self.assertIn('"actual_config_sha256": os.environ["CONFIG_SHA256"]', text)
        self.assertIn('"source": os.environ["CONFIG_CALIBRATION_SOURCE"]', text)
        emitter = (ROOT / 'tools/bakasu_workflow.py').read_text()
        self.assertIn('refresh.load_bound_plan(plan_path, os.environ["GKI_REFRESH_PLAN_SHA256"])', emitter)
        self.assertIn('["git", "-C", str(root), "rev-parse", "HEAD"]', emitter)

    def test_frozen_calibration_contract_is_accepted(self):
        data = json.loads(TARGET.read_text())
        data["candidate_calibration"] = {
            "expected_compiled_config_sha256": "1" * 64,
            "observed_normal_image_sha256": "2" * 64,
            "source": "forgejo-refresh-run-123456-commit-" + "a" * 40,
            "build_epoch": 1788582000,
            "status": "frozen",
        }
        self.assert_valid_calibration(data["candidate_calibration"])
        refresh_tool.refresh_source_contract.gki.validate_target(data)

    pass

    def test_calibration_contract_rejects_nonexact_shape(self):
        valid = {
            "expected_compiled_config_sha256": "1" * 64,
            "observed_normal_image_sha256": "2" * 64,
            "source": "forgejo-refresh-run-123456-commit-" + "a" * 40,
            "build_epoch": 1788582000,
            "status": "frozen",
        }
        self.assert_valid_calibration(dict(valid))
        for mutate in (
            lambda calibration: calibration.update(unexpected="value"),
            lambda calibration: calibration.pop("status"),
            lambda calibration: calibration.pop("build_epoch"),
        ):
            calibration = dict(valid)
            mutate(calibration)
            with self.subTest(calibration=calibration), self.assertRaises(AssertionError):
                self.assert_valid_calibration(calibration)

    def test_exact_official_clang_fulllto_is_requested_verified_and_recorded(self):
        data = json.loads(TARGET.read_text())
        self.assertEqual(data["official_toolchain"].get("name"), "zyc-clang-18.0.0git-20240124")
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
            {'name': 'zyc-clang-18.0.0git-20240124', 'selection': 'frozen-overlay-at-common-clang-r510928-path', 'source_repository_commit': 'c6c5bc40dbcf6ecd98a0dc530aa774035e37b40b', 'llvm_commit': '3dea0aa8f4607888d0c32cd7a691d8090b1b73c7', 'asset_sha256': 'e81dce66254ec21b8d7fbbaea7d323a056f6ddee2790d629a22a819acad93e63', 'clang_sha256': 'b5503efa7d5a738eb95af3a60bfd59b580eb1a5324d721f8e064c40d11783697', 'lld_sha256': '744f3e46fe02a0ff882d9a69f1b20d67ee2d217df38070f018dd7b7c9d23d0b2', 'clang_version': 'ZyC clang version 18.0.0git (https://github.com/llvm/llvm-project 3dea0aa8f4607888d0c32cd7a691d8090b1b73c7)', 'lld_version': 'LLD 18.0.0 (compatible with GNU linkers)'},
        )

        text = SCRIPT.read_text()
        for key in (
            "official_toolchain.name",
            "official_toolchain.selection",
            "official_toolchain.source_repository_commit",
            "official_toolchain.llvm_commit",
            "official_toolchain.asset_sha256",
            "official_toolchain.clang_sha256",
            "official_toolchain.lld_sha256",
            "official_toolchain.clang_version",
            "official_toolchain.lld_version",
        ):
            self.assertIn(key, text)
        self.assertIn("prepare_frozen_zyc_toolchain()", text)
        self.assertIn('[[ "$TOOLCHAIN_NAME" == "zyc-clang-18.0.0git-20240124"', text)
        self.assertIn("CLANG_VERSION=r510928", text)
        self.assertIn("compiler overlay selector changed", text)
        self.assertIn("compiler overlay registration changed", text)
        overlay = (ROOT/'tools/zyc18_toolchain.py').read_text()
        self.assertIn("'--version'", overlay)
        self.assertIn('ZyC18 executable version mismatch', overlay)
        self.assertNotIn("official clang-r510928 compiler is absent from kernel banner", text)
        self.assertIn('"compiler_identity": compiled_inventory["compiler_identity"]', text)
        self.assertIn('"selected_linker": {', text)
        self.assertLess(text.index('extract_and_verify_config "$ANYKERNEL_DIR/Image"'),
                        text.index('tools/bakasu_workflow.py" emit'))
        self.assertIn('"artifact_status": "experimental-zyc-toolchain-candidate"', text)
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

    pass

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
        self.assertIn('tools/bakasu_workflow.py" emit', text)
        calibration_block = (ROOT / 'tools/bakasu_workflow.py').read_text()
        self.assertIn('"droidspaces_contract": profile["droidspaces_contract"]', calibration_block)
        self.assertIn('"build_identity": profile["build_identity"]', calibration_block)
        refresh = (ROOT / "tools/refresh_android15_6_6_components.py").read_text()
        self.assertIn('result.get("droidspaces_contract") != config["droidspaces_contract"]', refresh)
        self.assertIn('result.get("build_identity") != config["build_identity"]', refresh)


class ComponentFreshnessExecutionTests(unittest.TestCase):
    def invoke(self, component="nomount", response=None, failures=0, phase="pre_build", source=None, droidspaces_status=0, nomount_status=0):
        source = SCRIPT.read_text() if source is None else source
        config = json.loads(TARGET.read_text())
        nomount = json.loads((ROOT / ".github/config/nomount.json").read_text())
        rows = {name: [meta["url"], meta["ref"], config["dependencies"][name]] for name, meta in refresh_tool.COMPONENTS.items()}
        rows['bakasu'] = ['https://github.com/Baka-SU/BakaSU.git', 'refs/heads/main', config['dependencies']['bakasu']]
        rows.update(nomount=[nomount["repository"], nomount["source_ref"], nomount["commit"]])
        with tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"]) as directory:
            root = pathlib.Path(directory)
            fixture = {"rows": list(rows.values()), "target": rows[component][:2], "response": response, "failures": failures}
            (root / "fixture.json").write_text(json.dumps(fixture))
            (root / "trace.jsonl").write_text("")
            (root / "git").write_text('''#!/usr/bin/python3
import json, os, pathlib, sys
root = pathlib.Path(__file__).resolve().parent
f = json.loads((root / "fixture.json").read_text())
args = sys.argv[1:]
proof = args[:2] == ["ls-remote", "--refs"]
if proof:
    assert len(args) == 4
else:
    assert args[:6] == ["-c", "credential.helper=", "-c", "http.extraheader=", "ls-remote", "--refs"]
assert sys.stdin.buffer.read() == b"", "probe consumed loop stdin"
previous = [json.loads(line) for line in (root / "trace.jsonl").read_text().splitlines()]
if not proof:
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
            script = "set -Eeuo pipefail\nsleep(){ :; }\n" + loaders + assignments + functions + '''
python3() {
  if [[ "$1" == */bakasu_contract.py ]]; then
    [[ "$*" == *"--phase $PHASE"* && "$*" == *"--workspace $REPO_ROOT"* ]] || return 1
    printf 'Baka pinned proof checked\\n'
  elif [[ "$1" == */droidspaces_semantic_freshness.py ]]; then
    [[ "$2" == --workspace && "$3" == "$REPO_ROOT" && "$4" == --live && "$5" =~ ^[0-9a-f]{40}$ ]] || return 1
    printf 'DroidSpaces consumed proof checked %s\\n' "$5"
    return "$DROIDSPACES_STATUS"
  elif [[ "$1" == */nomount_refresh.py ]]; then
    [[ "$2" == --contract && "$3" == "$NOMOUNT_CONTRACT" && "$4" == --live ]] || return 1
    printf 'NoMount consumed proof checked %s\\n' "$5"
    # This fixture tests orchestration; test_nomount_refresh and
    # test_nomount_source_rewrite exercise the real semantic proof separately.
    return "$NOMOUNT_STATUS"
  else
    [[ "$2" == freshness ]]
  fi
}
verify_selected_lts_head() { printf 'LTS checked\\n'; }
url=sentinel ref=sentinel expected=sentinel actual=sentinel attempt=sentinel output=sentinel status=sentinel
verify_component_freshness "$PHASE"
[[ "$url:$ref:$expected:$actual:$attempt:$output:$status" == sentinel:sentinel:sentinel:sentinel:sentinel:sentinel:sentinel ]]
'''
            env = {**os.environ, "RELEASE_MODE": "rolling", "PATH": str(root) + ":/usr/bin:/bin", "REPO_ROOT": str(ROOT), "BUILD_ROOT": str(root),
                   "TARGET_CONFIG": str(TARGET), "NOMOUNT_CONTRACT": str(ROOT / ".github/config/nomount.json"), "PHASE": phase, "DROIDSPACES_STATUS": str(droidspaces_status), "NOMOUNT_STATUS": str(nomount_status)}
            result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=15)
            trace = [json.loads(line) for line in (root / "trace.jsonl").read_text().splitlines()]
        return result, trace, rows

    def test_all_phases_preserve_stdin_loop_and_caller_state(self):
        for phase in ("pre_build", "post_compile", "pre_package"):
            result, trace, rows = self.invoke(phase=phase, failures=2)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(trace), len(rows) + 2)
            self.assertEqual(set(map(tuple, trace)), {tuple(row[:2]) for row in rows.values()})
            self.assertIn("LTS checked", result.stdout)
            self.assertIn("Baka pinned proof checked", result.stdout)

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
        for component in ("bakasu", "baseband_guard", "nomount"):
            _, _, rows = self.invoke(component)
            sha, ref = rows[component][2], rows[component][1]
            drift = ("0" if sha[0] != "0" else "1") + sha[1:]
            cases = [(drift + "\t" + ref + "\n", 0, "drift"), (None, 5, "transport")]
            cases += [(value, 0, "malformed") for value in ("", "secret-canary\n", sha + " " + ref + "\n", sha + "\trefs/heads/other\n", (sha + "\t" + ref + "\n") * 2)]
            for response, failures, reason in cases:
                with self.subTest(component=component, reason=reason, response=response):
                    result, trace, _ = self.invoke(
                        component, response, failures,
                        nomount_status=int(component == "nomount" and reason == "drift"))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"ERROR: component freshness: phase=pre_build component={component} reason={reason}", result.stderr)
                    self.assertNotIn("secret-canary", result.stderr)
                    self.assertNotIn("LTS checked", result.stdout)
                    self.assertEqual(trace.count(rows[component][:2]), 5 if failures else 1)

    pass


if __name__ == "__main__":
    unittest.main()
