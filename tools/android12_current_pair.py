"""Run834 Android12 native Baka/SUSFS ABI closure, separate from 6.6 selection."""
import hashlib
import os
import pathlib
import stat
import re
import subprocess
import tempfile

try:
    from . import selinux_hide_compat as hide, susfs_current_pair as priority
    from .susfs_patch_contract import isolated_apply, scratch_directory
    from .susfs_statfs_context import PATCH
except ImportError:
    import selinux_hide_compat as hide
    import susfs_current_pair as priority
    from susfs_patch_contract import isolated_apply, scratch_directory
    from susfs_statfs_context import PATCH

SUSFS = 'eb95da080c76724c4962d0c62e9af3be37d9d439'
COMMON = '8059ae219630120955ce6281668ffa709fd87521'
PATCH_SHA = '432d39e91e3a6dd8d8b140bb68b07fc10216370f5932ca74ea4275fc51f84c16'
CONSUMERS = {
    'security/selinux/selinuxfs.c': '812550ba963d9dcfa049d4f4553e699590793e4673709ed319b8bf646a1a1b92',
    'security/selinux/hooks.c': '91d953daff9a3df0cc44c538ead0327ce0d76838eb915211c474d89ce1ae5508',
    'fs/exec.c': hide.A12_EXEC_SHA,
}

# b0e47464 keeps native guards and permission checks; the UID resolver now reads
# packages.list with O_NOATIME, and SELinux consumers carry local helper bodies.
NEW_SUSFS = 'b0e474642cf77ee797004a454fa441362723d0ba'
NEW_PATCH_SHA = 'f17439344475ae8ae91b80c46a14e87c475db2a6a396cf6adfe142f1ee6a8b74'
NEW_CONSUMERS = {'security/selinux/selinuxfs.c': 'c1c8a402e08a1fd2bf543d472ea07c8bbe776f3e36dc5696ff2123c578c259f2', 'security/selinux/hooks.c': 'acecd589b30ef6c1a163e16d0dc9dd506245fd261d0b0ef5da0746c75bde039d', 'fs/exec.c': 'f70c585fb9d268003633f6423e204e6981530fb1ef2c654c7633e4df471f8ffd', 'block/ioprio.c': '502d4e7e47e945b1f499f7c103de1dc8ea4b741f65ad780ae1c8df7d7dbdd14a', 'kernel/sys.c': '48da969af210a2bbd6dea6bbf38c09d4dd29a5acb6b79ac7a68c50e971238279'}
NEW_SUSFS_HASHES = {'fs/susfs.c': '239ae171b7accad1116977ad7cb01b2391c5879118e1700cdd94997635eb76c7', 'include/linux/susfs.h': 'e0cf92e9974fe4d962829be3f40ae81639eae8ff000027cced4558ab438a10fc', 'include/linux/susfs_def.h': 'cb441cb566d009bce20c1f4ce43fa10ce3472daafd0f37e144cdf1be87b3f88e'}


def priority_config(raw):
    """Retain the formerly unconditional feature under the new upstream guard."""
    try:
        from .android12_bakasu_source import HASHES
    except ImportError:
        from android12_bakasu_source import HASHES
    if hashlib.sha256(raw).hexdigest() != HASHES['kernel/Kconfig']:
        raise hide.CompatibilityError('unsupported Android12 priority Kconfig')
    return raw + (b'\nconfig KSU_SUSFS_PRIORITY_UID_FILTER\n'
                  b'    bool "SUSFS priority UID filtering"\n'
                  b'    depends on KSU_SUSFS\n    default y\n')


