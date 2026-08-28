#!/usr/bin/env python3
import hashlib
import json
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from unittest import mock

from tools import kernelsu_semantic_freshness as tool


class KernelSUSemanticFreshnessTest(unittest.TestCase):
    def setUp(self):
        self.temporary = pathlib.Path(tempfile.mkdtemp(prefix="semantic-kernelsu-"))
        self.repository = self.temporary / "repository"
        self.workspace = self.temporary / "workspace"
        self.repository.mkdir()
        self.workspace.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Semantic Test")
        self.git("config", "user.email", "semantic@example.invalid")
        self.write("kernel/Kbuild", "stable kernel\n")
        self.write("kernel/setup.sh", "#!/bin/sh\nexit 0\n")
        (self.repository / "kernel/setup.sh").chmod(0o755)
        self.write(tool.CHANGED_PATH, "class WebUIActivity\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "retained integration")
        self.retained = self.text("rev-parse", "HEAD")
        self.kernel_tree = self.text("rev-parse", "HEAD:kernel")
        self.setup_blob = self.text("rev-parse", "HEAD:kernel/setup.sh")
        entries = subprocess.run(
            ["git", f"--git-dir={self.repository / '.git'}", "ls-tree", "-rz",
             self.retained, "--", "kernel"], check=True, stdout=subprocess.PIPE,
        ).stdout
        self.entries_sha256 = hashlib.sha256(entries).hexdigest()

        self.git("commit", "--allow-empty", "-q", "-m", "rewritten parent")
        self.parent = self.text("rev-parse", "HEAD")
        with (self.repository / tool.CHANGED_PATH).open("a") as stream:
            stream.write("line one\nline two\nline three\n")
        self.git("add", tool.CHANGED_PATH)
        self.git("commit", "-q", "-m", "manager only")
        self.live = self.text("rev-parse", "HEAD")
        self.live_tree = self.text("rev-parse", "HEAD^{tree}")
        self.git("commit", "--allow-empty", "-q", "-m", "live base")
        self.live_base = self.text("rev-parse", "HEAD")
        self.write_workspace()

    def tearDown(self):
        shutil.rmtree(self.temporary)

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repository), *args], check=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    def text(self, *args):
        return self.git(*args).stdout.strip()

    def write(self, relative, content):
        path = self.repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def write_workspace(self):
        (self.workspace / "build-gki-5.10.sh").write_text(
            f'readonly KERNELSU_COMMIT="{self.retained}"\n'
            f'readonly KERNELSU_BASE_COMMIT="{self.parent}"\n'
            'readonly EXPECTED_KERNELSU_VERSION="33239"\n'
        )
        config_path = self.workspace / ".github/config/android15-6.6.json"
        config_path.parent.mkdir(parents=True)
        config_path.write_text(json.dumps({
            "dependencies": {
                "kernelsu_next": self.retained,
                "kernelsu_base": self.parent,
            },
            "kernelsu_identity": {"version": 33239},
            "kernelsu_official_sync": {"commit": self.parent},
        }))

    def constants(self):
        values = {
            "RETAINED_INTEGRATION": self.retained,
            "RETAINED_BASE": self.parent,
            "LIVE_INTEGRATION": self.live,
            "LIVE_INTEGRATION_PARENT": self.parent,
            "LIVE_INTEGRATION_TREE": self.live_tree,
            "LIVE_BASE": self.live_base,
            "CONSUMED_KERNEL_TREE": self.kernel_tree,
            "CONSUMED_KERNEL_ENTRIES_SHA256": self.entries_sha256,
            "SETUP_BLOB": self.setup_blob,
        }
        stack = ExitStack()
        for name, value in values.items():
            stack.enter_context(mock.patch.object(tool, name, value))
        return stack

    def assert_current(self):
        with self.constants():
            return tool.assert_semantically_current(
                self.repository / ".git", self.live, self.live_base, self.workspace
            )

    def test_exact_manager_only_tuple_retains_both_calibrated_build_tuples(self):
        evidence = self.assert_current()
        self.assertEqual(evidence["changed_paths"], [tool.CHANGED_STATUS])
        self.assertEqual(evidence["changed_numstat"], [tool.CHANGED_NUMSTAT])
        self.assertEqual(evidence["consumed_kernel_tree"], self.kernel_tree)
        self.assertEqual(evidence["setup_mode"], "100755")

    def test_any_other_live_tuple_fails_closed(self):
        with self.constants(), self.assertRaisesRegex(
            tool.SemanticFreshnessError, "exact audited tuple"
        ):
            tool.assert_semantically_current(
                self.repository / ".git", self.parent, self.live_base, self.workspace
            )

    def test_exact_live_lookup_cannot_be_contaminated_by_ambiguous_local_ref(self):
        self.git("update-ref", tool.LIVE_INTEGRATION_REF, self.live)
        self.git("update-ref", tool.LIVE_BASE_REF, self.live_base)
        self.git("update-ref", "refs/tags/dev", self.retained)
        ambiguous = subprocess.run(
            ["git", "-C", str(self.repository), "rev-parse", "dev"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertIn("ambiguous", ambiguous.stderr)
        self.assertNotEqual(ambiguous.stdout.strip(), self.live_base)
        self.assertEqual(
            tool.exact_live_tuple(str(self.repository)),
            (self.live, self.live_base),
        )

    def test_changed_path_or_line_delta_fails_closed(self):
        with self.constants(), mock.patch.object(tool, "CHANGED_NUMSTAT", "2\t0\t" + tool.CHANGED_PATH):
            with self.assertRaisesRegex(tool.SemanticFreshnessError, "line delta"):
                tool.assert_semantically_current(
                    self.repository / ".git", self.live, self.live_base, self.workspace
                )

    def test_kernel_mode_blob_inventory_fails_closed(self):
        with self.constants(), mock.patch.object(tool, "CONSUMED_KERNEL_TREE", "0" * 40):
            with self.assertRaisesRegex(tool.SemanticFreshnessError, "kernel tree identity"):
                tool.assert_semantically_current(
                    self.repository / ".git", self.live, self.live_base, self.workspace
                )

    def test_moved_android12_build_pin_fails_closed(self):
        text = (self.workspace / "build-gki-5.10.sh").read_text().replace(self.retained, "0" * 40)
        (self.workspace / "build-gki-5.10.sh").write_text(text)
        with self.constants(), self.assertRaisesRegex(
            tool.SemanticFreshnessError, "Android12.*tuple moved"
        ):
            tool.assert_semantically_current(
                self.repository / ".git", self.live, self.live_base, self.workspace
            )

    def test_current_android15_tuple_is_derived_independently_from_android12(self):
        config_path = self.workspace / ".github/config/android15-6.6.json"
        config = json.loads(config_path.read_text())
        config["dependencies"]["kernelsu_next"] = "1" * 40
        config["dependencies"]["kernelsu_base"] = "2" * 40
        config["kernelsu_identity"]["version"] = 34567
        config["kernelsu_official_sync"]["commit"] = "2" * 40
        config_path.write_text(json.dumps(config))
        with self.constants():
            self.assertEqual(
                tool.pinned_tuples(self.workspace)["android15-6.6"],
                {"integration": "1" * 40, "base": "2" * 40, "version": 34567},
            )

    def test_historical_manager_only_exception_rejects_a_current_future_tuple(self):
        config_path = self.workspace / ".github/config/android15-6.6.json"
        config = json.loads(config_path.read_text())
        config["dependencies"]["kernelsu_next"] = "1" * 40
        config["dependencies"]["kernelsu_base"] = "2" * 40
        config["kernelsu_identity"]["version"] = 34567
        config["kernelsu_official_sync"]["commit"] = "2" * 40
        config_path.write_text(json.dumps(config))
        with self.constants(), self.assertRaisesRegex(
            tool.SemanticFreshnessError, "only to the retained Android15 tuple"
        ):
            tool.assert_semantically_current(
                self.repository / ".git", self.live, self.live_base, self.workspace
            )

    def test_android15_official_sync_must_match_current_base(self):
        config_path = self.workspace / ".github/config/android15-6.6.json"
        config = json.loads(config_path.read_text())
        config["kernelsu_official_sync"]["commit"] = "0" * 40
        config_path.write_text(json.dumps(config))
        with self.constants(), self.assertRaisesRegex(
            tool.SemanticFreshnessError, "official-sync tuple is incoherent"
        ):
            tool.pinned_tuples(self.workspace)


if __name__ == "__main__":
    unittest.main()
