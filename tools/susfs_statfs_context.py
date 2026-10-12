#!/usr/bin/env python3
"""A12 statfs declaration ordering, bound to unchanged upstream patch bytes."""
import argparse
import hashlib
import json
import pathlib
import re
import subprocess
import tempfile
try:
    from .susfs_patch_contract import isolated_apply, scratch_directory
except ImportError:
    from susfs_patch_contract import isolated_apply, scratch_directory

NAME = b'susfs_sus_kstat_spoof_vfs_statfs'
DECL = b'extern int ' + NAME + b'(struct inode *inode, struct kstatfs *buf, bool *is_fuse);\n'
GUARD = b'#ifdef CONFIG_KSU_SUSFS_SUS_KSTAT\n'
ANCHOR = GUARD + b'static int susfs_statfs_by_dentry('
CALL = b'\tif (!' + NAME + b'(d_backing_inode(dentry), buf, is_fuse))\n'
# Exact 9892175b upstream context: wrappers, mnt argument and braced call.
UPSTREAM_CONTEXT = b'''#ifdef CONFIG_KSU_SUSFS_SUS_KSTAT
int statfs_by_dentry_wrapper(struct dentry *dentry, struct kstatfs *buf){
	return statfs_by_dentry(dentry, buf);
}

int calculate_f_flags_wrapper(struct vfsmount *mnt)
{
	return calculate_f_flags(mnt);
}

static int susfs_statfs_by_dentry(struct dentry *dentry, struct vfsmount *mnt, struct kstatfs *buf, bool *is_fuse)
{
	int retval;

	if (!dentry->d_sb->s_op->statfs)
		return -ENOSYS;

	memset(buf, 0, sizeof(*buf));
	retval = security_sb_statfs(dentry);
	if (retval)
		return retval;
	if (!susfs_sus_kstat_spoof_vfs_statfs(d_backing_inode(dentry), buf, is_fuse)) {
		if (buf->f_frsize == 0)
			buf->f_frsize = buf->f_bsize;
		return retval;
	}
	retval = dentry->d_sb->s_op->statfs(dentry, buf);
	if (retval == 0) {
		buf->f_flags = calculate_f_flags(mnt);
		if (buf->f_frsize == 0)
			buf->f_frsize = buf->f_bsize;
	}
	return retval;
}
#endif // #ifdef CONFIG_KSU_SUSFS_SUS_KSTAT
'''
PATCH = 'kernel_patches/50_add_susfs_in_gki-android12-5.10.patch'
EVIDENCE = 'susfs-statfs-context.json'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def adapt(raw):
    upstream = raw.count(UPSTREAM_CONTEXT) == 1
    legacy = raw.count(CALL) == 1 and raw.replace(DECL, b'').count(ANCHOR) == 1
    if raw.count(NAME) != 2 or raw.count(DECL) != 1 or not (legacy or upstream):
        raise ValueError('unknown or duplicate SUSFS statfs declaration/call shape')
    # Both declaration and first use must have exactly the same feature guard.
    # Reject enclosing/alternative conditions rather than guessing visibility.
    stack = []
    for line in raw.splitlines(keepends=True):
        if re.match(rb'^\s*#\s*(if|ifdef|ifndef)\b', line):
            stack.append(line)
        elif re.match(rb'^\s*#\s*(else|elif)\b', line):
            if not stack:
                raise ValueError('unknown SUSFS statfs guard shape')
            stack[-1] = line
        elif re.match(rb'^\s*#\s*endif\b', line):
            if not stack:
                raise ValueError('unknown SUSFS statfs guard shape')
            stack.pop()
        elif NAME in line and stack != [GUARD]:
            raise ValueError('unknown SUSFS statfs declaration/call guard')
    if stack:
        raise ValueError('unbalanced SUSFS statfs guard shape')
    # A block-local extern in another function cannot declare this call.
    prefix = raw[:raw.index(DECL)]
    prefix = re.sub(rb'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"', b'', prefix, flags=re.S)
    if prefix.count(b'{') != prefix.count(b'}'):
        raise ValueError('SUSFS statfs declaration is not a file-scope shape')
    call = CALL.rstrip(b'\n') + b' {\n' if upstream else CALL
    if upstream and raw.index(DECL) > raw.index(call):
        raise ValueError('unknown late upstream SUSFS statfs declaration shape')
    if raw.index(DECL) < raw.index(call):
        return raw
    old = (GUARD + b'extern bool susfs_is_inode_sus_kstat(struct inode *inode, bool *out_is_fuse);\n'
           + DECL + b'#endif // #ifdef CONFIG_KSU_SUSFS_SUS_KSTAT\n')
    if raw.count(old) != 1:
        raise ValueError('unknown late SUSFS statfs declaration shape')
    return raw.replace(DECL, b'').replace(ANCHOR, GUARD + DECL + ANCHOR[len(GUARD):])


