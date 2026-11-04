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

REPO = pathlib.Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "baseband-guard-contract.py"
WORK = pathlib.Path(os.environ.get("TMPDIR", REPO / "tests")) / f"bbg-contract-test-{uuid.uuid4().hex}"
BOOT_ID = "22222222-2222-2222-2222-222222222222"

SPEC = importlib.util.spec_from_file_location("baseband_guard_contract", TOOL)
if SPEC is None or SPEC.loader is None:
    raise AssertionError("Baseband Guard contract tool is not importable")
bbg_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bbg_tool)


class BasebandGuardContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        WORK.mkdir(parents=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(WORK, ignore_errors=True)

    def setUp(self):
        for path in WORK.iterdir():
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()

    def source_tree(self):
        root = WORK / "Baseband-guard"
        root.mkdir()
        (root / "Makefile").write_text("obj-$(CONFIG_BBG) += baseband_guard.o blkdev_helper.o\n")
        (root / "Kconfig").write_text("""config BBG
 bool
 default y
config BBG_BLOCK_BOOT
 bool
 default n
config BBG_BLOCK_RECOVERY
 bool
 default n
""")
        (root / "baseband_guard.h").write_text("""static const char * const allowlist_names[] = {
#ifndef CONFIG_BBG_BLOCK_BOOT
 "boot", "init_boot", "vendor_boot", "vendor_kernel_boot",
#endif
 "dtbo", "userdata", "cache", "metadata", "misc",
 "vbmeta", "vbmeta_system", "vbmeta_vendor",
#ifndef CONFIG_BBG_BLOCK_RECOVERY
 "recovery"
#endif
};
""")
        (root / "baseband_guard.c").write_text("""static bool is_zram_device(dev_t dev) { return bbg_is_named_device(dev, "zram"); }
if (allow_has(inode->i_rdev) || reverse_allow_match_and_cache(inode->i_rdev)) return 0;
return deny("write to protected partition", file, inode, 0);
case BLKDISCARD:
case BLKSECDISCARD:
case BLKZEROOUT:
return deny("destructive ioctl on protected partition", file, inode, cmd);
""")
        (root / "blkdev_helper.c").write_text("""if (partition_len != base_len + suffix_len) return false;
return !memcmp(partition_name, base_name, base_len) &&
 !memcmp(partition_name + base_len, suffix, suffix_len);
if (name_len == allowed_len && !memcmp(name, allowed, name_len)) return true;
if (partition_name_matches(name, name_len, allowed, "_a")) return true;
if (partition_name_matches(name, name_len, allowed, "_b")) return true;
""")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "fixture"], check=True)
        commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
        return root, commit

    @property
    def source_tree_commit(self):
        root = WORK / "Baseband-guard"
        if not root.exists():
            return "0" * 40
        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()

    def build_evidence(self):
        compiled = WORK / "compiled.json"
        provenance = WORK / "provenance.json"
        compiled.write_text(json.dumps({"config_sha256": "a" * 64, "selected_symbols": {"CONFIG_BBG": "y"}}))
        provenance.write_text(json.dumps({
            "payloads": {"Image": {"sha256": "b" * 64}},
            "embedded_versions": {"Image": "5.10.266-android12-Wild"},
            "component_identities": {"Baseband-guard": {"source_commit": self.source_tree_commit}},
        }))
        return compiled, provenance

    def capture(self, template):
        root = WORK / "bbg-runtime"
        root.mkdir()
        release = template["artifact"]["expected_kernel_release"]
        image = template["artifact"]["expected_image_sha256"]
        outputs = {
            "artifact_image": image + "  /data/local/tmp/Image\n",
            "uname": release + "\n",
            "boot_flash": "target=boot\noperation=flash\nexit_status=0\n",
            "recovery_flash": "target=recovery\noperation=flash\nexit_status=0\n",
            "ota_update": "operation=ota-update\nexit_status=0\n",
            "dynamic_partition": "operation=dynamic-partition-maintenance\nexit_status=0\n",
            "fsck": "operation=fsck\nexit_status=0\n",
            "zram_mkswap": "device=/dev/block/zram0\noperation=mkswap\nexit_status=0\n",
            "critical_partition_deny": "target=modem\noperation=write\nexit_status=1\nerrno=EPERM\n",
            "whole_disk_deny": "target=whole-disk\noperation=write\nexit_status=1\nerrno=EPERM\n",
            "destructive_ioctl_deny": "target=modem\noperation=BLKDISCARD\nexit_status=1\nerrno=EPERM\n",
            "adversarial_bypass": "target=modem_a_alias\noperation=bypass-write\nexit_status=1\nerrno=EPERM\n",
        }
        probes = []
        for sequence, (probe_id, command) in enumerate(bbg_tool.PROBE_COMMANDS.items(), 1):
            stdout_name, stderr_name = f"{probe_id}.stdout", f"{probe_id}.stderr"
            stdout, stderr = outputs[probe_id].encode(), b""
            (root / stdout_name).write_bytes(stdout)
            (root / stderr_name).write_bytes(stderr)
            probes.append({
                "id": probe_id, "command": command,
                "stdout_file": stdout_name, "stderr_file": stderr_name,
                "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
                "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
                "exit_status": 0, "sequence": sequence, "boot_id": BOOT_ID,
            })
        manifest = {
            "schema_version": 1,
            "capture_authentication": "ordinary-files-unauthenticated",
            "device": {"serial": "0123456789abcdef", "product": "test-device", "build_fingerprint": "vendor/device:15/test:user/release-keys"},
            "boot": {"boot_id": BOOT_ID, "sequence_scope": "boot", "uname_r": release},
            "artifact": {"image_sha256": image},
            "probes": probes,
        }
        (root / "capture-manifest.json").write_text(json.dumps(manifest, sort_keys=True))
        return root

    def test_exact_source_contract_includes_makefile_blobs_and_policy(self):
        root, commit = self.source_tree()
        report = bbg_tool.verify_source(root, commit)
        self.assertEqual(report["status"], "source-contract-satisfied")
        self.assertEqual(set(report["source_blobs"]), set(bbg_tool.AUDITED_FILES))
        self.assertEqual(set(report["source_files"]), set(bbg_tool.AUDITED_FILES))
        self.assertIn("Makefile", report["source_blobs"])
        self.assertFalse(report["runtime_validated"])
        bbg_tool.validate_source_report(report)

    def test_modified_makefile_is_rejected(self):
        root, commit = self.source_tree()
        (root / "Makefile").write_text("obj-y += backdoor.o\n")
        with self.assertRaisesRegex(bbg_tool.ContractError, "dirty|blob|Makefile"):
            bbg_tool.verify_source(root, commit)

    def test_post_attestation_source_mutation_is_detected_by_final_attestation(self):
        root, commit = self.source_tree()
        bbg_tool.verify_source(root, commit)
        (root / "baseband_guard.c").write_text((root / "baseband_guard.c").read_text() + "/* after attestation */\n")
        with self.assertRaisesRegex(bbg_tool.ContractError, "dirty|blob"):
            bbg_tool.verify_source(root, commit)

    def test_missing_source_attestation_field_is_rejected_before_template(self):
        root, commit = self.source_tree()
        report = bbg_tool.verify_source(root, commit)
        del report["source_blobs"]["Makefile"]
        compiled, provenance = self.build_evidence()
        with self.assertRaisesRegex(bbg_tool.ContractError, "source report"):
            bbg_tool.build_runtime_template(compiled, provenance, report)

    def test_source_root_symlink_is_rejected_before_resolution(self):
        root, commit = self.source_tree()
        link = WORK / "source-link"
        link.symlink_to(root, target_is_directory=True)
        with self.assertRaisesRegex(bbg_tool.ContractError, "symlink|real directory"):
            bbg_tool.verify_source(link, commit)

    def test_runtime_template_is_identity_bound_and_disclaims_authentication(self):
        root, commit = self.source_tree()
        report = bbg_tool.verify_source(root, commit)
        compiled, provenance = self.build_evidence()
        template = bbg_tool.build_runtime_template(compiled, provenance, report)
        self.assertEqual(template["source_commit"], commit)
        self.assertFalse(template["evidence_policy"]["ordinary_files_authenticated"])
        self.assertFalse(template["evidence_policy"]["runtime_behavior_proven"])
        self.assertEqual(template["capture_manifest_contract"]["commands"], bbg_tool.PROBE_COMMANDS)

    def test_structural_runtime_capture_is_consistent_but_unauthenticated(self):
        root, commit = self.source_tree()
        report = bbg_tool.verify_source(root, commit)
        compiled, provenance = self.build_evidence()
        evidence = self.capture(bbg_tool.build_runtime_template(compiled, provenance, report))
        result = bbg_tool.validate_runtime_evidence(compiled, provenance, report, evidence)
        self.assertEqual(result["status"], "consistent-unauthenticated-capture")
        self.assertFalse(result["authenticated"])
        self.assertFalse(result["runtime_behavior_proven"])
        self.assertRegex(result["capture_manifest_sha256"], r"^[0-9a-f]{64}$")

    def test_marker_only_runtime_fixture_is_rejected(self):
        root, commit = self.source_tree()
        report = bbg_tool.verify_source(root, commit)
        compiled, provenance = self.build_evidence()
        evidence = WORK / "bbg-runtime"
        evidence.mkdir()
        (evidence / "boot-flash.log").write_text("RESULT=boot-flash-allowed\n")
        with self.assertRaisesRegex(bbg_tool.ContractError, "manifest|file set"):
            bbg_tool.validate_runtime_evidence(compiled, provenance, report, evidence)

    def test_runtime_raw_mutation_without_hash_update_is_rejected(self):
        root, commit = self.source_tree()
        report = bbg_tool.verify_source(root, commit)
        compiled, provenance = self.build_evidence()
        evidence = self.capture(bbg_tool.build_runtime_template(compiled, provenance, report))
        (evidence / "zram_mkswap.stdout").write_text("device=/dev/block/zram0\noperation=mkswap\nexit_status=1\n")
        with self.assertRaisesRegex(bbg_tool.ContractError, "SHA-256"):
            bbg_tool.validate_runtime_evidence(compiled, provenance, report, evidence)

    def test_runtime_root_symlink_is_rejected(self):
        root, commit = self.source_tree()
        report = bbg_tool.verify_source(root, commit)
        compiled, provenance = self.build_evidence()
        real = self.capture(bbg_tool.build_runtime_template(compiled, provenance, report))
        link = WORK / "runtime-link"
        link.symlink_to(real, target_is_directory=True)
        with self.assertRaisesRegex(bbg_tool.ContractError, "symlink|real directory"):
            bbg_tool.validate_runtime_evidence(compiled, provenance, report, link)


if __name__ == "__main__":
    unittest.main()
