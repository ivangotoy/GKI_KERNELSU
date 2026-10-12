#!/usr/bin/env python3
"""Preserve Android's fs trace include in the reviewed SUSFS super.c hunk.

Only context is adapted. The dependency patch remains byte-for-byte intact;
the generated patch and its input identities are recorded separately.
"""
import argparse
import hashlib
import json
import pathlib
import re
import tempfile
import subprocess

try:
    from .susfs_patch_contract import isolated_apply, scratch_directory
except ImportError:
    from susfs_patch_contract import isolated_apply, scratch_directory


class ContextError(RuntimeError):
    pass


LEGACY_SHA256 = "3422e5530873503d246efb0fa28482d45ab77c22faf6b100ee95fae716cf1439"
ADAPTER = "susfs-super-trace-context-v1"
PATCH_PATH = "kernel_patches/50_add_susfs_in_gki-android15-6.6.patch"
HEADER = b'''@@ -37,9 +37,17 @@
 #include <linux/lockdep.h>
 #include <linux/user_namespace.h>
 #include <linux/fs_context.h>
+#ifdef CONFIG_KSU_SUSFS
+#include <linux/susfs_def.h>
+#endif // #ifdef CONFIG_KSU_SUSFS
 #include <uapi/linux/mount.h>
 #include "internal.h"
\x20
+#ifdef CONFIG_KSU_SUSFS_SUS_MOUNT
+extern bool susfs_is_current_ksu_domain(void);
+extern struct static_key_true susfs_is_sdcard_android_data_not_decrypted;
+#endif // #ifdef CONFIG_KSU_SUSFS_SUS_MOUNT
+
 static int thaw_super_locked(struct super_block *sb, enum freeze_holder who);
\x20
 static LIST_HEAD(super_blocks);
'''

SECOND = b'@@ -1272,6 +1280,22 @@ int get_anon_bdev(dev_t *p)\n {\n \tint dev;\n \n+#ifdef CONFIG_KSU_SUSFS_SUS_MOUNT\n+\tif (static_branch_unlikely(&susfs_is_sdcard_android_data_not_decrypted)) {\n+\t\tif (susfs_is_current_ksu_domain()) {\n+\t\t\tdev = ida_alloc_range(&unnamed_dev_ida, DEFAULT_KSU_MNT_MINOR_DEV, (1 << MINORBITS) - 1,\n+\t\t\t\tGFP_ATOMIC);\n+\t\t\tif (dev == -ENOSPC)\n+\t\t\t\tdev = -EMFILE;\n+\t\t\tif (dev < 0)\n+\t\t\t\treturn dev;\n+\n+\t\t\t*p = MKDEV(0, dev);\n+\t\t\treturn 0;\n+\t\t}\n+\t}\n+#endif // #ifdef CONFIG_KSU_SUSFS_SUS_MOUNT\n+\n \t/*\n \t * Many userspace utilities consider an FSID of 0 invalid.\n \t * Always return at least 1 from get_anon_bdev.\n'

# 72997d3 moves only the guarded extern declarations beside unnamed_dev_ida.
# Match the complete ordered bodies of either reviewed layout, never a subset.
CURRENT_HEADER = HEADER.split(b'+#ifdef CONFIG_KSU_SUSFS_SUS_MOUNT\n')[0].replace(
    b'@@ -37,9 +37,17 @@', b'@@ -37,6 +37,9 @@')
DECLARATIONS = b'''@@ -1257,6 +1260,11 @@ void emergency_thaw_all(void)
\x20
 static DEFINE_IDA(unnamed_dev_ida);
\x20
+#ifdef CONFIG_KSU_SUSFS_SUS_MOUNT
+extern bool susfs_is_current_ksu_domain(void);
+extern struct static_key_true susfs_is_sdcard_android_data_not_decrypted;
+#endif // #ifdef CONFIG_KSU_SUSFS_SUS_MOUNT
+
 /**
  * get_anon_bdev - Allocate a block device for filesystems which don't have one.
  * @p: Pointer to a dev_t.
'''