def expected(root, susfs_commit, common_commit):
    def source(repo, commit, path):
        if not re.fullmatch('[0-9a-f]{40}', commit):
            raise ValueError('invalid statfs source commit')
        def git(*args):
            return subprocess.check_output(['git', '-C', str(root / repo), *args], timeout=30)
        head = git('rev-parse', 'HEAD').decode().strip()
        if head != commit:
            # Normal A12 builds commit integrated sources in clean_kernel_flags.
            # The existing assert_common_derived_lineage owns the exact derived
            # identity/subject; accept only its single-parent source relationship.
            if (repo != 'kernel/common' or not re.fullmatch('[0-9a-f]{40}', head)
                    or git('rev-list', '--parents', '-n', '1', 'HEAD').decode().split() != [head, commit]):
                raise ValueError('statfs source commit/derived lineage changed')
        return git('show', commit + ':' + path)
    patch = source('susfs4ksu', susfs_commit, PATCH)
    dependency = root / 'susfs4ksu' / PATCH
    if dependency.is_symlink() or dependency.read_bytes() != patch:
        raise ValueError('immutable SUSFS integration patch changed')
    base = source('kernel/common', common_commit, 'fs/statfs.c')
    with tempfile.TemporaryDirectory(prefix='a12-statfs-', dir=scratch_directory()) as directory:
        path = pathlib.Path(directory) / 'fs/statfs.c'
        path.parent.mkdir()
        path.write_bytes(base)
        isolated_apply(directory, patch, '--include=fs/statfs.c', '--check').check_returncode()
        isolated_apply(directory, patch, '--include=fs/statfs.c').check_returncode()
        before = path.read_bytes()
    after = adapt(before)
    record = dict(schema_version=1, kind='android12-susfs-statfs-declaration-order',
                  susfs_commit=susfs_commit, common_commit=common_commit, patch_path=PATCH,
                  patch_sha256=sha(patch), path='fs/statfs.c', base_sha256=sha(base),
                  applied_sha256=sha(before), integrated_sha256=sha(after),
                  mode='upstream-fixed' if before == after else 'adapted',
                  declaration=DECL.decode().rstrip(), guard=GUARD.decode().rstrip())
    return before, after, record


def integrate(root, susfs_commit, common_commit):
    before, after, record = expected(root, susfs_commit, common_commit)
    path = root / 'kernel/common/fs/statfs.c'
    evidence = root / EVIDENCE
    if evidence.exists():
        return verify(root, susfs_commit, common_commit)
    if path.is_symlink() or path.read_bytes() not in (before, after):
        raise ValueError('integrated statfs differs from exact source and declaration relocation')
    if path.read_bytes() != after:
        path.write_bytes(after)
    evidence.write_text(json.dumps(record, indent=2, sort_keys=True) + '\n')
    return record


def verify(root, susfs_commit, common_commit):
    _, after, record = expected(root, susfs_commit, common_commit)
    path = root / 'kernel/common/fs/statfs.c'
    evidence = root / EVIDENCE
    if path.is_symlink() or path.read_bytes() != after:
        raise ValueError('integrated SUSFS statfs changed')
    if evidence.is_symlink() or json.loads(evidence.read_text()) != record:
        raise ValueError('SUSFS statfs adaptation evidence changed')
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('adapt', 'verify'))
    parser.add_argument('root', type=pathlib.Path)
    parser.add_argument('susfs_commit')
    parser.add_argument('common_commit')
    args = parser.parse_args()
    print(json.dumps((integrate if args.command == 'adapt' else verify)(
        args.root, args.susfs_commit, args.common_commit), sort_keys=True))
