#!/usr/bin/env python3
"""A12/A15 read-hook signature agreement across exact SUSFS and KernelSU sources."""
import argparse
import json
import pathlib
import re
import subprocess
import tempfile
try:
    from .susfs_statfs_context import PATCH, sha
    from .susfs_patch_contract import isolated_apply, scratch_directory
except ImportError:
    from susfs_statfs_context import PATCH, sha
    from susfs_patch_contract import isolated_apply, scratch_directory

NAME = b'ksu_handle_sys_read'
SIGNATURE = b'int ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr, size_t *count_ptr)'
OLD_DECL = b'extern __attribute__((cold)) void ksu_handle_sys_read(unsigned int fd);'
DECL = b'extern __attribute__((cold)) ' + SIGNATURE + b';'
OLD_CALL = b'ksu_handle_sys_read(fd);'
CALL = b'ksu_handle_sys_read(fd, &buf, &count);'
OLD = b'''#ifdef CONFIG_KSU_SUSFS
extern struct static_key_true ksu_is_init_rc_hook_enabled;
extern __attribute__((cold)) void ksu_handle_sys_read(unsigned int fd);
#endif

SYSCALL_DEFINE3(read, unsigned int, fd, char __user *, buf, size_t, count)
{
#ifdef CONFIG_KSU_SUSFS
	if (static_branch_unlikely(&ksu_is_init_rc_hook_enabled))
		ksu_handle_sys_read(fd);
#endif

	return ksys_read(fd, buf, count);
}
'''
FIXED = OLD.replace(OLD_DECL, DECL).replace(OLD_CALL, CALL)
EVIDENCE = 'susfs-read-context.json'


def validate_signature(definition, header):
    if (definition.count(SIGNATURE + b'\n{') != 1 or NAME in header
            or definition.count(b'DEFINE_STATIC_KEY_TRUE(ksu_is_init_rc_hook_enabled)') != 1):
        raise ValueError('unsupported BakaSU read signature/header')


def adapt(raw, definition, header, *, source=None):
    if source is not None:
        try:
            from .bakasu_source import source_file
        except ImportError:
            from bakasu_source import source_file
        if (definition != source_file(source, 'kernel/runtime/ksud_integration.c').encode()
                or header != source_file(source, 'kernel/runtime/ksud.h').encode()):
            raise ValueError('candidate read source changed')
        validate_signature(definition, header)
    elif (sha(definition) != '15213ebd26c0086ee9f475fcd3908bfbc99b1817cc1f2711e292f895ab416893'
            or sha(header) != '5707e75ec2c61c4b156d9c83c57fe2c7a4bf5ed890fe94a476cad21570469942'
            or definition.count(SIGNATURE + b'\n{') != 1 or NAME in header):
        raise ValueError('unknown BakaSU read definition/header bytes or signature')
    if raw.count(NAME) != 2:
        raise ValueError('unknown or duplicate SUSFS read declaration/call')
    block = FIXED if FIXED in raw else OLD
    if raw.count(block) != 1:
        raise ValueError('unknown SUSFS read syscall/guard/argument shape')
    # The exact block must be at file scope, outside enclosing conditions.
    prefix = raw[:raw.index(block)]
    depth = 0
    for line in prefix.splitlines():
        if re.match(rb'^\s*#\s*(if|ifdef|ifndef)\b', line): depth += 1
        elif re.match(rb'^\s*#\s*endif\b', line): depth -= 1
        if depth < 0: raise ValueError('unknown SUSFS read guard shape')
    prefix = re.sub(rb'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"', b'', prefix, flags=re.S)
    if depth or prefix.count(b'{') != prefix.count(b'}'):
        raise ValueError('SUSFS read block is not unconditional file scope')
    return raw.replace(block, FIXED, 1)


