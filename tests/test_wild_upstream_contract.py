#!/usr/bin/env python3
import hashlib
import importlib.util
import inspect
import json
import os
import pathlib
import re
import subprocess
import tarfile
import textwrap
import tempfile
import unittest
from unittest import mock


try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
BUILD = ROOT / "build-gki-5.10.sh"
ANDROID15_BUILD = ROOT / "build-gki-6.6.sh"
ANDROID15_CONFIG = ROOT / ".github/config/android15-6.6.json"
NETWORKING_ACTION = ROOT / ".github/actions/networking/action.yml"
RELEASE_NOTES = ROOT / ".github/config/RELEASE_NOTES.md"
BTF_ACTION = ROOT / ".github/actions/btf/action.yml"
BTF_PATCHES = ROOT / ".github/actions/btf/patches"
BTF_HOST_COMPAT_PATCH = (
    ROOT / ".github/patches/android12-5.10-resolve-btfids-host-cflags.patch"
)
KERNEL_FIXES_ACTION = ROOT / ".github/actions/kernel-fixes/action.yml"
PERFORMANCE_ACTION = ROOT / ".github/actions/performance/action.yml"
SET_CONFIG_ACTION = ROOT / ".github/actions/set-kernel-config/action.yml"
SUSFS_ACTION = ROOT / ".github/actions/susfs/action.yml"
KERNELSU_ACTION = ROOT / ".github/actions/kernelsu/action.yml"
CONFIG_INVENTORY = ROOT / "tools/compiled-config-inventory.py"
FUSE_BPF_BACKPORT_PATCH = (
    ROOT / ".github/patches/android12-5.10-fuse-bpf-v1.1-backport.patch"
)
FUSE_BPF_REVIEW_SOURCE = "57c89fe4fd924ec89d73e5a57f74494b8df72eb3"
FUSE_BPF_REVIEW_SOURCE_ARCHIVE_SHA256 = (
    "fe25d14cc96908832aeb208dd3f12f5870f2b5f744ce9da0f69ef451134d7584"
)
FUSE_BPF_ANDROID12_ORACLE_REPOSITORY = (
    "https://github.com/Anything-at-25-00/"
    "android_kernel_common_android12-5.10.git"
)
FUSE_BPF_ANDROID12_ORACLE_COMMIT = "f99abc7db9cb13b0519475b328f55ebdad6c4d34"
FUSE_BPF_ANDROID12_READDIR_SHA256 = (
    "cdebcb8c9e78bfa8b266ad028e14176d187fd235b79c0e50498393190ac4e655"
)


def assignment(text: str, name: str) -> str:
    matches = re.findall(
        rf'^readonly {re.escape(name)}="([^"]*)"$', text, re.MULTILINE
    )
    if len(matches) != 1:
        raise AssertionError(f"ambiguous assignment: {name}")
    return matches[0]


def function_region(text: str, name: str, following: str) -> str:
    start = text.index(f"{name}() {{")
    end = text.index(f"\n{following}() {{", start)
    return text[start:end]


def patch_file_postimage_projection(patch: str, relative: str) -> str:
    start = patch.index(f"--- a/{relative}\n")
    endings = [
        index for marker in ("\ndiff --git ", "\n--- a/")
        if (index := patch.find(marker, start + 1)) != -1
    ]
    end = min(endings) if endings else -1
    section = patch[start:] if end == -1 else patch[start:end]
    return "\n".join(
        line[1:] for line in section.splitlines()
        if line.startswith((" ", "+")) and not line.startswith("+++")
    ) + "\n"


def patch_file_section(patch: str, relative: str) -> str:
    start = patch.index(f"--- a/{relative}\n")
    endings = [
        index for marker in ("\ndiff --git ", "\n--- a/")
        if (index := patch.find(marker, start + 1)) != -1
    ]
    end = min(endings) if endings else -1
    return patch[start:] if end == -1 else patch[start:end] + "\n"