def new_policy_consumers(before):
    """Keep native dispatch/permissions, use one locked backup-policy operation."""
    fs = before['security/selinux/selinuxfs.c']
    for kind in ('context', 'access'):
        marker = 'static ssize_t susfs_sel_write_' + kind + '(struct file *file, char *buf, size_t size)\n{'
        start = fs.index(marker); end = fs.index('\n}', start) + 2
        original = fs[start:end]
        body = original.replace('\tstruct selinux_fs_info *fsi = file_inode(file)->i_sb->s_fs_info;\n'
                                '\tstruct selinux_state *state = fsi->state;\n', '', 1)
        if kind == 'context':
            body = body.replace('\tu32 sid, len;', '\tu32 len;', 1)
            a = body.index('\tlength = susfs_security_context_to_sid(')
            z = body.index('\n\tlength = -ERANGE;', a)
            call = 'ksu_susfs_check_context(buf, size, &canon, &len)'
        else:
            body = body.replace('\tu32 ssid, tsid;\n', '', 1)
            a = body.index('\tlength = susfs_security_context_str_to_sid(')
            z = body.index('\n\tlength = scnprintf(', a)
            call = 'ksu_susfs_access(scon, tcon, tclass, &avd)'
        body = body[:a] + '\tlength = ' + call + ';\n\tif (length)\n\t\tgoto out;\n' + body[z:]
        fs = fs.replace(original, body, 1)
    fs = fs.replace('static ssize_t susfs_sel_write_context',
        'extern int ksu_susfs_check_context(const char *, u32, char **, u32 *);\n'
        'extern int ksu_susfs_access(const char *, const char *, u16, struct av_decision *);\n'
        'static ssize_t susfs_sel_write_context', 1)
    hooks = before['security/selinux/hooks.c']
    call = ('susfs_security_context_to_sid(&selinux_state, value, size,\n'
            '\t\t\t\t\t\t&sid, GFP_KERNEL)')
    if hooks.count(call) != 1:
        raise hide.CompatibilityError('unsupported Android12 setprocattr conversion')
    hooks = hooks.replace(call, 'ksu_susfs_current_sid(value, size, &sid)', 1)
    hooks = hooks.replace('static int susfs_selinux_setprocattr',
        'extern int ksu_susfs_current_sid(const char *, u32, u32 *);\nstatic int susfs_selinux_setprocattr', 1)
    return {'security/selinux/selinuxfs.c': fs, 'security/selinux/hooks.c': hooks}


