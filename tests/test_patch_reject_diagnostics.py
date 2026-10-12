#!/usr/bin/env python3
import os
import pathlib
import subprocess
import tempfile
import textwrap
import unittest


try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEST_TMP_ROOT = pathlib.Path(
    os.environ.get("GKI_TEST_TMPDIR", pathlib.Path.home() / ".cache/gki-patch-reject-tests")
)
TEST_TMP_ROOT.mkdir(parents=True, exist_ok=True)
COLLECTOR = ROOT / ".github/actions/scan-patch-rejects/scan.sh"
ACTION = ROOT / ".github/actions/scan-patch-rejects/action.yml"
FAMILIES = {
    "android12": {
        "scan_root": "$BUILD_DIR",
        "build_script": ROOT / "build-gki-5.10.sh",
        "sandbox": ROOT / "tools/run-gki-5.10-sandbox.sh",
    },
    "android15": {
        "scan_root": "$BUILD_ROOT",
        "build_script": ROOT / "build-gki-6.6.sh",
        "sandbox": ROOT / "tools/run-gki-6.6-sandbox.sh",
    },
}


class PatchRejectCollectorTests(unittest.TestCase):
    def test_collector_preserves_every_reject_matching_source_and_sorted_index(self):
        self.assertTrue(COLLECTOR.is_file(), "collector script is missing")
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as directory:
            root = pathlib.Path(directory)
            source = root / "source"
            output = root / "output"
            (source / "drivers/i2c").mkdir(parents=True)
            (source / "mm").mkdir(parents=True)
            (source / "drivers/i2c/i2c-nomadik.c.rej").write_text("nomadik reject\n")
            (source / "drivers/i2c/i2c-nomadik.c").write_text("nomadik source\n")
            (source / "mm/rmap.c.rej").write_text("rmap reject\n")
            (source / "mm/rmap.c").write_text("rmap source\n")

            result = subprocess.run(
                ["bash", str(COLLECTOR), str(source), str(output)],
                check=True,
                text=True,
                capture_output=True,
            )

            self.assertEqual(result.stdout.strip(), "2")
            self.assertEqual(
                (output / "index.txt").read_text().splitlines(),
                ["drivers/i2c/i2c-nomadik.c.rej", "mm/rmap.c.rej"],
            )
            for relative in (
                "drivers/i2c/i2c-nomadik.c.rej",
                "drivers/i2c/i2c-nomadik.c",
                "mm/rmap.c.rej",
                "mm/rmap.c",
            ):
                self.assertEqual(
                    (output / relative).read_bytes(),
                    (source / relative).read_bytes(),
                )

    def test_collector_reports_zero_for_absent_search_root(self):
        self.assertTrue(COLLECTOR.is_file(), "collector script is missing")
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as directory:
            root = pathlib.Path(directory)
            output = root / "output"
            result = subprocess.run(
                ["bash", str(COLLECTOR), str(root / "absent"), str(output)],
                check=True,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.stdout.strip(), "0")
            self.assertFalse(output.exists())

    def test_legacy_filter_can_ignore_only_i2c_nomadik_rejects(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP_ROOT) as directory:
            root = pathlib.Path(directory)
            source = root / "source/drivers/i2c"
            output = root / "output"
            source.mkdir(parents=True)
            (source / "i2c-nomadik.c.rej").write_text("ignored reject\n")
            (source / "i2c-nomadik.c").write_text("matching source\n")

            result = subprocess.run(
                ["bash", str(COLLECTOR), str(root / "source"), str(output), "true"],
                check=True,
                text=True,
                capture_output=True,
            )

            self.assertEqual(result.stdout.strip(), "0")
            self.assertEqual(list(output.iterdir()), [])


class PatchRejectWorkflowContractTests(unittest.TestCase):



    def test_both_sandboxes_bind_a_disk_backed_reject_staging_directory(self):
        for expected in FAMILIES.values():
            with self.subTest(sandbox=expected["sandbox"].name):
                text = expected["sandbox"].read_text()
                self.assertIn("GKI_PATCH_REJECTS_ROOT", text)
                self.assertIn("/review/patch-rejects", text)
                self.assertIn("--setenv GKI_PATCH_REJECTS_DIR", text)
                self.assertIn("PATCH_REJECT_ARGS", text)

    def test_both_build_cleanup_traps_collect_before_deleting_and_preserve_status(self):
        for expected in FAMILIES.values():
            with self.subTest(script=expected["build_script"].name):
                text = expected["build_script"].read_text()
                start = text.index("cleanup")
                end = text.index("\n}\n", start)
                cleanup = text[start:end]
                self.assertIn("local rc=$?", cleanup)
                self.assertIn("GKI_PATCH_REJECTS_DIR", cleanup)
                self.assertIn("scan-patch-rejects/scan.sh", cleanup)
                self.assertIn(
                    f'"{expected["scan_root"]}" "$GKI_PATCH_REJECTS_DIR"',
                    cleanup,
                )
                self.assertLess(
                    cleanup.index("scan-patch-rejects/scan.sh"),
                    cleanup.index("rm -rf --"),
                )
                self.assertIn('return "$rc"', cleanup)


if __name__ == "__main__":
    unittest.main()