class WildUpstreamReleaseAndIdentityContractTests(unittest.TestCase):
    REVIEWED_THROUGH = "e0ecd61219baaa0c3eae821246e31136302fd0dc"

    @classmethod
    def setUpClass(cls) -> None:
        cls.android12 = BUILD.read_text()
        cls.android15 = ANDROID15_BUILD.read_text()
        cls.target = json.loads(ANDROID15_CONFIG.read_text())
        cls.refresh = json.loads(
            (ROOT / "reproducibility/android15-6.6-component-refresh.json").read_text()
        )
    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "fuse_source_work"):
            cls.fuse_source_work.cleanup()

    @classmethod
    def fuse_bpf_applied_file(cls, relative: str) -> tuple[str, bool]:
        archive_value = os.environ.get("GKI_FUSE_BPF_EXACT_SOURCE_ARCHIVE")
        if not archive_value:
            return (
                patch_file_postimage_projection(
                    FUSE_BPF_BACKPORT_PATCH.read_text(), relative
                ),
                False,
            )

        if not hasattr(cls, "fuse_source_root"):
            archive = pathlib.Path(archive_value)
            archive_sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()
            if archive_sha256 != FUSE_BPF_REVIEW_SOURCE_ARCHIVE_SHA256:
                raise AssertionError(
                    f"exact reviewed-source archive SHA-256 is {archive_sha256}, "
                    f"expected {FUSE_BPF_REVIEW_SOURCE_ARCHIVE_SHA256}"
                )
            cls.fuse_source_work = tempfile.TemporaryDirectory(
                prefix="fuse-bpf-exact-source-", dir=os.environ.get("TMPDIR")
            )
            cls.fuse_source_root = pathlib.Path(cls.fuse_source_work.name)
            with tarfile.open(archive, "r:gz") as source:
                source.extractall(cls.fuse_source_root, filter="data")
            applied = subprocess.run(
                [
                    "patch", "--batch", "--forward", "--fuzz=0", "-p1",
                    "-i", str(FUSE_BPF_BACKPORT_PATCH),
                ],
                cwd=cls.fuse_source_root,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            if applied.returncode != 0:
                raise AssertionError(
                    f"complete exact-source patch failed:\n"
                    f"{applied.stdout}{applied.stderr}"
                )
            rejects = list(cls.fuse_source_root.rglob("*.rej"))
            if rejects:
                raise AssertionError(f"complete exact-source patch rejects: {rejects}")

        return (cls.fuse_source_root / relative).read_text(), True

    pass

    pass

    def test_android15_direct_build_rejects_stale_calibration(self) -> None:
        preflight = self.android15.split('REPOSITORY_COMMIT="$(git', 1)[0]
        self.assertIn(
            'CALIBRATION_STATE="$(json_value candidate_calibration.status)"',
            preflight,
        )
        self.assertIn("stale)", preflight)
        self.assertIn("run the Android15 refresh workflow", preflight)

    def test_review_boundary_is_exact_frozen_wildkernels_main(self) -> None:
        expected = "e0ecd61219baaa0c3eae821246e31136302fd0dc"
        self.assertEqual(self.REVIEWED_THROUGH, expected)
        self.assertEqual(
            assignment(self.android12, "WILDKERNELS_UPDATES_THROUGH_COMMIT"),
            expected,
        )
        self.assertEqual(self.target["wild_updates_through_commit"], "222173a6397e27bcc6461d4600c3ecb5d8ac61da")
        self.assertEqual(self.target["wild_updates_through_date"], "2026-10-24")

    def test_config_line_trimming_preserves_quoted_values_without_xargs(self) -> None:
        host = function_region(
            self.android12, "apply_config_list", "apply_patch_required"
        )
        self.assertNotIn("| xargs", host)
        self.assertIn("sed -e 's/^[[:space:]]*//'", host)
        self.assertIn("-e 's/[[:space:]]*$//'", host)

    pass

    def test_both_families_verify_pinned_selinux_identity(self) -> None:
        from tools import bakasu_source
        self.assertIn('kernel/feature/selinux_hide.c', bakasu_source.IMMUTABLE)
        for text, workspace, family in (
                (self.android12, 'WORKSPACE', 'android12'),
                (self.android15, 'REPO_ROOT', 'android15')):
            self.assertIn(
                f'python3 "${workspace}/tools/bakasu_source.py" --workspace "${workspace}" '
                f'--family {family} --verify "$KERNEL_DIR/BakaSU"', text)
            self.assertNotIn('tools/selinux_hide_compat.py', text)

    def test_fuse_bpf_explicitly_enables_bpf_syscall_on_both_targets(self) -> None:
        android12_fuse = function_region(
            self.android12, "setup_fuse_bpf", "apply_ptrace_patch"
        )
        self.assertIn("set_config CONFIG_BPF_SYSCALL y", android12_fuse)
        self.assertIn("set_config CONFIG_BPF_SYSCALL y", self.android15)
        inventory = CONFIG_INVENTORY.read_text()
        builtin = inventory.split("WILD_FULL_BUILTIN_SYMBOLS = (", 1)[1].split(
            ")", 1
        )[0]
        self.assertIn('"CONFIG_BPF_SYSCALL"', builtin)
        self.assertIn('"CONFIG_BPF_SYSCALL=y"', self.android15)

    def test_cifs_xattr_is_builtin_and_compiled_output_is_checked_on_both_targets(self) -> None:
        texts = {
            "Android 12": self.android12,
            "Android 15": self.android15,
        }
        for label, text in texts.items():
            with self.subTest(target=label):
                self.assertIn("CONFIG_CIFS_XATTR=y", text)
                self.assertNotIn("CONFIG_CIFS_XATTR=ys", text)
        self.assertIn(
            'assert_config_enabled "$config_file" CONFIG_CIFS_XATTR', self.android12
        )
        self.assertIn('"CONFIG_CIFS_XATTR=y",', self.android15)

    def test_bbr3_is_the_compiled_default_on_both_targets(self) -> None:
        android12_networking = function_region(
            self.android12, "setup_networking", "setup_droidspaces"
        )
        self.assertIn("CONFIG_TCP_CONG_BBR=y", android12_networking)
        self.assertIn("set_config CONFIG_TCP_CONG_BBR3 y", android12_networking)
        self.assertIn("disable_config CONFIG_DEFAULT_BBR", android12_networking)
        self.assertIn("set_config CONFIG_DEFAULT_BBR3 y", android12_networking)
        self.assertIn(
            "set_config CONFIG_DEFAULT_TCP_CONG '\"bbr3\"'",
            android12_networking,
        )
        self.assertNotIn("CONFIG_DEFAULT_BBR=y", android12_networking)
        self.assertNotIn('CONFIG_DEFAULT_TCP_CONG="bbr"', android12_networking)
        self.assertIn(
            'assert_config_explicitly_disabled "$config_file" CONFIG_DEFAULT_BBR',
            self.android12,
        )
        self.assertIn(
            'assert_config_value "$config_file" CONFIG_DEFAULT_TCP_CONG '\
            "'\"bbr3\"'",
            self.android12,
        )

        android15_networking = self.android15[
            self.android15.index("# Wild networking profile"):
            self.android15.index("# DroidSpaces KMI-generation")
        ]
        self.assertIn("CONFIG_TCP_CONG_BBR=y", android15_networking)
        self.assertIn("set_config CONFIG_TCP_CONG_BBR3 y", android15_networking)
        self.assertIn("disable_config CONFIG_DEFAULT_BBR", android15_networking)
        self.assertIn("set_config CONFIG_DEFAULT_BBR3 y", android15_networking)
        self.assertIn(
            "set_config CONFIG_DEFAULT_TCP_CONG '\"bbr3\"'",
            android15_networking,
        )
        self.assertNotIn("CONFIG_DEFAULT_BBR=y", android15_networking)
        self.assertNotIn('CONFIG_DEFAULT_TCP_CONG="bbr"', android15_networking)
        for compiled_line in (
            '"CONFIG_TCP_CONG_BBR=y",',
            '"CONFIG_TCP_CONG_BBR3=y",',
            '"# CONFIG_DEFAULT_BBR is not set",',
            '"CONFIG_DEFAULT_BBR3=y",',
            "'CONFIG_DEFAULT_TCP_CONG=\"bbr3\"',",
        ):
            self.assertIn(compiled_line, self.android15)

    def test_disabled_config_oracle_allows_absence_but_bbr_default_is_exact(
        self,
    ) -> None:
        generic = function_region(
            self.android12,
            "assert_config_disabled",
            "assert_config_explicitly_disabled",
        )
        exact = function_region(
            self.android12,
            "assert_config_explicitly_disabled",
            "assert_config_value",
        )
        probe = f'''set -Eeuo pipefail
die() {{ printf 'ERROR: %s\\n' "$*" >&2; exit 1; }}
{generic}
{exact}
"$1" "$2" "$3"
'''
        cases = (
            ("assert_config_disabled", "", "CONFIG_NTSYNC", True),
            (
                "assert_config_disabled",
                "# CONFIG_NTSYNC is not set\n",
                "CONFIG_NTSYNC",
                True,
            ),
            (
                "assert_config_disabled",
                "CONFIG_NTSYNC=n\n",
                "CONFIG_NTSYNC",
                False,
            ),
            (
                "assert_config_disabled",
                "CONFIG_NTSYNC=y\n",
                "CONFIG_NTSYNC",
                False,
            ),
            ("assert_config_explicitly_disabled", "", "CONFIG_DEFAULT_BBR", False),
            (
                "assert_config_explicitly_disabled",
                "# CONFIG_DEFAULT_BBR is not set\n",
                "CONFIG_DEFAULT_BBR",
                True,
            ),
            (
                "assert_config_explicitly_disabled",
                "CONFIG_DEFAULT_BBR=n\n",
                "CONFIG_DEFAULT_BBR",
                False,
            ),
        )
        with tempfile.TemporaryDirectory(
            prefix=".config-oracle-", dir=os.environ["TMPDIR"]
        ) as work:
            config = pathlib.Path(work) / ".config"
            for helper, contents, key, succeeds in cases:
                with self.subTest(helper=helper, contents=contents):
                    config.write_text(contents)
                    result = subprocess.run(
                        ["bash", "-s", "--", helper, str(config), key],
                        input=probe,
                        text=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        check=False,
                    )
                    self.assertEqual(result.returncode == 0, succeeds, result.stderr)

    def test_android12_wild_full_addons_are_requested_and_compiled_builtin(self) -> None:
        setup_ntsync = function_region(
            self.android12, "setup_ntsync", "setup_fuse_bpf"
        )
        setup_fuse_bpf = function_region(
            self.android12, "setup_fuse_bpf", "apply_ptrace_patch"
        )
        oracle = function_region(
            self.android12, "assert_config_oracle", "setup_build_environment"
        )
        enforced = function_region(
            self.android12,
            "enforce_official_config_oracle",
            "apply_kernel_branding",
        )

        self.assertIn("ntsync_compat_android12-5.10.patch", setup_ntsync)
        self.assertIn("common/ntsync/ntsync_base.patch", setup_ntsync)
        self.assertIn("set_config CONFIG_NTSYNC y", setup_ntsync)
        self.assertIn("FUSE_BPF_BACKPORT_PATCH", setup_fuse_bpf)
        self.assertIn("FUSE_BPF_BACKPORT_SHA256", setup_fuse_bpf)
        self.assertIn("set_config CONFIG_FUSE_BPF y", setup_fuse_bpf)
        self.assertIn("set_config CONFIG_USER_NS y", enforced)
        for symbol in ("CONFIG_USER_NS", "CONFIG_NTSYNC", "CONFIG_FUSE_BPF"):
            self.assertIn(
                f'assert_config_enabled "$config_file" {symbol}', oracle
            )
            self.assertNotIn(f"disable_config {symbol}", enforced)

        main = self.android12[
            self.android12.index("\nmain() {"):
            self.android12.index('\n}\n\nmain "$@"')
        ]
        self.assertLess(main.index("setup_droidspaces"), main.index("setup_ntsync"))
        self.assertLess(main.index("setup_ntsync"), main.index("setup_fuse_bpf"))
        self.assertLess(main.index("setup_fuse_bpf"), main.index("apply_ptrace_patch"))

    def test_android12_fuse_bpf_backport_is_pinned_and_runtime_complete(self) -> None:
        self.assertEqual(
            assignment(self.android12, "FUSE_BPF_BACKPORT_SOURCE_COMMIT"),
            "f5f4199c102aa676998b42abff60d071385c1c0c",
        )
        self.assertRegex(
            assignment(self.android12, "FUSE_BPF_BACKPORT_SHA256"),
            r"^[0-9a-f]{64}$",
        )
        self.assertEqual(
            assignment(self.android12, "FUSE_BPF_ANDROID12_ORACLE_REPOSITORY"),
            FUSE_BPF_ANDROID12_ORACLE_REPOSITORY,
        )
        self.assertEqual(
            assignment(self.android12, "FUSE_BPF_ANDROID12_ORACLE_COMMIT"),
            FUSE_BPF_ANDROID12_ORACLE_COMMIT,
        )
        self.assertEqual(
            assignment(self.android12, "FUSE_BPF_ANDROID12_READDIR_SHA256"),
            FUSE_BPF_ANDROID12_READDIR_SHA256,
        )
        for name, expected in (
            ("FUSE_BPF_ANDROID12_PREPARATION_COMMIT", "9d701c7f06e63e586813b4ee447b4737525adaf1"),
            ("FUSE_BPF_ANDROID12_V1_COMMIT", "eb5dd451b205d5c45477954130fc8489f79c69b8"),
            ("FUSE_BPF_ANDROID12_FIX_TIP_COMMIT", "0b29091202e9fca489a0b0239ea5335134d4b363"),
            ("FUSE_BPF_ANDROID12_ABI_FIX_COMMIT", "b88257a5ada7f58f3816c7cce89a4325f59a1ca5"),
        ):
            with self.subTest(name=name):
                self.assertEqual(assignment(self.android12, name), expected)
        setup = function_region(self.android12, "setup_fuse_bpf", "apply_ptrace_patch")
        for marker in (
            "config FUSE_BPF",
            "fuse-$(CONFIG_FUSE_BPF) += backing.o",
            "BPF_PROG_TYPE_FUSE",
            "fuse_bpf_init",
            "struct fuse_bpf_args",
        ):
            self.assertIn(marker, setup)
        patch = FUSE_BPF_BACKPORT_PATCH.read_text()
        for marker in (
            FUSE_BPF_ANDROID12_ORACLE_REPOSITORY,
            FUSE_BPF_ANDROID12_ORACLE_COMMIT,
            FUSE_BPF_ANDROID12_READDIR_SHA256,
            "9d701c7f06e63e586813b4ee447b4737525adaf1",
            "eb5dd451b205d5c45477954130fc8489f79c69b8",
            "0b29091202e9fca489a0b0239ea5335134d4b363",
            "b88257a5ada7f58f3816c7cce89a4325f59a1ca5",
        ):
            self.assertIn(marker, patch)
        self.assertIn('"android12_compile_oracle": {', self.android12)

    def test_android12_fuse_bpf_oracle_followups_are_integrated(self) -> None:
        fuse_uapi, _ = self.fuse_bpf_applied_file("include/uapi/linux/fuse.h")
        for marker in (
            "uint32_t padding;",
            "uint64_t padding2;",
            "uint64_t padding3;",
        ):
            self.assertIn(marker, fuse_uapi)

        bpf_uapi, _ = self.fuse_bpf_applied_file("include/uapi/linux/bpf.h")
        abi_guard = """#ifndef __GENKSYMS__ // ANDROID CRC kabi preservation hack
	BPF_PROG_TYPE_FUSE,
#endif
"""
        self.assertIn(abi_guard, bpf_uapi)

        directory, _ = self.fuse_bpf_applied_file("fs/fuse/dir.c")
        self.assertIn("canonical_path->dentry = fer.result;", directory)
        self.assertIn("canonical_path->dentry = ERR_PTR(-ENOMEM);", directory)
        self.assertIn("canonical_path->dentry = ERR_PTR(err);", directory)

        passthrough, _ = self.fuse_bpf_applied_file("fs/fuse/passthrough.c")
        self.assertIn(
            "!((passthrough_filp->f_path.mnt->mnt_flags & MNT_READONLY) ||",
            passthrough,
        )
        self.assertNotIn(
            "passthrough_filp->f_path.mnt->mnt_flags | MNT_READONLY",
            passthrough,
        )

        inotify, _ = self.fuse_bpf_applied_file(
            "fs/notify/inotify/inotify_user.c"
        )
        self.assertIn("struct path alteredpath = {};", inotify)
        self.assertIn("if (IS_ERR(alteredpath.dentry)) {", inotify)
        self.assertIn("ret = PTR_ERR(alteredpath.dentry);", inotify)
        self.assertIn("goto path_put_and_out;", inotify)
        self.assertIn("path_put_and_out:\n\tpath_put(canonical_path);", inotify)

        file_source, fully_applied = self.fuse_bpf_applied_file("fs/fuse/file.c")
        nonregular = "if (!S_ISREG(inode->i_mode))\n\t\treturn 0;"
        if fully_applied:
            self.assertLess(
                file_source.index(nonregular),
                file_source.index("WARN_ON(wbc->for_reclaim);"),
            )
        else:
            self.assertLess(
                file_source.index(nonregular),
                file_source.index("Inode is always written before"),
            )

    def test_fuse_bpf_review_fixture_does_not_pin_current_source(self) -> None:
        for method_name in (
            "test_android12_fuse_bpf_file_put_hunk_matches_selected_source",
            "test_android12_fuse_bpf_readdir_function_matches_selected_tip",
            "test_android12_fuse_bpf_mount_option_errors_use_parse_context",
        ):
            source = inspect.getsource(getattr(type(self), method_name))
            self.assertNotIn("SELECTED_HEAD_COMMIT", source, method_name)

    def test_android12_fuse_bpf_file_put_hunk_matches_selected_source(self) -> None:

        text, fully_applied = self.fuse_bpf_applied_file("fs/fuse/file.c")
        if fully_applied:
            start = text.index("void fuse_release_common(")
            end = text.index("\nstatic int fuse_open(", start)
            text = text[start:end]
        self.assertIn(
            "fuse_file_put(ra->inode, ff, ff->fm->fc->auto_submounts, isdir);",
            text,
        )
        self.assertNotIn("ff->fm->fc->destroy, isdir", text)

    def test_android12_fuse_bpf_readdir_function_matches_selected_tip(self) -> None:
        text, fully_applied = self.fuse_bpf_applied_file("fs/fuse/readdir.c")
        signature = "int fuse_readdir(struct file *file, struct dir_context *ctx)"
        if not fully_applied:
            self.test_android12_fuse_bpf_readdir_patch_is_context_anchored()
            return

        canonical_prefix = f"""{signature}
{{
	struct fuse_file *ff = file->private_data;
	struct inode *inode = file_inode(file);
	int err;

#ifdef CONFIG_FUSE_BPF
	struct fuse_err_ret fer;
	bool allow_force;
	bool force_again = false;
	bool is_continued = false;

again:
	fer = fuse_bpf_backing(inode, struct fuse_read_io,
			       fuse_readdir_initialize, fuse_readdir_backing,
			       fuse_readdir_finalize,
			       file, ctx, &force_again, &allow_force, is_continued);
	if (force_again && !IS_ERR(fer.result)) {{
		is_continued = true;
		goto again;
	}}

	if (fer.ret)
		return PTR_ERR(fer.result);
#endif

	if (fuse_is_bad(inode))
"""

        self.assertEqual(text.count(signature), 1)
        start = text.index(signature)
        self.assertEqual(text[start:start + len(canonical_prefix)], canonical_prefix)
        opening = start + len(signature) + 1
        self.assertEqual(text[opening], "{")
        depth = 0
        closing = None
        for offset, character in enumerate(text[opening:], opening):
            if character == "{":
                depth += 1
            elif character == "}":
                depth -= 1
                if depth == 0:
                    closing = offset
                    break
        self.assertIsNotNone(closing)
        function = text[start:closing + 1]
        outside = text[:start] + text[closing + 1:]

        self.assertEqual(function.count("struct fuse_file *ff = file->private_data;"), 1)
        self.assertEqual(function.count("struct inode *inode = file_inode(file);"), 1)
        self.assertEqual(function.count("\tint err;"), 1)
        self.assertEqual(function.count("struct fuse_err_ret fer;"), 1)
        self.assertEqual(function.count("\nagain:\n"), 1)
        self.assertNotIn("struct fuse_err_ret fer;", outside)
        self.assertNotIn("\nagain:\n", outside)
        self.assertEqual(function.count("{"), function.count("}"))
        self.assertNotIn("#endif\n{\n", function)

    def test_android12_fuse_bpf_readdir_patch_is_context_anchored(self) -> None:
        signature = "int fuse_readdir(struct file *file, struct dir_context *ctx)"
        selected_function = f"""{signature}
{{
	struct fuse_file *ff = file->private_data;
	struct inode *inode = file_inode(file);
	int err;

	if (fuse_is_bad(inode))
		return -EIO;

	mutex_lock(&ff->readdir.lock);

	err = UNCACHED;
	if (ff->open_flags & FOPEN_CACHE_DIR)
		err = fuse_readdir_cached(file, ctx);
	if (err == UNCACHED)
		err = fuse_readdir_uncached(file, ctx);

	mutex_unlock(&ff->readdir.lock);

	return err;
}}
"""
        oracle_function = f"""{signature}
{{
	struct fuse_file *ff = file->private_data;
	struct inode *inode = file_inode(file);
	int err;

#ifdef CONFIG_FUSE_BPF
	struct fuse_err_ret fer;
	bool allow_force;
	bool force_again = false;
	bool is_continued = false;

again:
	fer = fuse_bpf_backing(inode, struct fuse_read_io,
			       fuse_readdir_initialize, fuse_readdir_backing,
			       fuse_readdir_finalize,
			       file, ctx, &force_again, &allow_force, is_continued);
	if (force_again && !IS_ERR(fer.result)) {{
		is_continued = true;
		goto again;
	}}

	if (fer.ret)
		return PTR_ERR(fer.result);
#endif

	if (fuse_is_bad(inode))
		return -EIO;

	mutex_lock(&ff->readdir.lock);

	err = UNCACHED;
	if (ff->open_flags & FOPEN_CACHE_DIR)
		err = fuse_readdir_cached(file, ctx);
	if (err == UNCACHED)
		err = fuse_readdir_uncached(file, ctx);

	mutex_unlock(&ff->readdir.lock);

	return err;
}}
"""

        with tempfile.TemporaryDirectory(
            prefix="fuse-bpf-readdir-context-", dir=os.environ.get("TMPDIR")
        ) as work_value:
            work = pathlib.Path(work_value)
            source = work / "fs/fuse/readdir.c"
            source.parent.mkdir(parents=True)
            # The selected source's signature is line 588.  Four preceding
            # integration lines reproduce the production placement drift while
            # preserving the selected function itself byte-for-byte.
            prefix = ["/* selected-source line */\n"] * 587
            prefix[19:25] = [
                "\n",
                "\tif (!fc->do_readdirplus)\n",
                "\t\treturn false;\n",
                "\tif (!fc->readdirplus_auto)\n",
                "\t\treturn true;\n",
                "\tif (test_and_clear_bit(FUSE_I_ADVISE_RDPLUS, &fi->state))\n",
            ]
            source.write_text(
                "".join(prefix)
                + "/* preceding integration line */\n" * 4
                + selected_function
            )
            patch_path = work / "readdir.patch"
            patch_path.write_text(
                patch_file_section(
                    FUSE_BPF_BACKPORT_PATCH.read_text(), "fs/fuse/readdir.c"
                )
            )
            applied = subprocess.run(
                [
                    "patch", "--batch", "--forward", "--fuzz=0", "-p1",
                    "-i", str(patch_path),
                ],
                cwd=work,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            self.assertEqual(
                applied.returncode, 0, f"{applied.stdout}{applied.stderr}"
            )

            text = source.read_text()
            start = text.index(signature)
            self.assertEqual(
                text[start:start + len(oracle_function)], oracle_function
            )

    def test_android12_fuse_bpf_mount_option_errors_use_parse_context(self) -> None:
        text, fully_applied = self.fuse_bpf_applied_file("fs/fuse/inode.c")
        if fully_applied:
            self.assertEqual(text.count("static int fuse_parse_param("), 1)
            start = text.index("static int fuse_parse_param(")
            end = text.index("\nstatic void fuse_free_fsc(", start)
            function = text[start:end]
            self.assertEqual(function.count("return invalfc(fsc,"), 11)
            self.assertNotIn("invalfc(fc,", function)
        else:
            self.assertEqual(text.count("return invalfc(fsc,"), 2)
            self.assertNotIn("return invalfc(fc,", text)

    def test_android12_fuse_bpf_args_keep_bool_one_bit_semantics(self) -> None:
        text, fully_applied = self.fuse_bpf_applied_file("fs/fuse/fuse_i.h")
        fields = (
            "force", "noreply", "nocreds", "in_pages", "out_pages",
            "user_pages", "out_argvar", "page_zeroing", "page_replace",
            "may_block",
        )
        if fully_applied:
            for field in fields:
                with self.subTest(field=field):
                    self.assertEqual(text.count(f"bool {field}:1;"), 1)
                    self.assertNotRegex(
                        text, rf"(?m)^\s*(?:signed\s+)?int {field}:1;"
                    )
        else:
            patch = FUSE_BPF_BACKPORT_PATCH.read_text()
            for field in fields:
                with self.subTest(field=field):
                    self.assertNotIn(f"+\tint {field}:1;", patch)
                    self.assertNotIn(f"-\tbool {field}:1;", patch)
        self.assertIn("struct fuse_in_arg in_args[FUSE_MAX_IN_ARGS];", text)
        self.assertIn("struct fuse_arg out_args[FUSE_MAX_OUT_ARGS];", text)

    def test_android12_fuse_bpf_reply_flow_matches_selected_tip(self) -> None:
        text, fully_applied = self.fuse_bpf_applied_file("fs/fuse/dev.c")
        reply = """\
\tif (oh.error)
\t\terr = nbytes != sizeof(oh) ? -EINVAL : 0;
\telse
\t\terr = copy_out_args(cs, req->args, nbytes);
\tfuse_copy_finish(cs);
"""
        canonical = (
            "if (!err && req->in.h.opcode == FUSE_CANONICAL_PATH && !oh.error)"
        )
        lookup = """\
\tif (!err && (req->in.h.opcode == FUSE_LOOKUP ||
\t\t     req->in.h.opcode == (FUSE_LOOKUP | FUSE_POSTFILTER)) &&
\t\treq->args->out_args[1].size == sizeof(struct fuse_entry_bpf_out)) {
"""
        required = (reply, canonical, lookup) if fully_applied else (canonical, lookup)
        for marker in required:
            self.assertIn(marker, text)
        self.assertNotIn("if (oh.error)\n\t}", text)
        if fully_applied:
            self.assertLess(text.index(reply), text.index(canonical))
        self.assertLess(text.index(canonical), text.index(lookup))

        if fully_applied:
            start = text.index("static ssize_t fuse_dev_do_write")
            end = text.index("\nstatic ssize_t fuse_dev_write", start)
            function = text[start:end]
            self.assertEqual(function.count("{"), function.count("}"))
            self.assertEqual(function.count("\nout:\n"), 1)
            self.assertEqual(function.count("\ncopy_finish:\n"), 1)
            self.assertLess(function.index("\nout:\n"), function.index("\ncopy_finish:\n"))
            self.assertIn(
                "copy_finish:\n\tfuse_copy_finish(cs);\n\tgoto out;\n}", function
            )
        else:
            patch = FUSE_BPF_BACKPORT_PATCH.read_text()
            start = patch.index("--- a/fs/fuse/dev.c\n")
            end = patch.index("\ndiff --git ", start + 1)
            dev_patch = patch[start:end]
            for untouched in (
                "-\tif (oh.error)", "-\t\terr = nbytes != sizeof(oh)",
                "-\telse", "-\t\terr = copy_out_args(cs, req->args, nbytes)",
                "-\tfuse_copy_finish(cs)",
            ):
                self.assertNotIn(untouched, dev_patch)

    def test_wild_full_compiled_inventory_contract_is_shared_by_both_pipelines(self) -> None:
        inventory = CONFIG_INVENTORY.read_text()
        expected = (
            "CONFIG_KSU", "CONFIG_KSU_SUSFS", "CONFIG_BBG",
            "CONFIG_USER_NS", "CONFIG_NTSYNC", "CONFIG_FUSE_FS",
            "CONFIG_FUSE_BPF", "CONFIG_TCP_CONG_BBR",
            "CONFIG_TCP_CONG_BBR3", "CONFIG_DEFAULT_BBR3",
            "CONFIG_NET_SCH_FQ", "CONFIG_CIFS", "CONFIG_CIFS_XATTR",
            "CONFIG_WIREGUARD", "CONFIG_PID_NS", "CONFIG_SYSVIPC",
            "CONFIG_POSIX_MQUEUE", "CONFIG_IPC_NS", "CONFIG_DEVTMPFS",
            "CONFIG_BINFMT_MISC", "CONFIG_DEBUG_INFO_BTF", "CONFIG_KALLSYMS",
            "CONFIG_KALLSYMS_ALL", "CONFIG_BPF_EVENTS", "CONFIG_KPROBE_EVENTS",
            "CONFIG_UPROBES", "CONFIG_UPROBE_EVENTS", "CONFIG_OVERLAY_FS",
            "CONFIG_TMPFS", "CONFIG_TMPFS_XATTR", "CONFIG_TMPFS_POSIX_ACL",
            "CONFIG_UNICODE", "CONFIG_LTO_CLANG_FULL",
        )
        for symbol in expected:
            self.assertIn(f'"{symbol}"', inventory)
        self.assertIn("WILD_FULL_BUILTIN_SYMBOLS", inventory)
        self.assertIn("validate_wild_full_contract", inventory)
        self.assertIn('"wild_full_contract": wild_full_contract', inventory)
        for build in (self.android12, self.android15):
            self.assertIn("compiled-config-inventory.py", build)

    pass

    pass

    pass

    pass

    pass

    pass

    def test_both_families_preserve_pinned_baka_identity_and_review(self):
        from tools import bakasu_contract
        android12 = bakasu_contract.selected_identity(bakasu_contract.active_selection(ROOT, 'android12'))
        android15 = bakasu_contract.selected_identity(bakasu_contract.active_selection(ROOT, 'android15'))
        self.assertEqual(assignment(self.android12, 'KERNELSU_COMMIT'), android12['commit'])
        self.assertEqual(assignment(self.android12, 'EXPECTED_KERNELSU_VERSION'), str(android12['version']))
        self.assertEqual(self.target['dependencies']['bakasu'], android15['commit'])
        self.assertEqual(self.target['kernelsu_identity'], android15)
        self.assertEqual(self.refresh['kernelsu'], android15)
        self.assertEqual(assignment(self.android12, 'WILDKERNELS_UPDATES_THROUGH_COMMIT'), self.REVIEWED_THROUGH)
        self.assertEqual(self.target['wild_updates_through_commit'], '222173a6397e27bcc6461d4600c3ecb5d8ac61da')
        for text in (self.android12, self.android15):
            self.assertIn('"root_pin_integrity":', text)
            self.assertNotIn('kernelsu_official_sync', text)
            self.assertNotIn('github.com/pershoot/KernelSU-Next', text)


class WildUpstreamBtfContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.build = BUILD.read_text()
        self.action = BTF_ACTION.read_text()

    def test_audited_upstream_and_pahole_identities_are_exact(self) -> None:
        expected = {
            "WILDKERNELS_UPDATES_THROUGH_COMMIT":
                "e0ecd61219baaa0c3eae821246e31136302fd0dc",
            "PAHOLE_TAG": "v1.31",
            "PAHOLE_TAG_REF": "refs/tags/v1.31",
            "PAHOLE_TAG_OBJECT": "4d202bc8faa53ada367b7ac5f10db9efc62ec898",
            "PAHOLE_COMMIT": "1f2805b6eef104df3125143c949b391f6122e5b9",
        }
        for name, value in expected.items():
            self.assertEqual(assignment(self.build, name), value)
        self.assertIn(
            'assert_remote_tag_identity pahole "$PAHOLE_REPOSITORY"', self.build
        )

    def test_upstream_btf_patch_payloads_are_frozen(self) -> None:
        expected = {
            "0001-ANDROID-GKI-rework-the-ANDROID_KABI_USE-macro-to-not.patch":
                "f07f7b0c3656d70fb82ac1c548d7ac37a2f641b3afc4e2e28713d946fa740776",
            "0001-libbpf-remove-feature-detection-BTF.patch":
                "9d080fb2b95f66650372c761c70dc4986963bf9b773a5cc21388754ad0c5eb26",
            "0002-resolve_btfids-inherit-host-linker-flags.patch":
                "54fc9834742032495a38ab898fad2a0a2e06a8ed401afe9253bdc2741769fa11",
            "0003-btf-emit-xdp-buff.patch":
                "a10713384bfb3068713b69ac1cd45074bbcbb73cd3cbd117c88116247dcc9fe3",
            "0004-resolve_btfids-elf-word.patch":
                "dd0006e9f4663fd1e23cea08fc62532fb66b054bba26088e3d435736bfd56d31",
        }
        actual_paths = {path.name: path for path in BTF_PATCHES.glob("*.patch")}
        self.assertEqual(set(actual_paths), set(expected))
        for name, digest in expected.items():
            actual = hashlib.sha256(actual_paths[name].read_bytes()).hexdigest()
            self.assertEqual(actual, digest, name)

    pass

    pass

    def test_host_fix_precedes_compile_and_target_toolchain_is_unchanged(self) -> None:
        main = self.build[
            self.build.index("\nmain() {"):self.build.index("\nmain \"$@\"")
        ]
        self.assertLess(main.index("apply_kernel_fixes"), main.index("prepare_legacy_build"))
        self.assertLess(main.index("prepare_legacy_build"), main.index("build_normal_kernel"))

        run_build = function_region(
            self.build, "run_legacy_build", "assert_kernelsu_build_identity"
        )
        for assignment_text in (
            'CC="$BUILD_CC"',
            'CXX="$BUILD_CXX"',
            'HOSTCC="$HOST_CC_COMMAND"',
            'HOSTCXX="$HOST_CXX_COMMAND"',
        ):
            self.assertEqual(
                sum(
                    line.strip().startswith(assignment_text)
                    for line in run_build.splitlines()
                ),
                1,
            )
        self.assertNotIn("CC=gcc", run_build)
        self.assertNotIn('HOSTCC="$BUILD_CC"', run_build)
        self.assertNotIn('HOSTCXX="$BUILD_CXX"', run_build)
        self.assertFalse(
            any(
                line.strip().startswith('CC="$HOST_CC_COMMAND"')
                for line in run_build.splitlines()
            )
        )
        self.assertFalse(
            any(
                line.strip().startswith('CXX="$HOST_CXX_COMMAND"')
                for line in run_build.splitlines()
            )
        )
        self.assertIn('LTO="$LTO_MODE"', run_build)
        self.assertEqual(
            assignment(self.build, "HOST_CC_COMMAND"),
            "env PATH=/usr/bin:/bin /usr/bin/clang",
        )
        self.assertEqual(
            assignment(self.build, "HOST_CXX_COMMAND"),
            "env PATH=/usr/bin:/bin /usr/bin/clang++",
        )
        self.assertEqual(
            assignment(self.build, "TOOLCHAIN_NAME"),
            "zyc-clang-17.0.0-20230725",
        )

    pass

    def test_btf_output_change_is_fail_closed_and_old_evidence_is_preserved(self) -> None:
        zero = "0" * 64
        hashes = [
            assignment(self.build, name)
            for name in (
                "EXPECTED_NORMAL_IMAGE_SHA256",
                "EXPECTED_NORMALIZED_CONFIG_SHA256",
            )
        ]
        self.assertNotIn(("EXPECTED_BYPASS" + "_IMAGE_SHA256"), self.build)
        source = assignment(self.build, "CONFIG_HASH_CALIBRATION_SOURCE")
        approval = json.loads(
            (ROOT / "reproducibility/latest-component-refresh-approval.json").read_text()
        )
        if hashes == [zero, zero]:
            self.assertTrue(source.endswith("-pending") or source == "pending-bakasu-9097b1a1-root-core")
            self.assertEqual(
                approval["status"],
                "bakasu-migration-pending" if source == "pending-bakasu-9097b1a1-root-core" else "component-refresh-awaiting-approved-calibration",
            )
        else:
            self.assertTrue(
                all(re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes)
            )
            self.assertTrue(all(value != zero for value in hashes))
            spec = importlib.util.spec_from_file_location(
                "nomount_approval_test", ROOT / "tests/test_nomount_contract.py"
            )
            helper = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(helper)
            helper.NoMountContractTests().assert_android12_frozen_calibration_source(source, approval)
        archived = json.loads(
            (ROOT / "tests/fixtures/android12-run402-approval.json").read_text()
        )
        self.assertEqual(archived["forgejo_run_id"], 402)
        self.assertEqual(
            archived["candidate_repository_commit"],
            "a12cf2c82fe10f787df72c1be593720abf704694",
        )

    pass
    def setUp(self) -> None:
        self.build = BUILD.read_text()


    def test_host_retry_is_bounded_preserves_status_and_stops_after_success(self) -> None:
        source = self.build.replace(
            'readonly NETWORK_RETRY_DELAY="5"',
            'readonly NETWORK_RETRY_DELAY="0"',
        )
        source = source.rsplit('\nmain "$@"', 1)[0]
        probe = r'''
attempts=0
flaky() {
  attempts=$((attempts + 1))
  (( attempts >= 3 ))
}
retry_network transient flaky
[[ "$attempts" == 3 ]]

attempts=0
always_fails() {
  attempts=$((attempts + 1))
  return 17
}
if retry_network terminal always_fails; then
  exit 90
else
  rc=$?
fi
[[ "$rc" == 17 ]]
[[ "$attempts" == 5 ]]
'''
        result = subprocess.run(
            ["bash"],
            input=source + probe,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("transient attempt"), 2)
        self.assertEqual(result.stderr.count("terminal attempt"), 4)
        self.assertIn("terminal failed after 5 attempts with status 17", result.stderr)

    def test_host_network_calls_use_bounded_retry_without_tls_bypass(self) -> None:
        self.assertEqual(assignment(self.build, "MAX_NETWORK_ATTEMPTS"), "5")
        self.assertEqual(assignment(self.build, "NETWORK_RETRY_DELAY"), "5")
        self.assertEqual(assignment(self.build, "MAX_SYNC_ATTEMPTS"), "5")
        self.assertEqual(assignment(self.build, "SYNC_RETRY_DELAY"), "5")
        for token in (
            'retry_network "$label fetch" timeout',
            'retry_network_capture "$label live ref lookup" timeout',
            'retry_network_capture "$label tag lookup" timeout',
            'retry_network "repo launcher download"',
            'clone_repository kernel_patches',
            'clone_repository AnyKernel3',
            'clone_exact_repository BakaSU "$KERNEL_DIR/BakaSU" "$BAKASU_REPOSITORY" "$KERNELSU_COMMIT"',
            'clone_repository SUSFS',
            'retry_network "Baseband-guard setup script download"',
            'retry_network "Baseband-guard setup" baseband_guard_setup_once',
            'clone_repository Droidspaces-OSS',
            'retry_network "pahole source fetch"',
            'retry_network "pahole submodule fetch"',
            'retry_network "experimental toolchain archive download"',
        ):
            self.assertIn(token, self.build)
        self.assertNotIn("--insecure", self.build)
        self.assertNotIn("GIT_SSL_NO_VERIFY", self.build)
        self.assertNotRegex(self.build, r"(?:^|\s)-k(?:\s|$)")

    pass

    def test_refresh_network_helper_retries_then_fails_closed(self) -> None:
        path = ROOT / "tools/refresh_android12_components.py"
        spec = importlib.util.spec_from_file_location("refresh_retry_contract", path)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        success = mock.Mock(stdout=b"ok", stderr=b"", returncode=0)
        with (
            mock.patch.object(
                module,
                "run",
                side_effect=[
                    module.RefreshError("one"),
                    module.RefreshError("two"),
                    success,
                ],
            ) as run,
            mock.patch.object(module.time, "sleep") as sleep,
        ):
            self.assertIs(
                module.run_network(["git", "fetch"], label="probe"), success
            )
        self.assertEqual(run.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

        with (
            mock.patch.object(
                module,
                "run",
                side_effect=module.RefreshError("terminal"),
            ) as run,
            mock.patch.object(module.time, "sleep") as sleep,
        ):
            with self.assertRaisesRegex(
                module.RefreshError, "failed after 5 attempts"
            ):
                module.run_network(["git", "fetch"], label="probe")
        self.assertEqual(run.call_count, 5)
        self.assertEqual(sleep.call_count, 4)

    pass


if __name__ == "__main__":
    unittest.main()
