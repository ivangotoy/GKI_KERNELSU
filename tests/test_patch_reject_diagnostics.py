#!/usr/bin/env python3
import os
import pathlib
import subprocess
import tempfile
import textwrap
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
TEST_TMP_ROOT = pathlib.Path(
    os.environ.get("GKI_TEST_TMPDIR", pathlib.Path.home() / ".cache/gki-patch-reject-tests")
)
TEST_TMP_ROOT.mkdir(parents=True, exist_ok=True)
COLLECTOR = ROOT / ".github/actions/scan-patch-rejects/scan.sh"
ACTION = ROOT / ".github/actions/scan-patch-rejects/action.yml"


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
            self.assertTrue(output.is_dir())
            self.assertEqual(list(output.iterdir()), [])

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



if __name__ == "__main__":
    unittest.main()
