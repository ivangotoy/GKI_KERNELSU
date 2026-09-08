import tempfile
import shlex
#!/usr/bin/env python3
import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import unittest
import uuid
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
TARGET = ROOT / ".github/config/android15-6.6.json"
SCRIPT = ROOT / "build-gki-6.6.sh"
MANIFEST = ROOT / ".github/config/manifests/android15-6.6.142-lts-head.xml"
REFRESH_EVIDENCE = ROOT / "reproducibility/android15-6.6-component-refresh.json"

SPEC = importlib.util.spec_from_file_location(
    "gki_6_6_pipeline_refresh_contract",
    ROOT / "tools/refresh_android15_6_6_components.py",
)
if SPEC is None or SPEC.loader is None:
    raise AssertionError("Android15 component refresh tool is not importable")
refresh_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(refresh_tool)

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


class GKI66PipelineContract(unittest.TestCase):
    def committed_component_contract(self):
        data = json.loads(TARGET.read_text())
        evidence = json.loads(REFRESH_EVIDENCE.read_text())
        return data, refresh_tool.committed_component_contract(evidence, data)

    def protected_export_block(self, text):
        marker = "# Bazel protected-export handling from live WildKernels. ABI compare bypass remains disabled.\n"
        start = text.index(marker)
        end = text.index("\n# Generic GKI does not include vendor-specific device stubs.", start)
        return text[start:end]

    def assert_valid_calibration(self, calibration):
        self.assertEqual(set(calibration), {
            "expected_compiled_config_sha256", "observed_normal_image_sha256", "source"})
        expected = calibration["expected_compiled_config_sha256"]
        observed_image = calibration["observed_normal_image_sha256"]
        source = calibration["source"]
        self.assertRegex(expected, r"^[0-9a-f]{64}$")
        self.assertRegex(observed_image, r"^[0-9a-f]{64}$")
        if expected == "0" * 64:
            self.assertEqual(observed_image, "0" * 64)
            target = json.loads(TARGET.read_text())
            self.assertEqual(source, refresh_tool.pending_calibration_source(target))
        else:
            self.assertNotEqual(observed_image, "0" * 64)
            self.assertRegex(source, r"^forgejo-refresh-run-[0-9]+-commit-[0-9a-f]{40}$")

    def test_updated_android12_pipeline_coexists_with_android15(self):
        self.assertTrue((ROOT / "build-gki-5.10.sh").is_file())
        self.assertTrue((ROOT / ".github/config/android12-5.10.json").is_file())
        self.assertFalse((ROOT / ".github/workflows").exists())

    def test_target_is_exact_live_lts_head_boundary(self):
        data, component_contract = self.committed_component_contract()
        self.assertEqual(data["target"], "generic-android-gki-6.6")
        self.assertEqual(data["version"], "android15-6.6")
        self.assertEqual(data["kernel_version"], "6.6.142")
        self.assertEqual(data["sublevel"], 142)
        self.assertNotIn("os_patch_level", data)
        self.assertEqual(data["source_mode"], "pinned-live-lts-head")
        self.assertEqual(data["source_branch_ref"], "refs/heads/android15-6.6-lts")
        self.assertEqual(data["selected_head_commit"], "d8db4cf8c94dfd1f15b856d1ed22e355fddf1ce6")
        self.assertEqual(data["source_date_epoch"], 1787585936)
        self.assertEqual(data["source_date_iso8601"], "2026-08-24T15:38:56Z")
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
        self.assertEqual(data["wild_updates_through_commit"], "29c6aaa7e25d12d87346446ba2db31c684659ba1")
        self.assertEqual(data["wild_updates_through_date"], "2026-09-07")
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
        self.assertEqual(contract["source_commit"], "77954561f559e13fa8839d464b1669a990fb8240")
        self.assertEqual(contract["document"], {
            "path": "Documentation/Kernel-Configuration.md",
            "sha256": "a0db7094260c9aad177544cb64002ce4df065a9c4c8f007705578a1a3e27838d",
        })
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
            "build_evidence_claims_device_runtime_validation": False,
            "promotion_requires": "device boot/vendor-module and droidspaces-check validation",
        })
        self.assertEqual(contract["config_groups"], EXPECTED_DROIDSPACES_GROUPS)
        self.assertEqual(contract["symbol_mappings"], EXPECTED_SYMBOL_MAPPINGS)
        self.assertEqual(contract["source_capabilities"], EXPECTED_SOURCE_CAPABILITIES)
        flattened = [item for group in contract["config_groups"].values() for item in group]
        self.assertEqual([len(contract["config_groups"][name]) for name in (
            "gki_required", "gki_optional_recommended")], [6, 10])
        self.assertEqual(len(flattened), 16)
        self.assertEqual(len(flattened), len(set(flattened)))
        for excluded in ("CONFIG_CGROUP_PIDS", "CONFIG_BRIDGE_NETFILTER", "CONFIG_NF_TABLES"):
            self.assertNotIn(excluded, flattened)
        self.assertIn("CONFIG_IP_NF_TARGET_REJECT", flattened)
        self.assertNotIn(next(iter(contract["symbol_mappings"])), flattened)

    def test_canonical_daily_build_identity_and_calibration(self):
        data = json.loads(TARGET.read_text())
        self.assertEqual(data["build_identity"], refresh_tool.derived_build_identity(data))
        self.assertEqual(data["candidate_calibration"], {
            "expected_compiled_config_sha256": "836005683a91a76334d35cc15de6052efa15f7f661a7f07b431633be7b3b6dd1",
            "observed_normal_image_sha256": "2797f7a3ce15302d4aeda9f6e1a60e6b07c72a5e1b60c4ac8a3e51ca9b41de2d",
            "source": "forgejo-refresh-run-646-commit-c303739c52a60e3f5e2450a73a01ef2b4daa9a93",
        })
        self.assert_valid_calibration(data["candidate_calibration"])
        self.assertEqual(data["build_profile"]["image_payloads"], ["Image"])

    def test_all_manifest_projects_are_frozen(self):
        data = json.loads(TARGET.read_text())
        self.assertEqual(sha256(MANIFEST), data["resolved_manifest"]["sha256"])
        projects = list(ET.parse(MANIFEST).getroot().iter("project"))
        self.assertEqual(len(projects), 33)
        common = [p for p in projects if p.get("name") == "kernel/common" and p.get("path") == "common"]
        self.assertEqual(len(common), 1)
        self.assertEqual(common[0].get("revision"), data["selected_head_commit"])
        self.assertEqual(common[0].get("upstream"), "android15-6.6-lts")
        self.assertEqual(common[0].get("dest-branch"), "android15-6.6-lts")
        for project in projects:
            self.assertRegex(project.get("revision", ""), r"^[0-9a-f]{40}$")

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
        self.assertNotIn('readonly ZYC_TOOLCHAIN_ROOT="/review/zyc-toolchain"', text)
        self.assertIn('require_free_space "$REPO_ROOT"', text)
        self.assertIn('require_free_space "$BAZEL_CACHE"', text)
        self.assertIn('export TMPDIR="$BUILD_ROOT/tmp"', text)
        self.assertNotIn('BUILD_ROOT="/tmp', text)
        self.assertNotIn("/dev/shm", text)
        self.assertIn('*)\n      echo "ERROR: unsupported disk filesystem rejected', text)
        # Keep Repo's AF_UNIX socket paths below the platform limit.
        data = json.loads(TARGET.read_text())
        expected_build_root = (
            f"gki-build-6.6.142-lts-head-"
            f"{data['selected_head_commit'][:7]}-zyc18-fulllto"
        )
        self.assertLess(len(expected_build_root), 64)
        self.assertIn(
            'BUILD_ROOT="${GKI_BUILD_ROOT:-${HOST_CACHE_ROOT}/gki/'
            'gki-build-${CONFIG_KERNEL_VERSION}-lts-head-${CONFIG_SOURCE_SHORT}-zyc18-fulllto}"', text,
        )

    def test_droidspaces_exact_pin_is_refreshed_from_moving_main(self):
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
            'gki_6_6_contract.py" verify-pinned "$TARGET_CONFIG" "$DROIDSPACES_DIR"',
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
        self.assertIn('android15-${CONFIG_KERNEL_VERSION}-lts-head.xml', text)
        self.assertIn("resolved-manifest.xml", text)
        self.assertIn("project checkout mismatch", (ROOT / "tools/verify_manifest_source.py").read_text())
        self.assertIn('MANIFEST_BRANCH="$(json_value manifest_branch)"', text)
        self.assertIn('MANIFEST_HEAD="$(json_value manifest_head)"', text)
        self.assertIn('-b "$MANIFEST_BRANCH"', text)
        self.assertIn('^SUBLEVEL = ${KERNEL_SUBLEVEL}$', text)
        self.assertIn('KERNEL_RELEASE="$(json_value build_identity.kernel_release)"', text)
        self.assertIn('SELECTED_SOURCE_DATE_EPOCH="$(json_value source_date_epoch)"', text)
        self.assertIn('SELECTED_SOURCE_DATE_ISO8601="$(json_value source_date_iso8601)"', text)
        self.assertIn('date -u -d "@${SOURCE_DATE_EPOCH}"', text)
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
        root = pathlib.Path(os.environ.get(
            "GKI_TEST_DISK_ROOT", str(pathlib.Path.home() / ".cache/codex-work/gki-tests")
        )) / f"gki-key-{uuid.uuid4().hex}"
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

    def test_script_consumes_contract_structurally_and_preserves_abi_gates(self):
        text = SCRIPT.read_text()
        validate = 'python3 "$REPO_ROOT/tools/gki_6_6_contract.py" validate "$TARGET_CONFIG"'
        requests = 'python3 "$REPO_ROOT/tools/gki_6_6_contract.py" requests "$TARGET_CONFIG"'
        verify = 'python3 "$REPO_ROOT/tools/gki_6_6_contract.py" verify-pinned "$TARGET_CONFIG" "$DROIDSPACES_DIR"'
        verify_source = 'python3 "$REPO_ROOT/tools/gki_6_6_contract.py" verify-source "$TARGET_CONFIG" "$COMMON_DIR"'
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
        protected = self.protected_export_block(text)
        self.assertIn("abi_gki_protected_exports", protected)
        self.assertIn("protected_modules was not set to []", protected)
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
            self.assertEqual(set(calibration), {
                "expected_compiled_config_sha256", "observed_normal_image_sha256", "source"})
            self.assert_valid_calibration(calibration)
            state = refresh_tool.calibration_state(candidate)
            if state == "frozen":
                canonical_source = "component-run-462-commit-9b40f3435c018e85b2c16859adb2c851ed197a95"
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
        self.assertIn("exact ZyC Clang 18 Full LTO calibration required", text)
        self.assertIn("image=$NORMAL_IMAGE_SHA256", text)
        self.assertIn("config=$CONFIG_SHA256", text)
        self.assertIn("calibration_source=$CONFIG_CALIBRATION_SOURCE", text)
        self.assertLess(text.index('CONFIG_SHA256="$('), text.index("exact ZyC Clang 18 Full LTO calibration required"))
        self.assertLess(text.index("exact ZyC Clang 18 Full LTO calibration required"), text.index("export OUTPUT_ZIP SOURCE_DATE_EPOCH"))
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
        self.assert_valid_calibration({
            "expected_compiled_config_sha256": "1" * 64,
            "observed_normal_image_sha256": "2" * 64,
            "source": "forgejo-refresh-run-123456-commit-" + "a" * 40,
        })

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

    def test_exact_zyc_clang_fulllto_is_requested_verified_and_recorded(self):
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

    def test_exact_zyc_clang_is_overlaid_and_recorded(self):
        data = json.loads(TARGET.read_text())
        self.assertEqual(
            data["official_toolchain"],
            {
                "name": "zyc-clang-18.0.0git-20240124",
                "selection": "frozen-overlay-at-common-clang-r510928-path",
                "source_repository_commit": "c6c5bc40dbcf6ecd98a0dc530aa774035e37b40b",
                "llvm_commit": "3dea0aa8f4607888d0c32cd7a691d8090b1b73c7",
                "asset_sha256": "e81dce66254ec21b8d7fbbaea7d323a056f6ddee2790d629a22a819acad93e63",
                "clang_sha256": "b5503efa7d5a738eb95af3a60bfd59b580eb1a5324d721f8e064c40d11783697",
                "lld_sha256": "744f3e46fe02a0ff882d9a69f1b20d67ee2d217df38070f018dd7b7c9d23d0b2",
                "clang_version": "ZyC clang version 18.0.0git (https://github.com/llvm/llvm-project 3dea0aa8f4607888d0c32cd7a691d8090b1b73c7)",
                "lld_version": "LLD 18.0.0 (compatible with GNU linkers)",
            },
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
        self.assertIn('grep -qxF "CLANG_VERSION=r510928" "$build_config"', text)
        self.assertIn("clang-r510928 overlay selector is absent", text)
        self.assertIn("Kleaf clang-r510928 registration is absent", text)
        self.assertIn('"$ZYC_TOOLCHAIN_ROOT/bin/clang" --version', text)
        self.assertIn('"$ZYC_TOOLCHAIN_ROOT/bin/ld.lld" --version', text)
        self.assertNotIn("Android compiler is absent from kernel banner", text)
        self.assertIn('"compiler_identity": compiled_inventory["compiler_identity"]', text)
        self.assertIn('"selected_linker": {', text)
        self.assertLess(text.index('KERNEL_BANNER="$('), text.index("exact ZyC Clang 18 Full LTO calibration required"))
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

    def test_visible_build_identity_drives_release_banner_and_all_artifact_names(self):
        data = json.loads(TARGET.read_text())
        identity = data["build_identity"]
        text = SCRIPT.read_text()
        for key in ("profile", "label", "source_short", "kernel_release", "artifact_stem"):
            self.assertIn(f"build_identity.{key}", text)
        self.assertIn('ARTIFACT="$(json_value build_identity.artifact_stem)"', text)
        self.assertIn('KERNEL_RELEASE="$(json_value build_identity.kernel_release)"', text)
        self.assertIn("scripts/setlocalversion", text)
        self.assertIn("$KERNEL_RELEASE", text)
        self.assertNotIn('echo "6.6.142-android15-Wild"', text)
        self.assertIn('KERNEL_RELEASE_OBSERVED="$(json_value_from_file "$OUTPUT_CONFIG" kernel_release)"', text)
        self.assertIn('[[ "$KERNEL_RELEASE_OBSERVED" == "$KERNEL_RELEASE" ]]', text)
        for suffix in (".zip", ".provenance.json", ".compiled-config.json", ".resolved-manifest.xml"):
            self.assertIn(f'"$OUTPUT_DIR/$ARTIFACT{suffix}"', text)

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
        self.assertIn('"runtime_validated": False', text)
        self.assertIn('"network_and_container_status": "source-and-build-verified candidate"', text)
        self.assertIn('"abi_runtime_compatibility_validated": False', text)
        self.assertIn('"abi_compare_bypass": False', text)
        calibration_block = text.split('"kind": "android15-6.6-calibration"', 1)[1].split("terminal_reason", 1)[0]
        self.assertIn('"droidspaces_contract": config["droidspaces_contract"]', calibration_block)
        self.assertIn('"build_identity": config["build_identity"]', calibration_block)
        refresh = (ROOT / "tools/refresh_android15_6_6_components.py").read_text()
        self.assertIn('result.get("droidspaces_contract") != config["droidspaces_contract"]', refresh)
        self.assertIn('result.get("build_identity") != config["build_identity"]', refresh)


if __name__ == "__main__":
    unittest.main()
