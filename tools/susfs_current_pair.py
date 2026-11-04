"""Reviewed SUSFS / d5e9e025 Baka Android15 priority-filter bridges."""
import hashlib

SUSFS = 'c51cd8aad3f7e2f8c48bc3bda88cc68cf7d82895'
COMMON = '712c2cd5cdc1c35470b3142e46622c0a8decc7c4'
REFRESH_SUSFS = '0606e19afae93ffc88e53883dbf3cfced62a7b59'
REFRESH_COMMON = '84fbf591d78856ff8af1453729f3ccc26b2b3ed9'
BAKA = 'd5e9e025b8b49155f8014684d64c91742b465f65'
PATCH_SHA = '3ee6883c075cc45949b3088cf4241291b7790ed44e68d3e74d59841857222219'
CONSUMERS = {
    'security/selinux/selinuxfs.c': 'b9ea1c3a4b23c0b956eb0d4d8cdf9d9c5a05fc763df5fdb670ad9c3d1220cf35',
    'security/selinux/hooks.c': '6ce64111171a59bbb0ad4abecbbe6ffd96ce65634824db9a601e0d3ab1ff87aa',
}
BAKA_HASHES = {
    'kernel/manager/throne_tracker.c': 'ccb8e63b10e145d894d83bfcae937bde5b605717991d58c61ac59329776a0dbb',
    'kernel/supercall/dispatch.c': '184d407c951fe8465816343a943f0990d15217fd54eac1c92f0306df80e2ac82',
    'kernel/selinux/selinux.c': '7bc8b69fa235f1a199c0940bbf18761c30b7ff388d23ae6a1c4db0ed32957678',
    'kernel/selinux/selinux.h': '79c60ffb62641ca80df71f45c90410e834e043f1a7cd7c6884c8e701bb5f76e9',
}
SUSFS_HASHES = {
    'fs/susfs.c': '5d1b17dd7d20e4893b82b82a9f36e791558e3ddd735666b2b71f7839001dcb24',
    'include/linux/susfs.h': 'e06f190fe480ab6725851780b022b472b9b28c56132a54656495388ff8437c50',
    'include/linux/susfs_def.h': 'c515e11107088161b70e3bb7d4c49cdd3b882808c2e374a9a5237e5b8f19844b',
}
# Run830: all consumed common files, the patch and headers are unchanged.
# The worker adds two RCU grace periods; preserve them while retaining the
# generation check and non-reentrant work item required by the native bridge.
REFRESH_SUSFS_HASHES = dict(SUSFS_HASHES, **{
    'fs/susfs.c': 'b8080d0fe99b1c3f76d091c7537fbf0e1a32400f8d4193b362d59c694923a185',
})
# c7f670f5: native SELinux consumers and a separately guarded packages.list
# resolver. The worker still needs the generation/non-reentrant correction.
CURRENT_SUSFS = 'c7f670f57b7d43d75066b6657f8aee9cdf580d96'
CURRENT_COMMON = '8454d10d24f3d282d8d07ae89ae6efb5a7d67f87'
CURRENT_PATCH_SHA = '579821db4cd644faa26aa2d4f1819a50e3a19150a00b32f58808f8aa5c5631ac'
CURRENT_CONSUMERS = {'security/selinux/selinuxfs.c': '404f3509ca3a3cceaf6a3cb1cba808fa10b53adab1677771ed507736ce775f40', 'security/selinux/hooks.c': '82842e7593b01b50df00f34b09257b635e6f0ae94090c1e6767392bffd538a4a'}
CURRENT_AUXILIARY = {'security/selinux/ss/services.c': '8fa3f98f4b6d80e39df7128773510d2034c82730fb7d2ddb359842ae0c9dda31', 'security/selinux/status.c': '1f6ec612a24eb1babe2c7dfb64287698854a62a05fc0978d538852914ecf4584'}
CURRENT_SUSFS_HASHES = {'fs/susfs.c': '239ae171b7accad1116977ad7cb01b2391c5879118e1700cdd94997635eb76c7', 'include/linux/susfs.h': 'e0cf92e9974fe4d962829be3f40ae81639eae8ff000027cced4558ab438a10fc', 'include/linux/susfs_def.h': 'cb441cb566d009bce20c1f4ce43fa10ce3472daafd0f37e144cdf1be87b3f88e'}
SUSFS_IDENTITIES = (SUSFS, REFRESH_SUSFS, CURRENT_SUSFS)


