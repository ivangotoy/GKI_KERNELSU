"""Keep the SUSFS vfs_statx hunk applying on kernels that check vfs_getattr's error.

Stable commit "fs/stat.c: avoid harmless garbage value problem in vfs_statx_path()"
adds `if (error) goto out_path;` right after vfs_statx's vfs_getattr call, which
is where the SUS_KSTAT block of 50_add_susfs_in_gki-*.patch is inserted. Add the
two lines to that hunk's context so the error check runs first. Kernels without
the check, and SUSFS patches that already carry it, are used unchanged. Any
other shape fails like a patch reject.
"""
import argparse
import pathlib
import re

GETATTR = b'\terror = vfs_getattr(&path, stat, request_mask, flags);\n'
CHECK = b'\tif (error)\n\t\tgoto out_path;\n'
SECTION = re.compile(rb'^diff --git a/fs/stat\.c b/fs/stat\.c\n.*?(?=^diff --git |\Z)', re.MULTILINE | re.DOTALL)
HEADER = re.compile(rb'^@@ -(\d+),(\d+) \+(\d+),(\d+) @@', re.MULTILINE)


def adapt(patch, base):
    if b'out_path' not in base:
        return patch
    if base.count(GETATTR) != 1 or base.count(GETATTR + CHECK) != 1:
        raise ValueError('fs/stat.c vfs_statx shape changed: out_path is present but not as one '
                         'error check right after vfs_getattr')
    sections = list(SECTION.finditer(patch))
    if len(sections) != 1:
        raise ValueError('SUSFS patch does not carry exactly one fs/stat.c section')
    section = sections[0]
    text = section.group(0)
    if b'goto out_path' in text:
        return patch
    context = b' ' + GETATTR
    if text.count(context) != 1:
        raise ValueError('SUSFS fs/stat.c hunk changed: the vfs_getattr context line is not unique')
    at = text.index(context) + len(context)
    headers = list(HEADER.finditer(text, 0, at))
    if not headers:
        raise ValueError('SUSFS fs/stat.c hunk changed: no hunk header before the vfs_getattr line')
    head = headers[-1]
    old_start, old_count, new_start, new_count = (int(x) for x in head.groups())
    new_head = b'@@ -%d,%d +%d,%d @@' % (old_start, old_count + 2, new_start, new_count + 2)
    check = b''.join(b' ' + line for line in CHECK.splitlines(keepends=True))
    text = text[:head.start()] + new_head + text[head.end():at] + check + text[at:]
    return patch[:section.start()] + text + patch[section.end():]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('patch', type=pathlib.Path)
    parser.add_argument('base', type=pathlib.Path)
    parser.add_argument('output', type=pathlib.Path)
    args = parser.parse_args()
    try:
        adapted = adapt(args.patch.read_bytes(), args.base.read_bytes())
    except ValueError as error:
        raise SystemExit(f'ERROR: {error}') from None
    args.output.write_bytes(adapted)