def integrate(root, susfs, common, source, *, verify=False):
    """Validate the whole selected closure before installing any derived file."""
    from_source = hide.android12_extended(source)
    selected = source['identity']['commit']
    if (common != COMMON or re.fullmatch('[0-9a-f]{40}', susfs) is None
            or not (from_source or selected == hide.A15_CURRENT)):
        raise hide.CompatibilityError('unsupported current Android12 SUSFS/common/Baka identity')
    producer = hide.android12_producer(source)
    def blob(repo, commit, name):
        return subprocess.check_output(['git', '-C', str(root/repo), 'show', commit + ':' + name], timeout=30)
    def sha(raw): return hashlib.sha256(raw).hexdigest()
    if from_source:
        for name, mode in source['modes'].items():
            raw = source['files'][name].encode()
            oid = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
            tree = subprocess.check_output(['git', '-C', str(root/'kernel/BakaSU'), 'ls-tree',
                                           selected, '--', name], timeout=30).decode().strip()
            if tree != f'{mode} blob {oid}\t{name}':
                raise hide.CompatibilityError('immutable Android12 source mode/blob changed: ' + name)
    def unchanged(path, raw):
        if path.is_symlink() or path.read_bytes() != raw:
            raise hide.CompatibilityError('immutable Android12 dependency changed: ' + str(path))
    patch = blob('susfs4ksu', susfs, PATCH)
    current_pair = sha(patch) == NEW_PATCH_SHA
    if sha(patch) not in (PATCH_SHA, NEW_PATCH_SHA) or current_pair and not from_source:
        raise hide.CompatibilityError('immutable Android12 patch identity changed')
    unchanged(root/'susfs4ksu'/PATCH, patch)
    before = {}
    with tempfile.TemporaryDirectory(dir=scratch_directory(), prefix='a12-native-') as directory:
        for name in (*CONSUMERS, *priority.PRIORITY_CONSUMERS):
            path = pathlib.Path(directory)/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob('kernel/common', common, name))
        isolated_apply(directory, patch, *('--include=' + n for n in (*CONSUMERS, *priority.PRIORITY_CONSUMERS))).check_returncode()
        for name in (*CONSUMERS, *priority.PRIORITY_CONSUMERS):
            before[name] = (pathlib.Path(directory)/name).read_text()
    if any(sha(before[n].encode()) != digest for n, digest in (NEW_CONSUMERS if current_pair else CONSUMERS).items()):
        raise hide.CompatibilityError('unsupported current Android12 consumer guard/signature')
    consumers = new_policy_consumers(before) if current_pair else hide._adapt_policy_consumers(
        {n: before[n] for n in hide.A12_CONSUMERS}, android12=True)
    consumers['fs/exec.c'] = hide.android15_exec_consumer(before['fs/exec.c'], source=source, android12=True)
    pairs = [(root/'kernel/common'/n, before[n], text) for n, text in consumers.items()]
    for name in priority.PRIORITY_CONSUMERS:
        if 'susfs_is_priority_uid_filtered(uid.val)' not in before[name]:
            raise hide.CompatibilityError('Android12 priority consumer absent: ' + name)
        pairs.append((root/'kernel/common'/name, before[name], before[name]))
    # Bind all proof bytes to immutable Git objects and unchanged local lifetime,
    # feature and build dependencies. Kbuild/compat.mk are owned by source.apply.
    for name in hide.A15_CURRENT_HASHES:
        text = source['files'][name]
        if blob('kernel/BakaSU', selected, name).decode() != text:
            raise hide.CompatibilityError('immutable Android12 producer changed: ' + name)
        if name == 'kernel/feature/selinux_hide.c':
            pairs.append((root/'kernel/BakaSU'/name, text, producer))
        elif name not in ('kernel/Kbuild', 'kernel/tools/susfs_compat.mk'):
            unchanged(root/'kernel/BakaSU'/name, text.encode())
    try:
        from . import bakasu_source
    except ImportError:
        import bakasu_source
    bakasu_source.verify(root/'kernel/BakaSU', source=source, family='android12' if verify else None)
    dependencies = hide.A15_CURRENT_DEPENDENCIES
    if from_source:
        dependencies = {name: digest for name, digest in source['hashes'].items()
                        if name not in hide.A15_CURRENT_HASHES and name not in priority.BAKA_HASHES}
    for name, digest in dependencies.items():
        raw = blob('kernel/BakaSU', selected, name)
        path = root/'kernel/BakaSU'/name
        mode = hide.A15_CURRENT_DEPENDENCY_MODES.get(name, '100644')
        tree = subprocess.check_output(['git', '-C', str(root/'kernel/BakaSU'), 'ls-tree',
                                       selected, '--', name], timeout=30).decode().strip()
        oid = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
        derived = hide.android15_native_dependency(name, raw)
        if current_pair and name == 'kernel/Kconfig':
            derived = priority_config(raw)
        parents_ok = all(not p.is_symlink() for p in path.parents if root/'kernel/BakaSU' in p.parents)
        try:
            info = path.lstat()
            local_ok = (stat.S_ISLNK(info.st_mode) and os.fsencode(os.readlink(path)) == raw) if mode == '120000' else (
                stat.S_ISREG(info.st_mode) and not info.st_mode & 0o111
                and path.read_bytes() in ((derived,) if verify else (raw, derived)))
        except OSError:
            local_ok = False
        if sha(raw) != digest or tree != f'{mode} blob {oid}\t{name}' or not parents_ok or not local_ok:
            raise hide.CompatibilityError('immutable Android12 native dependency changed: ' + name)
        if derived != raw:
            pairs.append((path, raw.decode(), derived.decode()))
    for name in priority.BAKA_HASHES:
        raw = blob('kernel/BakaSU', selected, name).decode()
        if from_source and hashlib.sha256(raw.encode()).hexdigest() != source['hashes'][name]:
            raise hide.CompatibilityError('immutable Android12 priority source changed: ' + name)
        derived = raw if from_source and name == 'kernel/selinux/selinux.h' else priority.adapt_baka(
            name, raw, android12_priority=current_pair)
        pairs.append((root/'kernel/BakaSU'/name, raw, derived))
    # All three SUSFS blobs are byte-identical to the reviewed RCU-fixed worker
    # layout. Reuse its transformation, never its Android15 pair authorization.
    for name, digest in (NEW_SUSFS_HASHES if current_pair else priority.REFRESH_SUSFS_HASHES).items():
        raw = blob('susfs4ksu', susfs, 'kernel_patches/' + name)
        if sha(raw) != digest:
            raise hide.CompatibilityError('unsupported Android12 priority dependency: ' + name)
        unchanged(root/'susfs4ksu/kernel_patches'/name, raw)
        text = raw.decode()
        derived = priority.adapt_priority(text, susfs_commit=priority.REFRESH_SUSFS,
                                          android12=current_pair) if name == 'fs/susfs.c' else text
        path = root/'kernel/common'/name
        marker = priority.IDENTITY_MARKER if path.read_text().endswith(priority.IDENTITY_MARKER) and name == 'fs/susfs.c' else ''
        pairs.append((path, text + marker, derived + marker))
    for path, old, new in pairs:
        if path.is_symlink() or path.read_text() not in ((new,) if verify else (old, new)):
            raise hide.CompatibilityError('selected Android12 producer/consumer changed: ' + str(path))
    if not verify:
        for path, old, new in pairs:
            path.write_text(new)