def expected(root, susfs_commit, common_commit, kernelsu_commit, *, source=None, family="android12"):
    def read_source(repo, commit, path, immutable=False):
        if not re.fullmatch('[0-9a-f]{40}', commit):
            raise ValueError('invalid read source commit')
        def git(*args):
            return subprocess.check_output(['git', '-C', str(root / repo), *args], timeout=30)
        head = git('rev-parse', 'HEAD').decode().strip()
        if head != commit:
            # Exact normal clean-flags identity remains owned by the existing
            # assert_common_derived_lineage; allow only its single source parent.
            if (repo != 'kernel/common' or not re.fullmatch('[0-9a-f]{40}', head)
                    or git('rev-list', '--parents', '-n', '1', 'HEAD').decode().split() != [head, commit]):
                raise ValueError('read source commit/derived lineage changed')
        raw = git('show', commit + ':' + path)
        local = root / repo / path
        if immutable and (local.is_symlink() or local.read_bytes() != raw):
            raise ValueError('immutable read signature dependency changed')
        return raw
    selected_commit = ('9097b1a1c6c889756201bbc5713a84a9b23f7908' if source is None
                       else source['identity']['commit'])
    if kernelsu_commit != selected_commit:
        raise ValueError('BakaSU read source pin changed')
    if family not in ('android12', 'android15'):
        raise ValueError('unsupported read family')
    patch_path = PATCH if family == 'android12' else 'kernel_patches/50_add_susfs_in_gki-android15-6.6.patch'
    patch = read_source('susfs4ksu', susfs_commit, patch_path, True)
    base = read_source('kernel/common', common_commit, 'fs/read_write.c')
    definition = read_source('kernel/BakaSU', kernelsu_commit, 'kernel/runtime/ksud_integration.c', True)
    header = read_source('kernel/BakaSU', kernelsu_commit, 'kernel/runtime/ksud.h', True)
    with tempfile.TemporaryDirectory(prefix='a12-read-', dir=scratch_directory()) as directory:
        path = pathlib.Path(directory) / 'fs/read_write.c'
        path.parent.mkdir(); path.write_bytes(base)
        isolated_apply(directory, patch, '--include=fs/read_write.c', '--check').check_returncode()
        isolated_apply(directory, patch, '--include=fs/read_write.c').check_returncode()
        before = path.read_bytes()
    after = adapt(before, definition, header, source=source)
    record = dict(schema_version=1, kind=family + '-susfs-read-signature',
                  susfs_commit=susfs_commit, common_commit=common_commit, kernelsu_commit=kernelsu_commit,
                  patch_path=patch_path, patch_sha256=sha(patch), path='fs/read_write.c',
                  base_sha256=sha(base), applied_sha256=sha(before), integrated_sha256=sha(after),
                  definition_sha256=sha(definition), header_sha256=sha(header),
                  signature=SIGNATURE.decode(), call=CALL.decode(),
                  mode='upstream-fixed' if before == after else 'adapted')
    return before, after, record


def integrate(root, susfs_commit, common_commit, kernelsu_commit, *, source=None, family="android12"):
    try:
        from .selinux_hide_compat import integrate_android12, integrate_android15
    except ImportError:
        from selinux_hide_compat import integrate_android12, integrate_android15
    before, after, record = expected(root, susfs_commit, common_commit, kernelsu_commit, source=source, family=family)
    path = root / 'kernel/common/fs/read_write.c'; evidence = root / EVIDENCE
    if evidence.exists() or evidence.is_symlink():
        return verify(root, susfs_commit, common_commit, kernelsu_commit, source=source, family=family)
    if path.is_symlink() or path.read_bytes() not in (before, after):
        raise ValueError('integrated read source differs from exact signature correction')
    selinux = (integrate_android15 if family == 'android15' else integrate_android12)(
        root, susfs_commit, common_commit, source, verify=False)
    if family == 'android15': record['selinux'] = selinux
    if path.read_bytes() != after: path.write_bytes(after)
    evidence.write_text(json.dumps(record, indent=2, sort_keys=True) + '\n')
    return record


def verify(root, susfs_commit, common_commit, kernelsu_commit, *, source=None, family="android12"):
    try:
        from .selinux_hide_compat import integrate_android12, integrate_android15
    except ImportError:
        from selinux_hide_compat import integrate_android12, integrate_android15
    _, after, record = expected(root, susfs_commit, common_commit, kernelsu_commit, source=source, family=family)
    path = root / 'kernel/common/fs/read_write.c'; evidence = root / EVIDENCE
    if path.is_symlink() or path.read_bytes() != after:
        raise ValueError('integrated SUSFS read source changed')
    selinux = (integrate_android15 if family == 'android15' else integrate_android12)(
        root, susfs_commit, common_commit, source, verify=True)
    if family == 'android15': record['selinux'] = selinux
    if evidence.is_symlink() or json.loads(evidence.read_text()) != record:
        raise ValueError('SUSFS read signature evidence changed')
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('adapt', 'verify'))
    parser.add_argument('root', type=pathlib.Path)
    parser.add_argument('susfs_commit'); parser.add_argument('common_commit'); parser.add_argument('kernelsu_commit')
    parser.add_argument("--workspace", type=pathlib.Path, required=True)
    parser.add_argument('--family', choices=('android12', 'android15'), default='android12')
    args = parser.parse_args()
    import bakasu_contract
    source = bakasu_contract.selected_source(args.workspace, args.family)
    print(json.dumps((integrate if args.command == 'adapt' else verify)(
        args.root, args.susfs_commit, args.common_commit, args.kernelsu_commit, source=source, family=args.family), sort_keys=True))