def hunks(section):
    """Validate the file header and counts; compare hunk bytes, not Git metadata."""
    lines = section.splitlines(keepends=True)
    if (len(lines) < 4 or not re.fullmatch(rb'index [0-9a-f]+\.\.[0-9a-f]+ 100644\n', lines[0])
            or lines[1:3] != [b'--- a/fs/super.c\n', b'+++ b/fs/super.c\n']):
        raise ContextError("SUSFS super.c file header is malformed")
    result = []
    position = 3
    while position < len(lines):
        # A blank separator between file diffs carries no hunk content.
        if lines[position:] == [b'\n']:
            break
        header = lines[position]
        match = re.fullmatch(rb'@@ -([0-9]+),([0-9]+) \+([0-9]+),([0-9]+) @@[^\n]*\n', header)
        if not match:
            raise ContextError("SUSFS super.c hunk header is malformed")
        position += 1
        body = []
        while position < len(lines) and lines[position][:1] in (b' ', b'+', b'-'):
            body.append(lines[position])
            position += 1
        if (sum(line[:1] in (b' ', b'-') for line in body) != int(match[2]) or
                sum(line[:1] in (b' ', b'+') for line in body) != int(match[4])):
            raise ContextError("SUSFS super.c hunk counts are malformed")
        result.append((header, b''.join(body)))
    return result


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def adapt(raw, original, expected_sha256):
    if digest(raw) != expected_sha256:
        raise ContextError("SUSFS source patch SHA-256 mismatch")
    if digest(raw) == LEGACY_SHA256:
        return raw
    start = b"diff --git a/fs/super.c b/fs/super.c\n"
    if raw.count(start) != 1:
        raise ContextError("SUSFS super.c header hunk changed or is ambiguous")
    section = raw.split(start)[1].split(b"diff --git ")[0]
    parsed = hunks(section)
    expected = [body for _, body in parsed]
    layouts = [(HEADER, SECOND), (CURRENT_HEADER, DECLARATIONS, SECOND)]
    if expected not in [[hunk.split(b"\n", 1)[1] for hunk in layout] for layout in layouts]:
        raise ContextError("SUSFS super.c upstream hunk content changed or is ambiguous")
    upstream_header = b"".join(parsed[0])
    if raw.count(upstream_header) != 1:
        raise ContextError("SUSFS super.c header hunk is ambiguous")
    preimage = b"".join(line[1:] for line in HEADER.splitlines(keepends=True) if line.startswith(b" "))
    boundary = b'#include "internal.h"\n\n'
    # Blank lines may advance without semantics. No arbitrary includes, macros,
    # declarations, or comments are accepted inside this reviewed boundary.
    pattern = re.escape(preimage).replace(re.escape(boundary),
        re.escape(b'#include "internal.h"\n') + rb'(?P<gap>\n(?:#include <trace/hooks/fs.h>\n\n{1,2})?)')
    matches = list(re.finditer(pattern, original))
    if len(matches) != 1:
        raise ContextError("SUSFS super.c preimage changed or is ambiguous")
    for marker in (b"#include <linux/susfs_def.h>",
                   b"extern bool susfs_is_current_ksu_domain(void);",
                   b"extern struct static_key_true susfs_is_sdcard_android_data_not_decrypted;"):
        if marker in original:
            raise ContextError("SUSFS super.c additions already present")
    for body in expected[1:]:
        preimage = b"".join(line[1:] for line in body.splitlines(keepends=True)
                            if line.startswith((b" ", b"-")))
        if original.count(preimage) != 1:
            raise ContextError("SUSFS get_anon_bdev preimage changed or is ambiguous")
    gap = matches[0]["gap"]
    if original.count(b"#include <trace/hooks/fs.h>") != gap.count(b"#include <trace/hooks/fs.h>"):
        raise ContextError("Android fs trace include is duplicated or outside the reviewed boundary")
    extra = gap[1:]
    header = upstream_header.replace(b' #include "internal.h"\n \n',
                            b' #include "internal.h"\n \n' +
                            b"".join(b" " + line for line in extra.splitlines(keepends=True)))
    count = len(extra.splitlines())
    header = re.sub(rb'^@@ -(\d+),(\d+) \+(\d+),(\d+) @@',
                    lambda m: b'@@ -' + m[1] + f',{int(m[2]) + count} +'.encode() +
                    m[3] + f',{int(m[4]) + count} @@'.encode(), header)
    adapted = raw.replace(upstream_header, header, 1)
    # All super.c hunks must apply with exact context, independently of the
    # historical GNU patch policy used for the other files in this dependency.
    super_patch = start + adapted.split(start)[1].split(b"diff --git ")[0]
    with tempfile.TemporaryDirectory(prefix="susfs-super-", dir=scratch_directory()) as directory:
        path = pathlib.Path(directory) / "fs/super.c"
        path.parent.mkdir()
        path.write_bytes(original)
        result = isolated_apply(directory, super_patch, "--check")
        if result.returncode:
            raise ContextError("SUSFS super.c exact-context check failed: " + result.stderr.decode())
    return adapted


def evidence(raw, original, adapted, expected_sha256):
    if adapt(raw, original, expected_sha256) != adapted:
        raise ContextError("SUSFS adapted patch differs from verified source adaptation")
    return dict(adapter=ADAPTER, original_sha256=expected_sha256,
                adapted_sha256=digest(adapted), super_before_sha256=digest(original),
                mode="unchanged" if raw == adapted else "adapted")


def validate_evidence(record, raw, original, adapted, expected_sha256):
    if record != evidence(raw, original, adapted, expected_sha256):
        raise ContextError("SUSFS adapter evidence is inconsistent with immutable inputs")
    return record


def load_evidence(root, susfs_commit, common_commit):
    """Recompute against immutable source objects before any result consumes it."""
    if not all(re.fullmatch('[0-9a-f]{40}', value) for value in (susfs_commit, common_commit)):
        raise ContextError("SUSFS adapter requires exact source commits")
    raw = subprocess.check_output(['git', '-C', str(root / 'susfs4ksu'), 'show',
                                   susfs_commit + ':' + PATCH_PATH])
    original = subprocess.check_output(['git', '-C', str(root / 'kernel/common'), 'show',
                                        common_commit + ':fs/super.c'])
    if (root / 'susfs4ksu' / PATCH_PATH).read_bytes() != raw:
        raise ContextError("SUSFS original dependency patch changed")
    record = json.loads((root / 'susfs-source-context.json').read_text())
    return validate_evidence(record, raw, original,
                             (root / 'susfs-source-context.patch').read_bytes(), digest(raw))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("patch", type=pathlib.Path)
    parser.add_argument("common", type=pathlib.Path)
    parser.add_argument("expected_sha256")
    parser.add_argument("output", type=pathlib.Path)
    parser.add_argument("--evidence", type=pathlib.Path, required=True)
    args = parser.parse_args()
    try:
        raw = args.patch.read_bytes()
        original = (args.common / "fs/super.c").read_bytes()
        result = adapt(raw, original, args.expected_sha256)
        record = evidence(raw, original, result, args.expected_sha256)
        with args.output.open("xb") as output:
            output.write(result)
        with args.evidence.open("x") as output:
            output.write(json.dumps(record, indent=2, sort_keys=True) + "\n")
    except (OSError, ContextError) as error:
        parser.error(str(error))
    print(json.dumps(record, sort_keys=True))


if __name__ == "__main__":
    main()
