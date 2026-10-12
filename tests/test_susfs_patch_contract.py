import copy
import gzip
import importlib.util
import os
import pathlib
import subprocess
import tempfile
import sys
import unittest

try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))


class SusfsLiveContextTest(unittest.TestCase):
    def setUp(self):
        from tools import susfs_patch_contract as tool
        self.tool = tool
        self.contract = tool.load_contract(ROOT)
        work = tempfile.TemporaryDirectory(dir=tool.scratch_directory())
        self.addCleanup(work.cleanup)
        self.root = pathlib.Path(work.name)
        path = self.root / tool.SOURCE_PATH
        path.parent.mkdir(parents=True)
        preimage = gzip.decompress((ROOT / "tests/fixtures/susfs-reviewed-preimage.c.gz").read_bytes())
        self.assertEqual(subprocess.check_output(["git", "hash-object", "--stdin"], input=preimage).decode().strip(),
                         self.contract["patches"][0]["before_blob"])
        path.write_bytes(preimage)
        tool.apply(self.contract, ROOT, self.root)
        self.postimage = path.read_bytes()
        # Exact context change from upstream 44a893a672c37caaf9c856fcf01b4191566e74ba;
        # the retained two __maybe_unused deltas and Toolkit fix are unchanged.
        old = (b"\t__maybe_unused size_t copied_size = 0;\n\n"
               b"\tif (!info) {\n\t\tinfo->err = -ENOMEM;\n"
               b"\t\tgoto out_copy_to_user;\n\t}\n")
        new = (b"\t__maybe_unused size_t copied_size = 0;\n\tint err = 0;\n\n"
               b"\tif (!info) {\n\t\terr = -ENOMEM;\n"
               b"\t\tif (copy_to_user(&((struct st_susfs_enabled_features __user*)*user_info)->err, &err, sizeof(err)))\n"
               b"\t\t\terr = -EFAULT;\n"
               b'\t\tSUSFS_LOGI("CMD_SUSFS_SHOW_ENABLED_FEATURES -> ret: %d\\n", err);\n'
               b"\t\treturn;\n\t}\n")
        self.assertEqual(self.postimage.count(old), 1)
        self.live = self.postimage.replace(old, new)
        self.repo = self.root / "audit.git"
        subprocess.run(["git", "init", "--bare", str(self.repo)], capture_output=True, check=True)

    def commit_source(self, raw, parent=None):
        def git(*args, data):
            env = dict(os.environ, GIT_AUTHOR_NAME="fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                       GIT_COMMITTER_NAME="fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
            return subprocess.check_output(["git", f"--git-dir={self.repo}", *args], input=data, env=env).decode().strip()
        blob = git("hash-object", "-w", "--stdin", data=raw)
        tree = git("mktree", data=f"100644 blob {blob}\tsusfs.c\n".encode())
        tree = git("mktree", data=f"040000 tree {tree}\tfs\n".encode())
        tree = git("mktree", data=f"040000 tree {tree}\tkernel_patches\n".encode())
        return git("commit-tree", tree, *(["-p", parent] if parent else []), data=b"source fixture\n")

    def audit(self, raw):
        head = self.commit_source(raw)
        return self.tool.audit_equivalent(self.contract, ROOT, self.repo, head)

    def live_preimage(self):
        path = self.root / self.tool.SOURCE_PATH
        path.write_bytes(self.live)
        toolkit = (ROOT / self.contract["patches"][1]["path"]).read_bytes()
        self.tool.isolated_apply(self.root, toolkit, "--reverse").check_returncode()
        return path.read_bytes().replace(b"__maybe_unused ", b"")

    def test_live_context_forward_and_idempotent_application(self):
        retained = [(ROOT / item["path"]).read_bytes() for item in self.contract["patches"]]
        path = self.root / self.tool.SOURCE_PATH
        for raw in (self.live_preimage(), self.live):
            with self.subTest(integrated=raw == self.live):
                path.write_bytes(raw)
                self.tool.apply(self.contract, ROOT, self.root)
                self.assertEqual(path.read_bytes(), self.live)
                self.tool.apply(self.contract, ROOT, self.root)
                self.assertEqual(path.read_bytes(), self.live)
        self.assertEqual(retained, [(ROOT / item["path"]).read_bytes() for item in self.contract["patches"]])

    def test_live_context_verify_applicability(self):
        for raw in (self.live_preimage(), self.live):
            with self.subTest(integrated=raw == self.live):
                head = self.commit_source(raw)
                evidence = self.tool.verify_applicability(self.contract, ROOT, self.repo, head)
                self.assertEqual(evidence["before_sha256"], self.tool.digest(raw))
                self.assertEqual(evidence["after_sha256"], self.tool.digest(self.live))

    def test_application_context_copy_preserves_exact_reviewed_deltas(self):
        for raw, applied in ((self.live_preimage(), False), (self.live, True)):
            for item in self.contract["patches"]:
                patch = (ROOT / item["path"]).read_bytes()
                adapted = self.tool.audit_patch(patch, item["patch_id"], raw, applied=applied)
                self.assertEqual([line for line in patch.splitlines() if line[:1] in (b"+", b"-")],
                                 [line for line in adapted.splitlines() if line[:1] in (b"+", b"-")])

    def test_application_rejects_semantic_partial_duplicate_and_scope_changes_atomically(self):
        path = self.root / self.tool.SOURCE_PATH
        for raw in (self.live_preimage(), self.live):
            changes = [
                raw.replace(b"copied_size = 0;", b"copied_size = 1;"),
                raw.replace(b"\t\terr = -ENOMEM;", b"\t\terr = -EINVAL;"),
                raw.replace(b"\tint err = 0;\n\n\tif (!info)", b"\tint err = 1;\n\n\tif (!info)"),
                raw.replace(b'!strcmp(info.release, "default")', b'strcmp(info.release, "default")'),
                raw + raw,
                b"#if 0\n" + raw + b"#endif\n",
            ]
            for owner in (b"copy_config_to_buf", b"susfs_get_enabled_features", b"susfs_set_uname"):
                changes.append(raw.replace(owner + b"(", b"other_" + owner + b"("))
            start = b"\twrite_seqlock(&susfs_uname_seqlock);\n"
            end = b"\t\t\t\tmy_uname.release, my_uname.version);\n"
            for opening, closing in ((b"\tif (info.err) {\n", b"\t}\n"),
                                     (b"#if 0\n", b"#endif\n"), (b"/*\n", b"*/\n")):
                changes.append(raw.replace(start, opening + start).replace(end, end + closing))
            declaration = b"static __maybe_unused int" if raw == self.live else b"static int"
            partial = b"static int" if raw == self.live else b"static __maybe_unused int"
            changes.append(raw.replace(declaration + b" copy_config_to_buf", partial + b" copy_config_to_buf"))
            changes.append(raw.replace(b"\t\tis_susfs_uname_set = false;", b"\t\tis_susfs_uname_set = true;")
                           if raw == self.live else raw.replace(b"DEFINE_STATIC_KEY_FALSE(susfs_is_uname_spoof_buffer_set);\n",
                                                               b"DEFINE_STATIC_KEY_FALSE(susfs_is_uname_spoof_buffer_set);\nbool is_susfs_uname_set = false;\n"))
            for changed in changes:
                with self.subTest(integrated=raw == self.live, sha256=self.tool.digest(changed)):
                    path.write_bytes(changed)
                    with self.assertRaises(self.tool.ContractError):
                        self.tool.apply(self.contract, ROOT, self.root)
                    self.assertEqual(path.read_bytes(), changed)

    def test_exact_null_error_context_drift_preserves_reviewed_deltas(self):
        for raw in (self.postimage, self.live, b"/* unrelated advance */\n" + self.live):
            with self.subTest(sha256=self.tool.digest(raw)):
                evidence = self.audit(raw)
                self.assertEqual(evidence["source_sha256"], self.tool.digest(raw))
                self.assertEqual(evidence["patches"][-1]["after_sha256"], self.tool.digest(raw))
                self.assertEqual([p["patch_id"] for p in evidence["patches"]], list(self.tool.PATCH_IDS))

    def test_context_drift_rejects_reverted_partial_and_changed_fixes(self):
        changes = (
            (b"static __maybe_unused int copy_config_to_buf", b"static int copy_config_to_buf"),
            (b"\t__maybe_unused size_t copied_size = 0;", b"\tsize_t copied_size = 0;"),
            (b"copied_size = 0;", b"copied_size = 1;"),
            (b"\t\tis_susfs_uname_set = false;", b"\t\tis_susfs_uname_set = true;"),
            (b'!strcmp(info.release, "default")', b'strcmp(info.release, "default")'),
            (b"\tint err = 0;\n\n\tif (!info)", b"\tint err = 1;\n\n\tif (!info)"),
            (b"\t\terr = -ENOMEM;", b"\t\terr = -EINVAL;"),
        )
        for before, after in changes:
            with self.subTest(change=before), self.assertRaises(self.tool.ContractError):
                self.audit(self.live.replace(before, after))

    def test_context_drift_rejects_wrong_function_ownership_and_duplicates(self):
        for name in (b"copy_config_to_buf", b"susfs_get_enabled_features", b"susfs_set_uname"):
            with self.subTest(owner=name), self.assertRaises(self.tool.ContractError):
                self.audit(self.live.replace(name + b"(", b"other_" + name + b"("))
        with self.assertRaises(self.tool.ContractError):
            self.audit(self.live + self.live)

    def test_context_drift_rejects_enclosing_semantic_scope_changes(self):
        start = b"\twrite_seqlock(&susfs_uname_seqlock);\n"
        end = b"\t\t\t\tmy_uname.release, my_uname.version);\n"
        for opening, closing in ((b"\tif (info.err) {\n", b"\t}\n"),
                                 (b"#if 0\n", b"#endif\n"),
                                 (b"/*\n", b"*/\n")):
            raw = self.live.replace(start, opening + start).replace(end, end + closing)
            with self.subTest(opening=opening), self.assertRaises(self.tool.ContractError):
                self.audit(raw)
        for opening, closing in ((b"#if 0\n", b"#endif\n"),
                                 (b"void other_owner(void) {\n", b"}\n")):
            with self.subTest(file_scope=opening), self.assertRaises(self.tool.ContractError):
                self.audit(opening + self.live + closing)
        raw = self.live.replace(b"#ifdef CONFIG_KSU_SUSFS_SPOOF_UNAME\n",
                                b"/*\n#ifdef CONFIG_KSU_SUSFS_SPOOF_UNAME\n")
        raw = raw.replace(b"void susfs_set_uname(", b"*/\nvoid susfs_set_uname(")
        with self.assertRaises(self.tool.ContractError):
            self.audit(raw)

    def test_context_adjusted_fix_is_still_unique_in_history(self):
        before = self.live.replace(b"static __maybe_unused int copy_config_to_buf", b"static int copy_config_to_buf")
        before = before.replace(b"\t__maybe_unused size_t copied_size = 0;", b"\tsize_t copied_size = 0;")
        head = None
        for raw in (before, self.live, before, self.live):
            head = self.commit_source(raw, head)
        with self.assertRaisesRegex(self.tool.ContractError, "ambiguous"):
            self.tool.audit_equivalent(self.contract, ROOT, self.repo, head)

    def test_context_adjusted_history_preserves_reviewed_order(self):
        def without_annotations(raw):
            return raw.replace(b"__maybe_unused ", b"")
        path = self.root / self.tool.SOURCE_PATH
        path.write_bytes(self.live)
        toolkit = (ROOT / self.contract["patches"][1]["path"]).read_bytes()
        self.tool.isolated_apply(self.root, toolkit, "--reverse").check_returncode()
        first_only = path.read_bytes()
        base = without_annotations(first_only)
        for middle in (first_only, without_annotations(self.live)):
            head = None
            for raw in (base, middle, self.live):
                head = self.commit_source(raw, head)
            if middle == first_only:
                evidence = self.tool.audit_equivalent(self.contract, ROOT, self.repo, head)
                self.assertEqual([p["patch_id"] for p in evidence["history"]], list(self.tool.PATCH_IDS))
            else:
                with self.assertRaisesRegex(self.tool.ContractError, "order"):
                    self.tool.audit_equivalent(self.contract, ROOT, self.repo, head)


class SusfsPatchContractTest(unittest.TestCase):
    def test_open_redirect_is_required_with_nomount(self):
        spec = importlib.util.spec_from_file_location("inventory", ROOT / "tools/compiled-config-inventory.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertIn("CONFIG_KSU_SUSFS_OPEN_REDIRECT", module.WILD_FULL_BUILTIN_SYMBOLS)
        self.assertNotIn("CONFIG_KSU_SUSFS_OPEN_REDIRECT", module.WILD_FULL_DISABLED_SYMBOLS)

    def test_immutable_patch_identity_rejects_commit_order_and_blob_changes(self):
        from tools import susfs_patch_contract as tool
        contract = tool.load_contract(ROOT)
        for mutation in ("commit", "order", "blob", "scope"):
            bad = copy.deepcopy(contract)
            if mutation == "commit":
                bad["patches"][0]["commit"] = "0" * 40
            elif mutation == "order":
                bad["patches"].reverse()
            elif mutation == "blob":
                bad["patches"][0]["sha256"] = "0" * 64
            else:
                bad["patches"][0]["path"] = "../outside.patch"
            with self.subTest(mutation=mutation), self.assertRaises(tool.ContractError):
                tool.validate_contract(bad, ROOT)

    def test_live_source_drift_fails_closed(self):
        from tools import susfs_patch_contract as tool
        contract = tool.load_contract(ROOT)
        tool.assert_live(contract, contract["commit"], ROOT)
        with self.assertRaisesRegex(tool.ContractError, "moved"):
            tool.assert_live(contract, "0" * 40, ROOT)

    def test_patch_file_tampering_fails_before_source_mutation(self):
        from tools import susfs_patch_contract as tool
        contract = tool.load_contract(ROOT)
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for item in contract["patches"]:
                path = root / item["path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes((ROOT / item["path"]).read_bytes() + b"tampered\n")
            with self.assertRaisesRegex(tool.ContractError, "SHA-256"):
                tool.validate_contract(contract, root)


if __name__ == "__main__":
    unittest.main()
