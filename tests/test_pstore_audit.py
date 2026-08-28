#!/usr/bin/env python3
import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "pstore-audit.py"
WORK = pathlib.Path(os.environ.get("TMPDIR", REPO / "tests")) / f"pstore-audit-test-{os.getpid()}"
BEFORE = "11111111-1111-1111-1111-111111111111"
AFTER = "22222222-2222-2222-2222-222222222222"

SPEC = importlib.util.spec_from_file_location("pstore_audit", TOOL)
if SPEC is None or SPEC.loader is None:
    raise AssertionError("pstore audit tool is not importable")
pstore_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pstore_tool)


class PstoreAuditTests(unittest.TestCase):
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

    def evidence(self, pstore="y", ram="y"):
        compiled = WORK / "compiled.json"
        provenance = WORK / "provenance.json"
        compiled.write_text(json.dumps({
            "config_sha256": "a" * 64,
            "feature_audit": {
                "symbols": {"CONFIG_PSTORE": pstore, "CONFIG_PSTORE_RAM": ram},
                "pstore": {
                    "compiled_state": "configured-built-in" if (pstore, ram) == ("y", "y") else "incomplete",
                    "runtime_state": "not-tested",
                    "requires_reserved_memory_validation": True,
                    "runtime_claim_from_config": False,
                },
            },
        }))
        provenance.write_text(json.dumps({
            "payloads": {"Image": {"sha256": "b" * 64}},
            "embedded_versions": {"Image": "5.10.266-android12-Wild"},
        }))
        return compiled, provenance

    def capture(self, template, memory_map=None):
        root = WORK / "pstore-evidence"
        root.mkdir()
        release = template["artifact"]["expected_kernel_release"]
        files = {
            "reserved-memory.map": memory_map or "secure 0x9fe00000 0x80000\nramoops 0x9ff00000 0x100000\nfirmware 0xa1000000 0x200000\n",
            "pstore-files.txt": "console-ramoops-0\ndmesg-ramoops-0\n",
            "console-ramoops-0": f"Linux version {release} (builder)\nKernel panic - not syncing: pstore validation\n",
        }
        records = {}
        for name, content in files.items():
            data = content.encode()
            (root / name).write_bytes(data)
            records[name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        manifest = {
            "schema_version": 1,
            "capture_authentication": "ordinary-files-unauthenticated",
            "device": {"serial": "0123456789abcdef", "product": "test-device", "build_fingerprint": "vendor/device:12/test:user/release-keys"},
            "artifact": {"image_sha256": template["artifact"]["expected_image_sha256"], "kernel_release": release},
            "boot": {"before_panic": BEFORE, "after_recovery": AFTER},
            "files": records,
        }
        (root / "pstore-capture.json").write_text(json.dumps(manifest, sort_keys=True))
        return root

    def test_template_reports_limitation_without_runtime_claim(self):
        compiled, provenance = self.evidence()
        template = pstore_tool.build_template(compiled, provenance)
        self.assertEqual(template["compiled"]["state"], "configured-built-in")
        self.assertEqual(template["status"], "not-collected")
        self.assertFalse(template["evidence_policy"]["ordinary_files_authenticated"])
        self.assertFalse(template["evidence_policy"]["runtime_behavior_proven"])

    def test_incomplete_config_is_reported_as_gap(self):
        compiled, provenance = self.evidence(ram="n")
        template = pstore_tool.build_template(compiled, provenance)
        self.assertEqual(template["status"], "compiled-gap")
        self.assertFalse(template["compiled"]["runtime_available_claimed"])

    def test_nonoverlap_is_derived_and_capture_remains_unauthenticated(self):
        compiled, provenance = self.evidence()
        root = self.capture(pstore_tool.build_template(compiled, provenance))
        result = pstore_tool.validate_evidence(compiled, provenance, root)
        self.assertEqual(result["status"], "consistent-unauthenticated-capture")
        self.assertFalse(result["authenticated"])
        self.assertFalse(result["runtime_behavior_proven"])
        self.assertEqual(result["reserved_memory"]["ramoops"], {"start": "0x9ff00000", "size": "0x100000", "end": "0xa0000000"})
        self.assertRegex(result["panic_record"]["sha256"], r"^[0-9a-f]{64}$")
        self.assertGreater(result["panic_record"]["size"], 0)

    def test_overlap_with_ramoops_is_rejected(self):
        compiled, provenance = self.evidence()
        memory_map = "ramoops 0x9ff00000 0x100000\nother 0x9ff80000 0x100000\n"
        root = self.capture(pstore_tool.build_template(compiled, provenance), memory_map)
        with self.assertRaisesRegex(pstore_tool.PstoreError, "overlap"):
            pstore_tool.validate_evidence(compiled, provenance, root)

    def test_duplicate_or_malformed_ranges_are_rejected(self):
        compiled, provenance = self.evidence()
        for memory_map in (
            "ramoops 0x9ff00000 0x100000\nramoops 0xa0000000 0x100000\n",
            "ramoops ADDRESS SIZE\n",
            "ramoops 0xfffffffffffffff0 0x100\n",
        ):
            with self.subTest(memory_map=memory_map):
                root = self.capture(pstore_tool.build_template(compiled, provenance), memory_map)
                with self.assertRaisesRegex(pstore_tool.PstoreError, "map|range|duplicate|overflow"):
                    pstore_tool.validate_evidence(compiled, provenance, root)
                shutil.rmtree(root)

    def test_marker_only_nonoverlap_fixture_is_rejected(self):
        compiled, provenance = self.evidence()
        root = WORK / "pstore-evidence"
        root.mkdir()
        (root / "reserved-memory.txt").write_text("BACKEND=ramoops\nNONOVERLAPPING=true\n")
        with self.assertRaisesRegex(pstore_tool.PstoreError, "manifest|file set"):
            pstore_tool.validate_evidence(compiled, provenance, root)

    def test_panic_bytes_mutation_without_hash_update_is_rejected(self):
        compiled, provenance = self.evidence()
        root = self.capture(pstore_tool.build_template(compiled, provenance))
        (root / "console-ramoops-0").write_bytes(b"Kernel panic - not syncing: fabricated\n")
        with self.assertRaisesRegex(pstore_tool.PstoreError, "SHA-256|size"):
            pstore_tool.validate_evidence(compiled, provenance, root)

    def test_symlink_root_is_rejected_before_resolution(self):
        compiled, provenance = self.evidence()
        real = self.capture(pstore_tool.build_template(compiled, provenance))
        link = WORK / "pstore-link"
        link.symlink_to(real, target_is_directory=True)
        with self.assertRaisesRegex(pstore_tool.PstoreError, "symlink|real directory"):
            pstore_tool.validate_evidence(compiled, provenance, link)


if __name__ == "__main__":
    unittest.main()