def patch_sha(susfs):
    if susfs not in SUSFS_IDENTITIES:
        raise ValueError('unsupported current-pair patch identity')
    return CURRENT_PATCH_SHA if susfs == CURRENT_SUSFS else PATCH_SHA


def priority_config(raw):
    """Keep the formerly unconditional feature enabled under its upstream guard."""
    try:
        from .android12_bakasu_source import HASHES
    except ImportError:
        from android12_bakasu_source import HASHES
    if hashlib.sha256(raw).hexdigest() != HASHES['kernel/Kconfig']:
        raise ValueError('unsupported Android15 priority Kconfig')
    return raw + (b'\nconfig KSU_SUSFS_PRIORITY_UID_FILTER\n'
                  b'    bool "SUSFS priority UID filtering"\n'
                  b'    depends on KSU_SUSFS\n    default y\n')



def supported(susfs, common, baka, *, source=None):
    extended = False
    if source is not None:
        try:
            from .selinux_hide_compat import android12_extended
        except ImportError:
            from selinux_hide_compat import android12_extended
        extended = android12_extended(source) and source['identity']['commit'] == baka
    if (susfs, common) == (CURRENT_SUSFS, CURRENT_COMMON):
        return extended
    return (baka == BAKA or extended) and (susfs, common) in (
        (SUSFS, COMMON), (REFRESH_SUSFS, REFRESH_COMMON))


def susfs_hashes(susfs):
    if susfs == SUSFS:
        return SUSFS_HASHES
    if susfs == REFRESH_SUSFS:
        return REFRESH_SUSFS_HASHES
    if susfs == CURRENT_SUSFS:
        return CURRENT_SUSFS_HASHES
    raise ValueError('unsupported current-pair SUSFS identity')


IDENTITY_MARKER = ('\n/* Local read-only build identity; no exported symbol or KMI surface. */\n'
                   'static const char susfs_build_identity[] __attribute__((used)) =\n'
                   '    "SUSFS_BUILD_IDENTITY=" SUSFS_VERSION;\n')


def adapt_baka(name, text, *, android12_priority=False, source=None, susfs_commit=None):
    """Port the new command and package refresh to the selected native Baka paths."""
    hashes = BAKA_HASHES
    if source is not None:
        try:
            from . import android12_bakasu_source as closure
        except ImportError:
            import android12_bakasu_source as closure
        if closure.selected(source):
            closure.validate(source)
            hashes = closure.HASHES
    if hashlib.sha256(text.encode()).hexdigest() != hashes[name]:
        raise ValueError('unsupported current-pair Baka source: ' + name)
    guarded = android12_priority or susfs_commit == CURRENT_SUSFS
    guard = 'CONFIG_KSU_SUSFS_PRIORITY_UID_FILTER' if guarded else 'CONFIG_KSU_SUSFS'
    if name == 'kernel/manager/throne_tracker.c':
        # Exact 6.6 non-tracepoint selection uses the LSM rename path, not
        # pkg_observer (Kbuild and manager_observer.h select it only at 6.8+).
        text = text.replace('#include <linux/version.h>\n',
                            '#include <linux/version.h>\n#ifdef ' + guard + '\n#include <linux/susfs.h>\n#endif\n', 1)
        anchor = '    track_throne(TRACK_THRONE_FROM_RENAMEAT | TRACK_THRONE_FORCE_SYNCHRONOUS);'
        return text.replace(anchor, '#ifdef ' + guard + '\n    susfs_parse_priority_app_strings();\n#endif\n' + anchor, 1)
    if name == 'kernel/supercall/dispatch.c':
        text = text.replace('#include <linux/susfs_def.h>\n',
                            '#include <linux/susfs_def.h>\n#include <linux/susfs.h>\n', 1)
        anchor = '    case CMD_SUSFS_ENABLE_AVC_LOG_SPOOFING: {'
        return text.replace(anchor, ('#ifdef ' + guard + '\n' if guarded else '') +
                            '    case CMD_SUSFS_SET_PRIORITY_UID_FILTER: {\n'
                            '        susfs_set_priority_uid_filter(arg);\n        return 0;\n    }\n' +
                            ('#endif\n' if guarded else '') + anchor, 1)
    return text


