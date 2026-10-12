#!/usr/bin/env python3
import json
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

from tools import kernel_patches_semantic_freshness as tool


class KernelPatchesSemanticFreshnessTest(unittest.TestCase):
    def setUp(self):
        self.temporary = pathlib.Path(tempfile.mkdtemp(prefix="semantic-kernel-patches-"))
        self.repository = self.temporary / "repository"
        self.workspace = self.temporary / "workspace"
        self.repository.mkdir()
        self.workspace.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Semantic Test")
        self.git("config", "user.email", "semantic@example.invalid")
        self.stable_paths = {
            "common/android12.patch": "android12 stable\n",
            "common/android15.patch": "android15 stable\n",
            "common/mem_opt_prefetch.patch": "prefetch stable\n",
            "common/clear_page_16bytes_align.patch": "align stable\n",
        }
        for path, content in self.stable_paths.items():
            self.write_repo(path, content)
        self.write_repo(tool.SEMANTIC_CHANGED_PATH, "base android16 patch\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "semantic parent")
        self.parent = self.git_text("rev-parse", "HEAD")
        base_tree = self.git_text("rev-parse", "HEAD^{tree}")
        self.pin12 = self.commit_tree(base_tree, "retained android12 pin")
        self.pin15 = self.commit_tree(base_tree, "retained android15 pin")
        self.write_workspace(self.pin12, self.pin15)

    def tearDown(self):
        shutil.rmtree(self.temporary)

    def git(self, *args, input_text=None):
        return subprocess.run(
            ["git", "-C", str(self.repository), *args],
            input=input_text,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )

    def git_text(self, *args, input_text=None):
        return self.git(*args, input_text=input_text).stdout.strip()

    def write_repo(self, relative, content):
        path = self.repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def commit_tree(self, tree, subject, *parents):
        command = ["commit-tree", tree]
        for parent in parents:
            command.extend(["-p", parent])
        return self.git_text(*command, input_text=subject + "\n")

    def live_commit(self, marker, *, subject="arbitrary semantic tip subject",
                    parent=None, extra_path=None, second_parent=None):
        parent = parent or self.parent
        self.git("reset", "-q", "--hard", parent)
        self.write_repo(tool.SEMANTIC_CHANGED_PATH, f"android16 live {marker}\n")
        if extra_path is not None:
            self.write_repo(extra_path, f"tampered {marker}\n")
        self.git("add", ".")
        tree = self.git_text("write-tree")
        parents = [parent]
        if second_parent is not None:
            parents.append(second_parent)
        return self.commit_tree(tree, subject, *parents)

    def write_workspace(self, pin12, pin15):
        (self.workspace / "build-gki-5.10.sh").write_text(
            f'readonly KERNEL_PATCHES_COMMIT="{pin12}"\n'
            'require_dir "$KERNEL_PATCHES_DIR/.git"\n'
            'use "$KERNEL_PATCHES_DIR/common/android12.patch"\n'
        )
        (self.workspace / "build-gki-6.6.sh").write_text(
            'use "$BUILD_ROOT/kernel_patches/common/android15.patch"\n'
            'use "$BUILD_ROOT/kernel_patches/$PREFETCH_PATCH_REL"\n'
            'use "$BUILD_ROOT/kernel_patches/$ALIGN_PATCH_REL"\n'
        )
        config = {
            "dependencies": {"kernel_patches": pin15},
            "build_profile": {"performance_patches": [
                {"path": "common/mem_opt_prefetch.patch"},
                {"path": "common/clear_page_16bytes_align.patch"},
            ]},
        }
        config_path = self.workspace / ".github/config/android15-6.6.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(config))

    def assert_current(self, live):
        with mock.patch.object(tool, "SEMANTIC_PARENT", self.parent):
            return tool.assert_semantically_current(
                self.repository / ".git", live, self.workspace)

    def fetch_depth_one(self, repository, revision):
        subprocess.run(
            [
                "git", f"--git-dir={repository}", "fetch", "--force", "--no-tags",
                "--depth=1", str(self.repository), revision,
            ],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )

    def test_multiple_arbitrary_live_commit_ids_are_accepted(self):
        live_ids = [self.live_commit("one"), self.live_commit("two")]
        self.assertEqual(len(set(live_ids)), 2)
        for live in live_ids:
            with self.subTest(live=live):
                evidence = self.assert_current(live)
                self.assertEqual(evidence["live"], live)
                self.assertEqual(evidence["parent"], self.parent)
                self.assertEqual(evidence["changed_paths"], [tool.SEMANTIC_CHANGED_PATH])

    def test_wrong_raw_parent_header_is_rejected(self):
        live = self.live_commit("parent", parent=self.pin12)
        with self.assertRaisesRegex(tool.SemanticFreshnessError, "sole semantic parent"):
            self.assert_current(live)

    def test_multiple_raw_parent_headers_are_rejected(self):
        live = self.live_commit("merge", second_parent=self.pin12)
        with self.assertRaisesRegex(tool.SemanticFreshnessError, "sole semantic parent"):
            self.assert_current(live)

    def test_zero_raw_parent_headers_are_rejected(self):
        tree = self.git_text("rev-parse", f"{self.parent}^{{tree}}")
        live = self.commit_tree(tree, "parentless arbitrary subject")
        with self.assertRaisesRegex(tool.SemanticFreshnessError, "sole semantic parent"):
            self.assert_current(live)

    def test_shallow_boundary_uses_raw_parent_header(self):
        live = self.live_commit("shallow")
        audit = self.temporary / "audit.git"
        subprocess.run(
            ["git", "init", "--bare", "-q", str(audit)],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        for revision in (self.pin12, self.pin15, live, self.parent):
            self.fetch_depth_one(audit, revision)

        self.assertEqual(
            tool.git_text(audit, "rev-list", "--parents", "-n", "1", live),
            live,
        )
        with mock.patch.object(tool, "SEMANTIC_PARENT", self.parent):
            evidence = tool.assert_semantically_current(audit, live, self.workspace)
        self.assertEqual(evidence["parent"], self.parent)

    def test_subject_churn_is_accepted_with_exact_security_boundaries(self):
        live = self.live_commit(
            "subject-churn",
            subject="Add KABI broken BBRv3 for android16-6.12",
        )
        evidence = self.assert_current(live)
        self.assertEqual(evidence["live"], live)
        self.assertEqual(evidence["parent"], self.parent)
        self.assertEqual(evidence["changed_paths"], [tool.SEMANTIC_CHANGED_PATH])

    def test_changed_path_tampering_is_rejected(self):
        live = self.live_commit("path", extra_path="common/unconsumed-extra.patch")
        with self.assertRaisesRegex(tool.SemanticFreshnessError, "changed-path set is not exact"):
            self.assert_current(live)

    def test_consumed_mode_and_blob_tampering_is_rejected_for_both_targets(self):
        cases = (
            ("android12-5.10", "common/android12.patch"),
            ("android15-6.6", "common/android15.patch"),
        )
        for target, path in cases:
            for mutation in ("blob", "mode"):
                with self.subTest(target=target, mutation=mutation):
                    self.git("reset", "-q", "--hard", self.parent)
                    if mutation == "blob":
                        self.write_repo(path, f"tampered {target} blob\n")
                        self.git("add", path)
                    else:
                        self.git("update-index", "--chmod=+x", path)
                    bad_tree = self.git_text("write-tree")
                    bad_pin = self.commit_tree(
                        bad_tree, f"tampered {target} {mutation} pin"
                    )
                    pin12 = bad_pin if target == "android12-5.10" else self.pin12
                    pin15 = bad_pin if target == "android15-6.6" else self.pin15
                    self.write_workspace(pin12, pin15)
                    live = self.live_commit(
                        f"{target}-{mutation}",
                        subject="Add KABI broken BBRv3 for android16-6.12",
                    )
                    with self.assertRaisesRegex(
                        tool.SemanticFreshnessError,
                        rf"mode/blob identity changed for {target}: {path}",
                    ):
                        self.assert_current(live)

    def test_git_metadata_directory_is_excluded_from_consumed_blobs(self):
        paths = tool.consumed_paths(self.workspace)["android12-5.10"]
        self.assertNotIn(".git", paths)
        self.assertIn("common/android12.patch", paths)

    def test_new_literal_patch_consumer_is_included_and_fails_closed(self):
        new_path = "common/new-literal.patch"
        build = self.workspace / "build-gki-5.10.sh"
        build.write_text(
            build.read_text() + f'use "$KERNEL_PATCHES_DIR/{new_path}"\n'
        )
        self.assertIn(
            new_path,
            tool.consumed_paths(self.workspace)["android12-5.10"],
        )
        live = self.live_commit("literal-consumer")
        with self.assertRaisesRegex(
            tool.SemanticFreshnessError,
            rf"absent or not a regular blob: .*:{new_path}",
        ):
            self.assert_current(live)

    def test_other_git_path_is_not_excluded(self):
        metadata_file = ".git/HEAD"
        build = self.workspace / "build-gki-5.10.sh"
        build.write_text(
            build.read_text() + f'use "$KERNEL_PATCHES_DIR/{metadata_file}"\n'
        )
        self.assertIn(
            metadata_file,
            tool.consumed_paths(self.workspace)["android12-5.10"],
        )
        live = self.live_commit("nested-metadata-consumer")
        with self.assertRaisesRegex(
            tool.SemanticFreshnessError,
            rf"absent or not a regular blob: .*:{metadata_file}",
        ):
            self.assert_current(live)

    def test_new_dynamic_consumer_is_rejected(self):
        build = self.workspace / "build-gki-5.10.sh"
        build.write_text(
            build.read_text() + 'use "$KERNEL_PATCHES_DIR/$NEW_PATCH_REL"\n'
        )
        with self.assertRaisesRegex(
            tool.SemanticFreshnessError,
            r"unresolved Android12 kernel_patches consumer: \$NEW_PATCH_REL",
        ):
            tool.consumed_paths(self.workspace)

    def test_new_consumer_of_android16_patch_is_rejected(self):
        build = self.workspace / "build-gki-5.10.sh"
        build.write_text(
            build.read_text()
            + f'use "$KERNEL_PATCHES_DIR/{tool.SEMANTIC_CHANGED_PATH}"\n'
        )
        live = self.live_commit("consumer")
        with self.assertRaisesRegex(tool.SemanticFreshnessError, "now consumed"):
            self.assert_current(live)


if __name__ == "__main__":
    unittest.main()
