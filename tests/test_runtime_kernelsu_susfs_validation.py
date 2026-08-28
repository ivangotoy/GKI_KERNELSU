#!/usr/bin/env python3
import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "runtime-kernelsu-susfs-validation.py"
WORK = pathlib.Path(os.environ.get("TMPDIR", REPO / "tests")) / f"runtime-ksu-susfs-test-{os.getpid()}"

SPEC = importlib.util.spec_from_file_location("runtime_validation", TOOL)
if SPEC is None or SPEC.loader is None:
    raise AssertionError("runtime validation tool is not importable")
runtime_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime_tool)

BOOT_ID = "22222222-2222-2222-2222-222222222222"
OLD_BOOT_ID = "11111111-1111-1111-1111-111111111111"


class RuntimeKernelSUSUSFSValidationTests(unittest.TestCase):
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

    def evidence(self, modern=False):
        compiled = WORK / "compiled.json"
        provenance = WORK / "provenance.json"
        release = "6.6.142-android15-Wild" if modern else "5.10.266-android12-Wild"
        compiled.write_text(json.dumps({
            "config_sha256": "a" * 64,
            "kernel_release": release if modern else None,
            "selected_symbols": {"CONFIG_KSU": "y", "CONFIG_KSU_SUSFS": "y"},
            "compiler_identity": {"android_revision": "r510928"},
        }))
        if modern:
            payload = {
                "normal_image_sha256": "b" * 64,
                "build_identity": {"kernel_release": release},
                "dependencies": {
                    "kernelsu_version": 33250,
                    "kernelsu_tag": "v3.3.0",
                    "susfs_version": "v2.2.0",
                },
            }
        else:
            payload = {
                "payloads": {"Image": {"sha256": "b" * 64}},
                "embedded_versions": {"Image": release},
                "component_identities": {
                    "KernelSU-Next": {"version_code": 33250, "version_tag": "v3.3.0"},
                    "SUSFS": {"version": "v2.2.0"},
                },
            }
        provenance.write_text(json.dumps(payload))
        return compiled, provenance

    def capture(self, template):
        root = WORK / "runtime-evidence"
        root.mkdir()
        release = template["artifact"]["expected_kernel_release"]
        image = template["artifact"]["expected_image_sha256"]
        outputs = {
            "artifact_image": image + "  /data/local/tmp/Image\n",
            "uname": release + "\n",
            "kernelsu_version": "version_code=33250\nversion_tag=v3.3.0\n",
            "susfs_support": "Supported\n",
            "susfs_version": "v2.2.0\n",
            "susfs_variant": "GKI\n",
            "susfs_features": "kstat\ntry_umount\n",
            "manager_signature_rejection": f"package_sha256={'1' * 64}\nmanager_exit_status=1\nauthorization=denied\n",
            "uid_lifecycle": "old_uid=10123\nnew_uid=10124\nallowlist_after_uninstall=absent\nuid_reuse_authorized=0\n",
            "safe_mode_recovery": f"boot_id_before={OLD_BOOT_ID}\nboot_id_after={BOOT_ID}\nkernelsu_safe_mode_detected=1\nmodules_disabled=1\n",
            "grant_revoke": "grant_exit_status=0\nrevoke_exit_status=0\npost_revoke_authorized=0\n",
            "boot_config_replay": "replay_exit_status=0\nconfiguration_applied=1\n",
            "mount_namespace": "probe_exit_status=0\nglobal_mount_visible=0\n",
        }
        probes = []
        for sequence, (probe_id, command) in enumerate(runtime_tool.PROBE_COMMANDS.items(), 1):
            stdout_name = f"{probe_id}.stdout"
            stderr_name = f"{probe_id}.stderr"
            stdout = outputs[probe_id].encode()
            stderr = b""
            (root / stdout_name).write_bytes(stdout)
            (root / stderr_name).write_bytes(stderr)
            probes.append({
                "id": probe_id,
                "command": command,
                "stdout_file": stdout_name,
                "stderr_file": stderr_name,
                "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
                "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
                "exit_status": 0,
                "sequence": sequence,
                "boot_id": BOOT_ID,
            })
        manifest = {
            "schema_version": 1,
            "capture_authentication": "ordinary-files-unauthenticated",
            "device": {
                "serial": "0123456789abcdef",
                "product": "test-device",
                "build_fingerprint": "vendor/product/device:15/test:user/release-keys",
            },
            "boot": {"boot_id": BOOT_ID, "sequence_scope": "boot", "uname_r": release},
            "artifact": {"image_sha256": image},
            "probes": probes,
        }
        (root / "capture-manifest.json").write_text(json.dumps(manifest, sort_keys=True))
        return root

    def test_template_states_capture_is_not_authenticated_runtime_proof(self):
        compiled, provenance = self.evidence()
        template = runtime_tool.build_template(compiled, provenance)
        self.assertEqual(template["status"], "not-collected")
        self.assertFalse(template["evidence_policy"]["ordinary_files_authenticated"])
        self.assertFalse(template["evidence_policy"]["runtime_behavior_proven"])
        self.assertEqual(template["capture_manifest_contract"]["commands"], runtime_tool.PROBE_COMMANDS)

    def test_structurally_consistent_capture_is_hashed_but_not_authenticated(self):
        compiled, provenance = self.evidence()
        root = self.capture(runtime_tool.build_template(compiled, provenance))
        result = runtime_tool.validate_evidence(compiled, provenance, root)
        self.assertEqual(result["status"], "consistent-unauthenticated-capture")
        self.assertFalse(result["authenticated"])
        self.assertFalse(result["runtime_behavior_proven"])
        self.assertEqual(result["observations"]["susfs"]["version"], "v2.2.0")
        self.assertRegex(result["capture_manifest_sha256"], r"^[0-9a-f]{64}$")

    def test_modern_provenance_binds_exact_susfs_version(self):
        compiled, provenance = self.evidence(modern=True)
        template = runtime_tool.build_template(compiled, provenance)
        root = self.capture(template)
        result = runtime_tool.validate_evidence(compiled, provenance, root)
        self.assertEqual(result["artifact"]["kernel_release"], "6.6.142-android15-Wild")

    def test_marker_only_fixture_is_rejected(self):
        compiled, provenance = self.evidence()
        root = WORK / "runtime-evidence"
        root.mkdir()
        (root / "grant-revoke.log").write_text("RESULT=grant-revoke-passed\n")
        with self.assertRaisesRegex(runtime_tool.ValidationError, "manifest|file set"):
            runtime_tool.validate_evidence(compiled, provenance, root)

    def test_raw_output_mutation_without_manifest_hash_update_is_rejected(self):
        compiled, provenance = self.evidence()
        root = self.capture(runtime_tool.build_template(compiled, provenance))
        (root / "susfs_support.stdout").write_text("Unsupported\n")
        with self.assertRaisesRegex(runtime_tool.ValidationError, "SHA-256"):
            runtime_tool.validate_evidence(compiled, provenance, root)

    def test_command_mutation_is_rejected(self):
        compiled, provenance = self.evidence()
        root = self.capture(runtime_tool.build_template(compiled, provenance))
        manifest_path = root / "capture-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["probes"][0]["command"] = "printf fabricated"
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(runtime_tool.ValidationError, "command"):
            runtime_tool.validate_evidence(compiled, provenance, root)

    def test_symlink_root_is_rejected_before_resolution(self):
        compiled, provenance = self.evidence()
        real_root = self.capture(runtime_tool.build_template(compiled, provenance))
        link = WORK / "evidence-link"
        link.symlink_to(real_root, target_is_directory=True)
        with self.assertRaisesRegex(runtime_tool.ValidationError, "symlink|real directory"):
            runtime_tool.validate_evidence(compiled, provenance, link)


if __name__ == "__main__":
    unittest.main()