PRIORITY_CONSUMERS = ('block/ioprio.c', 'kernel/sys.c')


def adapt_priority(text, *, susfs_commit=SUSFS, android12=False):
    """Correct only the exact current producer; historical sources stay untouched."""
    if android12:
        try:
            from .android12_current_pair import NEW_SUSFS_HASHES
        except ImportError:
            from android12_current_pair import NEW_SUSFS_HASHES
        expected = NEW_SUSFS_HASHES['fs/susfs.c']
    else:
        expected = susfs_hashes(susfs_commit)['fs/susfs.c']
    if hashlib.sha256(text.encode()).hexdigest() != expected:
        raise ValueError('unsupported priority worker source')
    text = text.replace(
        '/* Ensures that there is only one resolving thread running at the same time */\n'
        'static atomic_t susfs_priority_app_strings_running = ATOMIC_INIT(0);',
        '/* Protected by susfs_mutex_lock_priority_uid_filter. */\n'
        'static u64 susfs_priority_app_strings_generation;')
    text = text.replace('susfs_priority_app_strings = new_app_strings;\n',
                        'susfs_priority_app_strings = new_app_strings;\n'
                        '\tsusfs_priority_app_strings_generation++;\n', 1)
    start = text.index('static int susfs_priority_app_strings_worker(void *data)')
    end = text.index('/*\n * Lockless lookup', start)
    worker = text[start:end]
    worker = worker.replace('static int susfs_priority_app_strings_worker(void *data)',
                            'static void susfs_priority_app_strings_worker(struct work_struct *work)')
    worker = worker.replace('size_t app_str_len = 0;', 'u64 generation;\n\tsize_t app_str_len = 0;', 1)
    worker = worker.replace('if (susfs_priority_app_strings) {',
                            'generation = susfs_priority_app_strings_generation;\n\tif (susfs_priority_app_strings) {', 1)
    anchor = '\told_bitmap = rcu_dereference_protected('
    worker = worker.replace(anchor,
        '\t/* A successful setter owns the newer list and bitmap. */\n'
        '\tif (generation != susfs_priority_app_strings_generation) {\n'
        '\t\tmutex_unlock(&susfs_mutex_lock_priority_uid_filter);\n'
        '\t\tgoto out_restore_creds;\n\t}\n' + anchor, 1)
    worker = worker.replace('\tatomic_set(&susfs_priority_app_strings_running, 0);\n\n\treturn ret;', '')
    request = worker.index('/*\n * Resolves the uids')
    worker = worker[:request] + '''/*
 * One non-reentrant work item coalesces requests while pending and can be
 * queued again while running. Each invocation makes one resolution attempt;
 * no filesystem lookup or credential change runs in the caller's context.
 */
static DECLARE_WORK(susfs_priority_app_strings_work, susfs_priority_app_strings_worker);

void susfs_parse_priority_app_strings(void) {
	schedule_work(&susfs_priority_app_strings_work);
}

'''
    return text[:start] + worker + text[end:]


def priority_consumers(root, blob, *, susfs_commit=SUSFS, common_commit=COMMON):
    """Reconstruct exact consumed outputs from common + the immutable patch."""
    import pathlib
    import tempfile
    try:
        from .susfs_source_context import PATCH_PATH
        from .susfs_patch_contract import isolated_apply, scratch_directory
    except ImportError:
        from susfs_source_context import PATCH_PATH
        from susfs_patch_contract import isolated_apply, scratch_directory
    if (susfs_commit, common_commit) not in ((SUSFS, COMMON),
            (REFRESH_SUSFS, REFRESH_COMMON), (CURRENT_SUSFS, CURRENT_COMMON)):
        raise ValueError('unsupported priority consumer source pair')
    patch = blob('susfs4ksu', susfs_commit, PATCH_PATH)
    if hashlib.sha256(patch).hexdigest() != patch_sha(susfs_commit):
        raise ValueError('priority consumer patch changed')
    with tempfile.TemporaryDirectory(dir=scratch_directory(), prefix='priority-consumers-') as directory:
        for name in PRIORITY_CONSUMERS:
            path = pathlib.Path(directory) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob('kernel/common', common_commit, name))
        isolated_apply(directory, patch, *('--include=' + n for n in PRIORITY_CONSUMERS)).check_returncode()
        result = []
        for name in PRIORITY_CONSUMERS:
            expected = (pathlib.Path(directory) / name).read_text()
            if 'susfs_is_priority_uid_filtered(uid.val)' not in expected:
                raise ValueError('priority consumer hook absent: ' + name)
            local = root / 'kernel/common' / name
            if local.is_symlink() or not local.is_file() or local.read_text() != expected:
                raise ValueError('priority consumer changed: ' + name)
            result.append((local, expected, expected))
        return result


def pairs(root, blob, *, verify, susfs_commit=SUSFS, common_commit=COMMON, source=None):
    """Validate all new producer dependencies before the caller writes anything."""
    result = priority_consumers(root, blob, susfs_commit=susfs_commit, common_commit=common_commit)
    if susfs_commit == CURRENT_SUSFS:
        import pathlib
        import tempfile
        try:
            from .susfs_source_context import PATCH_PATH
            from .susfs_patch_contract import isolated_apply, scratch_directory
        except ImportError:
            from susfs_source_context import PATCH_PATH
            from susfs_patch_contract import isolated_apply, scratch_directory
        with tempfile.TemporaryDirectory(dir=scratch_directory(), prefix='susfs-policy-') as directory:
            for name in CURRENT_AUXILIARY:
                path = pathlib.Path(directory) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(blob('kernel/common', common_commit, name))
            patch = blob('susfs4ksu', susfs_commit, PATCH_PATH)
            isolated_apply(directory, patch, *('--include=' + n for n in CURRENT_AUXILIARY)).check_returncode()
            for name, digest in CURRENT_AUXILIARY.items():
                raw = (pathlib.Path(directory) / name).read_text()
                if hashlib.sha256(raw.encode()).hexdigest() != digest:
                    raise ValueError('unsupported SUSFS policy auxiliary: ' + name)
                result.append((root / 'kernel/common' / name, raw, raw))
    for name, digest in BAKA_HASHES.items():
        raw = blob('kernel/BakaSU', BAKA if source is None else source['identity']['commit'], name).decode()
        derived = adapt_baka(name, raw, source=source, susfs_commit=susfs_commit)
        result.append((root / 'kernel/BakaSU' / name, raw, derived))
    for name, digest in susfs_hashes(susfs_commit).items():
        original = blob('susfs4ksu', susfs_commit, 'kernel_patches/' + name).decode()
        dependency = root / 'susfs4ksu/kernel_patches' / name
        local = root / 'kernel/common' / name
        derived = adapt_priority(original, susfs_commit=susfs_commit) if name == 'fs/susfs.c' else original
        allowed = (derived,) if verify else (original, derived)
        if name == 'fs/susfs.c':
            allowed += tuple(value + IDENTITY_MARKER for value in allowed)
        if (hashlib.sha256(original.encode()).hexdigest() != digest
                or dependency.is_symlink() or dependency.read_text() != original
                or local.is_symlink() or local.read_text() not in allowed):
            raise ValueError('immutable current-pair SUSFS dependency changed: ' + name)
        if derived != original:
            marker = IDENTITY_MARKER if local.read_text().endswith(IDENTITY_MARKER) else ''
            result.append((local, original + marker, derived + marker))
    for path, old, new in result:
        if path.is_symlink() or path.read_text() not in ((new,) if verify else (old, new)):
            raise ValueError('current-pair Baka dependency changed: ' + str(path))
    return result
