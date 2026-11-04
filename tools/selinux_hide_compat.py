#!/usr/bin/env python3
"""Verify the pinned BakaSU SELinux ABI without changing upstream source."""

from __future__ import annotations

import fcntl
import hashlib
import os
import pathlib
import re
import stat
import sys


class CompatibilityError(RuntimeError):
    pass


# BakaSU 9097b1a1 already supplies the reviewed versioned SELinux ABI.
BAKASU_SHA256 = "510387d7f9d473109f256bf4b52fe4fb15d651e96ce235fa228db918bc68192e"


def validate_candidate(files):
    """Check the policy ABI and the producer/destructor lifetime it relies on."""
    text = files['kernel/feature/selinux_hide.c']
    if hashlib.sha256(text.encode()).hexdigest() == BAKASU_SHA256:
        return 'historical'
    def code(raw):
        return re.sub(r'/\*.*?\*/|//[^\n]*', '', raw, flags=re.S)

    flat = ' '.join(code(text).split())
    # Current upstream keeps these helpers in this translation unit. The paired
    # SUSFS consumers call our locked wrappers, so exported helpers are needless.
    # Normalize only the exact reviewed producer, leaving ABI/lifetime checks on.
    if hashlib.sha256(text.encode()).hexdigest() == A15_CURRENT_HASHES['kernel/feature/selinux_hide.c']:
        for declaration in ('int security_context_to_sid_with_policy(',
                            'int security_sid_to_context_with_policy(',
                            'void security_compute_av_user_with_policy('):
            flat = flat.replace('static ' + declaration, '__maybe_static ' + declaration)

    signature = ('__maybe_static int security_context_to_sid_with_policy('
                 'struct selinux_policy *policy, const char *scontext, '
                 'u32 scontext_len, u32 *sid, u32 def_sid, gfp_t gfp_flags, '
                 'u32 *orig_sid_p, int *orig_rc_p)')
    required = (
        '__maybe_static int security_sid_to_context_with_policy(struct selinux_policy *policy, '
        'u32 sid, char **scontext, u32 *scontext_len) {',
        '__maybe_static void security_compute_av_user_with_policy(struct selinux_policy *policy, '
        'u32 ssid, u32 tsid, u16 tclass, struct av_decision *avd) {',
        'static DEFINE_MUTEX(selinux_hide_mutex);',
        'rcu_read_lock(); orig_policy = rcu_dereference(selinux_state.policy);',
        'if (orig_sid_p) *orig_sid_p = orig_sid;',
        'if (orig_rc_p) *orig_rc_p = orig_rc;',
        'rcu_read_unlock();',
        'mutex_lock(&selinux_hide_mutex); #if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 10, 0)',
        'if (!ksu_selinux_hide_running && backup_sepolicy) {',
        'sidtab_destroy(backup_sepolicy->sidtab); kfree(backup_sepolicy->sidtab); '
        'ksu_destroy_sepolicy(backup_sepolicy); backup_sepolicy = NULL;',
    )
    rules = ' '.join(code(files['kernel/selinux/rules.c']).split())
    if ('fake_state' in text or flat.count(signature) != 2
            or any(item not in flat for item in required)
            or 'extern struct selinux_policy *backup_sepolicy;' not in files['kernel/include/ksu.h']
            or any(item not in rules for item in (
                'mutex_lock(&selinux_state.policy_mutex);',
                'backup_sepolicy = ksu_dup_sepolicy(old_pol);',
                'if (IS_ERR(backup_sepolicy)) {',
                'backup_sepolicy->sidtab = kzalloc(sizeof(*backup_sepolicy->sidtab), GFP_KERNEL);',
                'policydb_load_isids(&backup_sepolicy->policydb, backup_sepolicy->sidtab)',
                'backup_sepolicy = NULL;'))):
        raise CompatibilityError('unsupported candidate SELinux ABI or policy lifetime')
    drop = flat.split('void ksu_selinux_hide_drop_backup_if_unused() {', 1)
    if (len(drop) != 2 or not drop[1].startswith(' mutex_lock(&selinux_hide_mutex);')
            or '#endif mutex_unlock(&selinux_hide_mutex); }' not in drop[1]
            or rules.count('backup_sepolicy = ksu_dup_sepolicy(old_pol);') != 1):
        raise CompatibilityError('unsupported candidate backup policy locking')
    return 'policy-eight-argument'


# These wrappers live in the same translation unit as the private hide mutex.
# policy_mutex serializes initial policy creation; hide_mutex protects teardown.
# Never fall back to the live policy for a request selected for hiding.
WRAPPERS = """
#if defined(KSU_COMPAT_HAS_SUSFS_FEATURE_SELINUX_HIDE) && LINUX_VERSION_CODE >= KERNEL_VERSION(5, 10, 0)
int ksu_susfs_context_to_sid(const char *context, u32 len, u32 *sid, gfp_t flags)
{
    int rc = -EAGAIN;
    mutex_lock(&selinux_state.policy_mutex);
    mutex_lock(&selinux_hide_mutex);
    if (ksu_selinux_hide_running && backup_sepolicy && backup_sepolicy->sidtab &&
        rcu_access_pointer(selinux_state.policy))
        rc = security_context_to_sid_with_policy(backup_sepolicy, context, len,
                                                 sid, SECSID_NULL, flags, NULL, NULL);
    mutex_unlock(&selinux_hide_mutex);
    mutex_unlock(&selinux_state.policy_mutex);
    return rc;
}

int ksu_susfs_sid_to_context(u32 sid, char **context, u32 *len)
{
    int rc = -EAGAIN;
    mutex_lock(&selinux_state.policy_mutex);
    mutex_lock(&selinux_hide_mutex);
    if (ksu_selinux_hide_running && backup_sepolicy && backup_sepolicy->sidtab)
        rc = security_sid_to_context_with_policy(backup_sepolicy, sid, context, len);
    mutex_unlock(&selinux_hide_mutex);
    mutex_unlock(&selinux_state.policy_mutex);
    return rc;
}

int ksu_susfs_compute_av(u32 ssid, u32 tsid, u16 tclass, struct av_decision *avd)
{
    int rc = -EAGAIN;
    mutex_lock(&selinux_state.policy_mutex);
    mutex_lock(&selinux_hide_mutex);
    if (ksu_selinux_hide_running && backup_sepolicy && backup_sepolicy->sidtab) {
        security_compute_av_user_with_policy(backup_sepolicy, ssid, tsid, tclass, avd);
        rc = 0;
    }
    mutex_unlock(&selinux_hide_mutex);
    mutex_unlock(&selinux_state.policy_mutex);
    return rc;
}
#endif
"""


def adapt_android12(consumer, *, source):
    """Return both sides of the SUSFS ABI; callers must install them together.

    Input is the exact SUSFS-patched selinuxfs.c. Historical sources retain
    their fake_state ABI; the reviewed run822 consumer uses local dispatch targets.
    """
    try:
        from .bakasu_source import source_file
    except ImportError:
        from bakasu_source import source_file
    files = {name: source_file(source, name) for name in source['files']}
    mode = validate_candidate(files)
    upstream = files['kernel/feature/selinux_hide.c']
    if mode == 'historical':
        return upstream, consumer
    if hashlib.sha256(consumer.encode()).hexdigest() == A12_CONSUMERS['security/selinux/selinuxfs.c']:
        producer = android12_producer(source)
        return producer, _adapt_policy_consumers(
            {'security/selinux/selinuxfs.c': consumer}, android12=True)['security/selinux/selinuxfs.c']
    if (consumer.count('bool should_check_current = (likely(current_uid().val >= 10000 && ksu_selinux_hide_running));') != 3
            or '#ifdef CONFIG_KSU_SUSFS\nextern struct selinux_state fake_state;' not in consumer):
        raise CompatibilityError('unsupported Android12 SUSFS selection/guard')
    replacements = {
        'extern struct selinux_state fake_state;':
            'extern int ksu_susfs_context_to_sid(const char *, u32, u32 *, gfp_t);\n'
            'extern int ksu_susfs_sid_to_context(u32, char **, u32 *);\n'
            'extern int ksu_susfs_compute_av(u32, u32, u16, struct av_decision *);',
        'security_context_to_sid(&fake_state, buf, size, &sid, GFP_KERNEL)':
            'ksu_susfs_context_to_sid(buf, size, &sid, GFP_KERNEL)',
        'security_sid_to_context(&fake_state, sid, &canon, &len)':
            'ksu_susfs_sid_to_context(sid, &canon, &len)',
        'security_context_str_to_sid(&fake_state, scon, &ssid, GFP_KERNEL)':
            'ksu_susfs_context_to_sid(scon, strlen(scon), &ssid, GFP_KERNEL)',
        'security_context_str_to_sid(&fake_state, tcon, &tsid, GFP_KERNEL)':
            'ksu_susfs_context_to_sid(tcon, strlen(tcon), &tsid, GFP_KERNEL)',
        'security_compute_av_user(&fake_state, ssid, tsid, tclass, &avd);':
            'length = ksu_susfs_compute_av(ssid, tsid, tclass, &avd);\n'
            '\t\tif (length)\n\t\t\tgoto out;',
    }
    # Require the complete guarded error-handling sites, not matching call text
    # hidden in a comment or in a different control flow.
    for call in list(replacements)[1:-1]:
        block = ('\tif (should_check_current) {\n\t\tlength = ' + call + ';\n'
                 '\t\tif (length)\n\t\t\tgoto out;\n\t\tgoto bypass_orig_flow')
        if consumer.count(block) != 1:
            raise CompatibilityError('unsupported Android12 SUSFS guarded call')
    av = ('\tif (should_check_current) {\n\t\t' + list(replacements)[-1]
          + '\n\t\tgoto bypass_orig_flow3;\n\t}')
    if consumer.count(av) != 1:
        raise CompatibilityError('unsupported Android12 SUSFS access flow')
    for old, new in replacements.items():
        if consumer.count(old) != 1:
            raise CompatibilityError('unsupported Android12 SUSFS consumer shape')
        consumer = consumer.replace(old, new)
    if 'fake_state' in consumer or 'ksu_susfs_' in upstream:
        raise CompatibilityError('unsupported Android12 SUSFS consumer/source shape')
    return upstream + WRAPPERS, consumer


def integrate_android12(root, susfs_commit, common_commit, source, *, verify=False):
    """Reconstruct the exact SUSFS consumer and bind both sides of its ABI."""
    import subprocess
    import tempfile
    try:
        from .susfs_patch_contract import isolated_apply, scratch_directory
        from .susfs_statfs_context import PATCH
    except ImportError:
        from susfs_patch_contract import isolated_apply, scratch_directory
        from susfs_statfs_context import PATCH
    if source is None or validate_candidate(source['files']) == 'historical':
        return
    if source['identity']['commit'] == A15_CURRENT or android12_extended(source):
        try:
            from .android12_current_pair import integrate
        except ImportError:
            from android12_current_pair import integrate
        return integrate(root, susfs_commit, common_commit, source, verify=verify)
    relative = 'security/selinux/selinuxfs.c'
    def blob(repo, commit, name):
        if re.fullmatch('[0-9a-f]{40}', commit) is None:
            raise CompatibilityError('invalid SELinux source revision')
        return subprocess.check_output(['git', '-C', str(root / repo), 'show', commit + ':' + name], timeout=30)
    base = blob('kernel/common', common_commit, relative)
    patch = blob('susfs4ksu', susfs_commit, PATCH)
    with tempfile.TemporaryDirectory(dir=scratch_directory(), prefix='selinux-consumer-') as directory:
        path = pathlib.Path(directory) / relative
        path.parent.mkdir(parents=True)
        path.write_bytes(base)
        isolated_apply(directory, patch, '--include=' + relative).check_returncode()
        before = path.read_text()
        selected = hashlib.sha256(before.encode()).hexdigest() == A12_CONSUMERS[relative]
        if selected:
            if (susfs_commit != A12_SUSFS or common_commit != A12_COMMON
                    or hashlib.sha256(patch).hexdigest() != A12_PATCH_SHA):
                raise CompatibilityError('unsupported Android12 SUSFS/common identity')
            hooks_name = 'security/selinux/hooks.c'
            hooks_path = pathlib.Path(directory) / hooks_name
            hooks_path.write_bytes(blob('kernel/common', common_commit, hooks_name))
            isolated_apply(directory, patch, '--include=' + hooks_name).check_returncode()
            hooks_before = hooks_path.read_text()
            exec_name = 'fs/exec.c'
            exec_path = pathlib.Path(directory) / exec_name
            exec_path.parent.mkdir(parents=True)
            exec_path.write_bytes(blob('kernel/common', common_commit, exec_name))
            isolated_apply(directory, patch, '--include=' + exec_name).check_returncode()
            exec_before = exec_path.read_text()
    upstream = source['files']['kernel/feature/selinux_hide.c']
    if selected:
        producer, consumers = adapt_android12_selected(
            {relative: before, hooks_name: hooks_before}, source=source)
        consumer = consumers[relative]
    else:
        producer, consumer = adapt_android12(before, source=source)
    pairs = [(root / 'kernel/BakaSU/kernel/feature/selinux_hide.c', upstream, producer),
             (root / 'kernel/common' / relative, before, consumer)]
    if selected:
        pairs.append((root / 'kernel/common' / hooks_name, hooks_before, consumers[hooks_name]))
        pairs.append((root / 'kernel/common' / exec_name, exec_before,
                      android12_exec_consumer(exec_before, source=source)))
        # Bind the native init contract to immutable objects and its unchanged
        # local dependencies before writing any producer or consumer.
        for name in A15_HASHES:
            original = source['files'][name]
            if blob('kernel/BakaSU', A12_BAKA, name).decode() != original:
                raise CompatibilityError('immutable Android12 Baka producer changed')
            if name not in ('kernel/feature/selinux_hide.c', 'kernel/Kbuild',
                            'kernel/tools/susfs_compat.mk'):
                path = root / 'kernel/BakaSU' / name
                if path.is_symlink() or path.read_text() != original:
                    raise CompatibilityError('immutable Android12 producer dependency changed')
    # Check all files before changing any; never accept arbitrary local edits.
    for path, old, new in pairs:
        if path.is_symlink() or path.read_text() not in ((new,) if verify else (old, new)):
            raise CompatibilityError('selected SELinux producer/consumer changed')
    if not verify:
        for path, old, new in pairs:
            path.write_text(new)


A15_PATCH = 'kernel_patches/50_add_susfs_in_gki-android15-6.6.patch'
A15_PATCH_SHA = 'f51921782c6b97c30ae5dc34a58b6f5daadb1e5c3e5db7f6d04b53bd3469f4b8'
A15_SUSFS = 'c3e3d945879209ac66fa1caaaaf03474495ce161'
A15_COMMON = '712c2cd5cdc1c35470b3142e46622c0a8decc7c4'
A15_BAKA = '896e8981e0ed76ec14d1dcb39ab793438b304886'
# refresh818 retains the reviewed producer bytes and consumer patch semantics.
A15_SUSFS_IDENTITIES = (A15_SUSFS, '4a4cb1be85a4694372d3efb9420de69982eac29a')
A15_BAKA_IDENTITIES = (A15_BAKA, '7c383cfeef3a2ac450f2f1273dae74bd50356d31')
A15_HASHES = {
    'kernel/runtime/ksud_integration.c': '87987c82240ab17c5348f04ca565c84b22ed47745dae24358a4b8c251270504e',
    'kernel/runtime/ksud.h': '5707e75ec2c61c4b156d9c83c57fe2c7a4bf5ed890fe94a476cad21570469942',
    'kernel/feature/selinux_hide.c': 'e4299d4db52b3e761413928d733076dc497104cee0cd5ab27e165364cd773c5c',
    'kernel/selinux/rules.c': 'd599f97877dcff4a59201ca32dd9f765f734823d043b9569504f6eb66397b2e5',
    'kernel/include/ksu.h': '94a3745ba0d155400666035c54e587e3dfb49cf8956695a6600ec390db745bea',
    'kernel/Kbuild': 'fd8b74ba56e63b9295f85794c254495b2cd99873a614c8542b27db94f0826b79',
    'kernel/tools/susfs_compat.mk': '25eb93fe03d155f5cb19f1de8a4e291d88f0016ff0f7e53b558f63fae1a9e2a7',
}
# Fresh trusted-host public HTTPS observation; reviewed offline against A15_HASHES.
A15_CURRENT = 'd5e9e025b8b49155f8014684d64c91742b465f65'
A15_CURRENT_HASHES = {
    "kernel/Kbuild": "0e6c7668100c2b9976f9e8624771383acbb6d4246b10dea630dd80a5ddd087d9",
    "kernel/tools/susfs_compat.mk": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e",
    "kernel/runtime/ksud_integration.c": "db4cb4beff6b0dc3b10d5d08760e45eecee32e88ff459d85df531c4cf0591ef6",
    "kernel/runtime/ksud.h": "c9991da7e3c482d564254fc246a0f7cb8cc60536e91793b364cf885535764427",
    "kernel/feature/selinux_hide.c": "802cb44b9e2d59ca4de2517ceeb290fdcca050fec599b8e3f7eee52f193e50e7",
    "kernel/selinux/rules.c": "d599f97877dcff4a59201ca32dd9f765f734823d043b9569504f6eb66397b2e5",
    "kernel/include/ksu.h": "94a3745ba0d155400666035c54e587e3dfb49cf8956695a6600ec390db745bea"
}
A15_CURRENT_DEPENDENCIES = {
    "kernel/compat/kernel_compat.h": "2ac7d86964e5ae1471b515d5ed70211b6b6dc5c7102f8ba507a4c157da5e61de",
    "kernel/core/init.c": "d079c08c4765faec78546f2b12852125be5835567d6d19f6e3a0c56b65c28c7e",
    "kernel/include/uapi": "3056129f5da5ffe0db7ca7a0fab29c199575727e55bb5bafc884f510af398de4",
    "kernel/preinit/blob.S": "5d6728571f07ebbc60f6ab82f54d59a6c0833229fe21e7f827f7fbfca0dea23c",
    "kernel/preinit/preinit.c": "cbc553aeb19bf59307c1130dae66d70546974eba4f01e85fec8e4cc21a2c230b",
    "kernel/preinit/preinit.h": "2bbf8086b664038278ef4e1d2ee1c352792e602935e38879eda204133bbd4c5d",
    "kernel/preinit/runner/nolibc/arch-arm.h": "88f7ad3eac3718af1a4474d6a9b715f8d7c04387065a030bef624f3d6e0ebbee",
    "kernel/preinit/runner/nolibc/arch-arm64.h": "3da03594c317ca8424f404b07dfe79846b2ef176b51609f3adc7c02b805541cc",
    "kernel/preinit/runner/nolibc/arch-riscv.h": "5771580f06a2824e0ba1bd0339e3edcfaf123b1099d99b498308e450c2619321",
    "kernel/preinit/runner/nolibc/arch-x86.h": "dff3728a7975b40f07ed1ce581b7e80156a20ab4ecd1ce23eb74f838481319f7",
    "kernel/preinit/runner/nolibc/arch.h": "75506ea664a78d978b23a236bd30422b3a1292b4bd849b368846050152db1613",
    "kernel/preinit/runner/nolibc/compiler.h": "6d5815e9d5e1cac17a1701546b2971dca14f44277d53995202e61fe78c8fd108",
    "kernel/preinit/runner/nolibc/crt.h": "d55e7a6c9ddb17ab23420757187d271660b7a998b90cc451c8cd6f44d8e30481",
    "kernel/preinit/runner/nolibc/ctype.h": "d47103ed42d636e71b6a29bf130388132c96630986b8bd85c0b6de3b17ac3391",
    "kernel/preinit/runner/nolibc/dirent.h": "0819a5d125c3cd57a96427ca663c90e973df92f5843fba8a9575c153ae59575a",
    "kernel/preinit/runner/nolibc/elf.h": "ed833317ab3ee4fd2edb81c25cc1f8ef38772c5822825dee8c89cef3aee8dc8f",
    "kernel/preinit/runner/nolibc/errno.h": "e387b6e62a10aa0f359e6c1c2bb70f3ae0182503eb206898260dc8375de2b2e1",
    "kernel/preinit/runner/nolibc/fcntl.h": "731377ef6d2b75a1f7d0c55099c1b9ddb06ebd9190596b826c2c480fa8187b7a",
    "kernel/preinit/runner/nolibc/getopt.h": "1ef7dc359661f53a7e06d0fd18ad8b50ffd9f3fc2e27e9de5e8fc4250562dfea",
    "kernel/preinit/runner/nolibc/limits.h": "308322624750392087665072d6d5734050a5214607d1fd5ec277d072dab644e0",
    "kernel/preinit/runner/nolibc/math.h": "490220ce12a3d007fc4d4cdeff6e6174d0a1b05d44a3171622e79ee3886102ea",
    "kernel/preinit/runner/nolibc/nolibc.h": "68dedfb840d091f96723c0a54478583f824fe001520fbb13180960c7b27e5331",
    "kernel/preinit/runner/nolibc/poll.h": "5867eb76989a3de36d56b4bbe1e77e381cfd274eb363bba60c6908825bdce513",
    "kernel/preinit/runner/nolibc/sched.h": "01df6ea7b19c7529bfdd55acce307434ad995baf3ef0fe2d593dfd0a122da62b",
    "kernel/preinit/runner/nolibc/signal.h": "f7a111dc2a702a30ed508bb2ccac9c484a1f4c158c0b44a8d553e2e238aed7bb",
    "kernel/preinit/runner/nolibc/stackprotector.h": "c7d502aa7f26630eba4227c0912097ac836f6bf46140b20964a706ae8001c7ee",
    "kernel/preinit/runner/nolibc/std.h": "00307a39dca70ece7af198bd8f2a41bf240f3b2594212bdc3ee54707487aa210",
    "kernel/preinit/runner/nolibc/stdarg.h": "167fab316f4257f8cdb9c797d7977bc4bc1480592c68517f4652c1076fa9ee71",
    "kernel/preinit/runner/nolibc/stdbool.h": "9dcc141af1ac2a188152b9cddae1eea14ab96e848a813f30796499ec4827de4e",
    "kernel/preinit/runner/nolibc/stddef.h": "053c7bcdb56d3b3866e0ed6c3e2eea4fb05e0e7050def2904346334b7c3d0b05",
    "kernel/preinit/runner/nolibc/stdint.h": "2e18fd41bfd2126a5f4dbe512506ce14b542b592296b4790943c18cf39040329",
    "kernel/preinit/runner/nolibc/stdio.h": "0d4f8d229dc9014a5118be6a5f15e6180c1b94a76f24629f21e6056a2d0dc3ec",
    "kernel/preinit/runner/nolibc/stdlib.h": "2f43d0db65fd43686fea1a48fa63ed97645743adcbde69bd9e1b870bf08fe08c",
    "kernel/preinit/runner/nolibc/string.h": "e3daf381c271a7875027c009f95d4737e811c1c74e273a9d1379713819e972c0",
    "kernel/preinit/runner/nolibc/sys.h": "2ac45fbd61d1b27220e3732eb9ee4cfd4f8e7c6b8bdf67d7f6586a607902cd58",
    "kernel/preinit/runner/nolibc/sys/auxv.h": "8e6c6d1dd383a9aadbba4ce747792e05e937f68aa15b6c22819cc8a0f9dd77fa",
    "kernel/preinit/runner/nolibc/sys/ioctl.h": "166431fc2842cdff763bd16c72baed0a81a202d3dcc51b9173d5db2f5814c7b8",
    "kernel/preinit/runner/nolibc/sys/mman.h": "be683db378e869b2ff0609151d1a5ec92be1833d5ba4cdc2f753d239335d67ec",
    "kernel/preinit/runner/nolibc/sys/mount.h": "b93f9c67be159c9f3fd7456d2bd2fc91d229a015bf63d3c0b6bdd53c457a8199",
    "kernel/preinit/runner/nolibc/sys/prctl.h": "5c511c60e2ebc72d3696e5b0cc83539d048d5d6c1469f5e06c061d75ab822e20",
    "kernel/preinit/runner/nolibc/sys/random.h": "2599d786afd0f2b29784077d3c2715a35f6bb62791908c2a203a15f9c1cf091e",
    "kernel/preinit/runner/nolibc/sys/reboot.h": "7fd274c8497f7f42666d6079f7328bca93e779bb535e7507a1309339d28a3fae",
    "kernel/preinit/runner/nolibc/sys/resource.h": "6441d470b47441dedb27964aaff78f20fe8eb74a47a0fa06a100bf858752b70d",
    "kernel/preinit/runner/nolibc/sys/stat.h": "d7c686243542f457c7c14703edb2e55785a67289f38324414118d1728db56311",
    "kernel/preinit/runner/nolibc/sys/syscall.h": "1bb90b0187f7b95e266c30fce0472499bfdb0e25ec6ea6fae008d9e6cbd79267",
    "kernel/preinit/runner/nolibc/sys/sysmacros.h": "b207102879cb8b161e26fb17c2bfe8582006348c1048e6fa399944819997a988",
    "kernel/preinit/runner/nolibc/sys/time.h": "a329331bdc6eea631f2d2a61a8cf9a0a54ae3305d4aca2928cf3a20eee3a118d",
    "kernel/preinit/runner/nolibc/sys/timerfd.h": "ac74ddd0508dfb334e1994276d9bbafbde1867e76929c6d6bc29e71e6116cbfe",
    "kernel/preinit/runner/nolibc/sys/types.h": "b5d3eab52cb05c996f1b6c662c1bee9dfa2830ed144dba3c8df0e8284d259321",
    "kernel/preinit/runner/nolibc/sys/utsname.h": "b9d43c3ca23c7c128a9be89b9b57748522cd8e50e6e00a118c61b9f233d9ebc0",
    "kernel/preinit/runner/nolibc/sys/wait.h": "4f95e72f2755b5b15951428889c4cf18e8950797205b543e3e5ef2e9a8980907",
    "kernel/preinit/runner/nolibc/time.h": "74e4a912fc5d79aaa830f3768f1ee0c48659678911b85722b89c516234d7df2e",
    "kernel/preinit/runner/nolibc/types.h": "d4a9d93276195aae51c65da1ee6ddf403ecfe0828bdf5fdbfe8dc1c1d996671f",
    "kernel/preinit/runner/nolibc/unistd.h": "d36553a8c3e0016c3eb0ed24c09942948c39ff521aa26a3247ff39d3420e69c5",
    "kernel/preinit/runner/runner.c": "55559b209b6ba840b735d5f7a7dad341c8d0b6d888ab15777311de090a4592ce",
    "kernel/tools/code_generation/preinit_runner/preinit_runner.mk": "3461eaa72bd7ca96933fae3797b7f6e828c127ea042118dbc43d902361dd5c65",
    "uapi/app_profile.h": "dffad173122bb7bb183a61b5c24269e3cb36e3d4f22598cd34c0130945bed615",
    "uapi/feature.h": "173db5f7255ea4d4718499c47136909211db18fffaf5a59ede2d8329c25dd109",
    "uapi/ksu.h": "0fd450a02d80ffd0ee0ae0294e6e6a12135ae0b67e67778ff994df7b83eddc77",
    "uapi/selinux.h": "4a881bdd7d849fc53ba93b50a5491930dc24dcb461e7b8ee7d15e540217b9e77",
    "uapi/sulog.h": "a84726fb3e103f134b0900a0c41ece3d6ce72f89ba97ad2fc4365729f7c64a9c",
    "uapi/supercall.h": "ca9b0db60a58ad8252d268f75b4283676e2fb95c5274d5b8f482ac74607e7d9d"
}
# Git mode 120000 stores the link text, never the referent bytes.
A15_CURRENT_DEPENDENCY_MODES = {name: ('120000' if name == 'kernel/include/uapi' else '100644')
                                for name in A15_CURRENT_DEPENDENCIES}


A15_CONSUMERS = {
    'security/selinux/selinuxfs.c': 'bebdbc3838753b87c7934365cc8d0813021c9a44014075dff6613da1b76272d3',
    'security/selinux/hooks.c': '6ce64111171a59bbb0ad4abecbbe6ffd96ce65634824db9a601e0d3ab1ff87aa',
}

# This SUSFS revision supports kernels without its separate preinit producer.
# Baka uses ksud_integration's exec/read boot path instead (bound by A15_HASHES).
A15_PREINIT_SELECTION = ('/* BakaSU uses its native ksud exec/read init path. */\n'
                         '#define KSU_NO_PREINIT\n')


def android15_exec_consumer(text, *, source=None, android12=False):
    """Select SUSFS's native compatibility guard in the reconstructed consumer."""
    if (text.count('\n#ifndef KSU_NO_PREINIT\n') != 4
            or '#define KSU_NO_PREINIT' in text
            or text.count('ksu_setup_preinit_file(') != 2
            or text.count('ksu_preinit_handle_post_execveat(') != 2):
        raise CompatibilityError('unsupported Android15 preinit consumer shape')
    if source is not None and (source['identity']['commit'] == A15_CURRENT or android12_extended(source) or android12):
        (android12_producer if android12 else android15_producer)(source)
        # Recover at the shared exit: allocation/limit failures skip out_free,
        # while argument/exec failures must first release their bprm exactly once.
        start = text.index('\n#ifndef KSU_NO_PREINIT\n\tif (unlikely(is_ksu_preinit_session))')
        end = text.index('#endif // #ifndef KSU_NO_PREINIT\n', start) + len('#endif // #ifndef KSU_NO_PREINIT\n')
        recovery = text[start:end]
        recovery = recovery.replace('\t\t\tfree_bprm(bprm);\n', '').replace('\t\tgoto out_free;\n', '')
        text = text[:start] + text[end:]
        signature = 'static int do_execveat_common('
        first = text.index(signature)
        exit_at = text.index('out_ret:\n', first) + len('out_ret:\n')
        text = text[:exit_at] + '#ifdef CONFIG_KSU_SUSFS' + recovery + '#endif\n' + text[exit_at:]
        return text.replace('int preinit_fd = 0;', 'int preinit_fd = -1;', 1).replace(
            'if (preinit_fd > 0)', 'if (preinit_fd >= 0)', 1)
    return text.replace('#ifndef KSU_NO_PREINIT\n',
                        A15_PREINIT_SELECTION + '#ifndef KSU_NO_PREINIT\n', 1)

# One lock interval per operation: backup SIDs must never outlive their policy.
# Creation uses policy_mutex, teardown uses selinux_hide_mutex. This ordering
# matches the existing A12 wrappers and never returns a backup SID to hooks.c.
A15_WRAPPERS = """
#if defined(KSU_COMPAT_HAS_SUSFS_FEATURE_SELINUX_HIDE) && LINUX_VERSION_CODE >= KERNEL_VERSION(6, 6, 0)
static bool ksu_susfs_policy_lock(void)
{
    mutex_lock(&selinux_state.policy_mutex);
    mutex_lock(&selinux_hide_mutex);
    return ksu_selinux_hide_running && backup_sepolicy && backup_sepolicy->sidtab &&
           rcu_access_pointer(selinux_state.policy);
}

static void ksu_susfs_policy_unlock(void)
{
    mutex_unlock(&selinux_hide_mutex);
    mutex_unlock(&selinux_state.policy_mutex);
}

int ksu_susfs_check_context(const char *context, u32 size, char **canon, u32 *len)
{
    u32 sid;
    int rc = -EAGAIN;
    if (ksu_susfs_policy_lock()) {
        rc = security_context_to_sid_with_policy(backup_sepolicy, context, size,
                                                 &sid, SECSID_NULL, GFP_KERNEL, NULL, NULL);
        if (!rc)
            rc = security_sid_to_context_with_policy(backup_sepolicy, sid, canon, len);
    }
    ksu_susfs_policy_unlock();
    return rc;
}

int ksu_susfs_access(const char *scon, const char *tcon, u16 tclass, struct av_decision *avd)
{
    u32 ssid, tsid;
    int rc = -EAGAIN;
    if (!ksu_susfs_policy_lock())
        goto out;
    rc = security_context_to_sid_with_policy(backup_sepolicy, scon, strlen(scon),
                                             &ssid, SECSID_NULL, GFP_KERNEL, NULL, NULL);
    if (rc)
        goto out;
    rc = security_context_to_sid_with_policy(backup_sepolicy, tcon, strlen(tcon),
                                             &tsid, SECSID_NULL, GFP_KERNEL, NULL, NULL);
    if (rc)
        goto out;
    security_compute_av_user_with_policy(backup_sepolicy, ssid, tsid, tclass, avd);
    avd->seqno = 1;
out:
    ksu_susfs_policy_unlock();
    return rc;
}

int ksu_susfs_current_sid(const char *context, u32 size, u32 *sid)
{
    u32 backup_sid;
    int rc = -EAGAIN, orig_rc = -EAGAIN;
    if (ksu_susfs_policy_lock()) {
        rc = security_context_to_sid_with_policy(backup_sepolicy, context, size,
                                                 &backup_sid, SECSID_NULL, GFP_KERNEL, sid, &orig_rc);
        rc = rc ?: orig_rc;
    }
    ksu_susfs_policy_unlock();
    return rc;
}
#endif
"""


# run822 has the same Baka policy ABI and dispatch semantics as A15, with
# explicit state arguments in 5.10's stock consumers. Keep the legacy wrappers
# in the derived producer: bakasu_source.verify owns this exact append contract.
LEGACY_WRAPPERS = WRAPPERS
A12_POLICY_WRAPPERS = A15_WRAPPERS.replace('KERNEL_VERSION(6, 6, 0)', 'KERNEL_VERSION(5, 10, 0)', 1)
WRAPPERS += A12_POLICY_WRAPPERS
A12_SUSFS = 'f43926dc94b8ffbf9b74321313536600f69367b1'
A12_COMMON = 'eb73d8c38cf54ad3e6dcd8d60182390c82925884'
A12_BAKA = '7c383cfeef3a2ac450f2f1273dae74bd50356d31'
A12_PATCH_SHA = '5f8999848a0b1689368d3ae143b8f7199264512ceadf2aae567052bff04494c8'
A12_EXEC_SHA = 'f70c585fb9d268003633f6423e204e6981530fb1ef2c654c7633e4df471f8ffd'
A12_CONSUMERS = {
    'security/selinux/selinuxfs.c': 'de0d58808941e795502d9cf7ac9b5dc6aae588484e4add7c3fb22f96c2fc1173',
    'security/selinux/hooks.c': '91d953daff9a3df0cc44c538ead0327ce0d76838eb915211c474d89ce1ae5508',
}


def android12_extended(source):
    try:
        from . import android12_bakasu_source as a12
    except ImportError:
        import android12_bakasu_source as a12
    if a12.selected(source):
        a12.validate(source)
        return True
    return False


def android12_producer(source):
    if android12_extended(source):
        validate_candidate(source['files'])
        return source['files']['kernel/feature/selinux_hide.c'] + WRAPPERS
    if source['identity']['commit'] not in (A12_BAKA, A15_CURRENT):
        raise CompatibilityError('unsupported Android12 BakaSU identity')
    # All seven producer/header/feature/lifetime bytes match the reviewed A15
    # source. Reuse its exact proof check, not its kernel-version guard.
    android15_producer(source)
    return source['files']['kernel/feature/selinux_hide.c'] + WRAPPERS


def android12_exec_consumer(text, *, source):
    """Select the native SUSFS contract only for the exact reviewed A12 pair."""
    android12_producer(source)
    if hashlib.sha256(text.encode()).hexdigest() != A12_EXEC_SHA:
        raise CompatibilityError('unsupported Android12 exec consumer identity/guard/call')
    return android15_exec_consumer(text)


def adapt_android12_selected(consumers, *, source):
    producer = android12_producer(source)
    if set(consumers) != set(A12_CONSUMERS) or any(
            hashlib.sha256(consumers[name].encode()).hexdigest() != digest
            for name, digest in A12_CONSUMERS.items()):
        raise CompatibilityError('unsupported Android12 consumer identity/guard/signature')
    return producer, _adapt_policy_consumers(consumers, android12=True)


def android15_producer(source):
    try:
        from .bakasu_source import source_file
    except ImportError:
        from bakasu_source import source_file
    if android12_extended(source):
        validate_candidate(source['files'])
        return source_file(source, 'kernel/feature/selinux_hide.c') + A15_WRAPPERS
    current = source['identity']['commit'] == A15_CURRENT
    if not current and source['identity']['commit'] not in A15_BAKA_IDENTITIES:
        raise CompatibilityError('unsupported Android15 BakaSU identity')
    for name, digest in (A15_CURRENT_HASHES if current else A15_HASHES).items():
        if hashlib.sha256(source_file(source, name).encode()).hexdigest() != digest:
            raise CompatibilityError('unsupported Android15 producer/guard/lifetime: ' + name)
    validate_candidate(source['files'])
    return source_file(source, 'kernel/feature/selinux_hide.c') + A15_WRAPPERS


def adapt_android15(consumers, *, source, susfs_commit=None):
    producer = android15_producer(source)
    try:
        from . import susfs_current_pair as pair
    except ImportError:
        import susfs_current_pair as pair
    hashes = A15_CONSUMERS
    if susfs_commit in pair.SUSFS_IDENTITIES:
        if ((susfs_commit == pair.CURRENT_SUSFS or source['identity']['commit'] != pair.BAKA)
                and not android12_extended(source)):
            raise CompatibilityError('unsupported current Android15 SUSFS/Baka pair')
        hashes = pair.CURRENT_CONSUMERS if susfs_commit == pair.CURRENT_SUSFS else pair.CONSUMERS
    if set(consumers) != set(hashes) or any(
            hashlib.sha256(consumers[name].encode()).hexdigest() != digest
            for name, digest in hashes.items()):
        raise CompatibilityError('unsupported Android15 consumer identity/guard/signature')

    if susfs_commit == pair.CURRENT_SUSFS:
        return producer, _adapt_native_policy_consumers(consumers)
    return producer, _adapt_policy_consumers(consumers)


def _adapt_native_policy_consumers(before):
    """Keep native dispatch/permissions, use one locked backup-policy operation."""
    fs = before['security/selinux/selinuxfs.c']
    for kind in ('context', 'access'):
        marker = 'static ssize_t susfs_sel_write_' + kind + '(struct file *file, char *buf, size_t size)\n{'
        start = fs.index(marker); end = fs.index('\n}', start) + 2
        original = fs[start:end]
        body = original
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
    call = ('susfs_security_context_to_sid(value, size,\n'
            '\t\t\t\t\t\t&sid, GFP_KERNEL)')
    if hooks.count(call) != 1:
        raise CompatibilityError('unsupported Android15 setprocattr conversion')
    hooks = hooks.replace(call, 'ksu_susfs_current_sid(value, size, &sid)', 1)
    hooks = hooks.replace('static int susfs_selinux_setprocattr',
        'extern int ksu_susfs_current_sid(const char *, u32, u32 *);\nstatic int susfs_selinux_setprocattr', 1)
    return {'security/selinux/selinuxfs.c': fs, 'security/selinux/hooks.c': hooks}


def _adapt_policy_consumers(consumers, *, android12=False):
    # Called only after exact complete consumer identity validation.
    def function(text, signature):
        start = text.index(signature + '\n{')
        # Reviewed functions have no file-scope closing braces inside literals.
        end = text.index('\n}', start) + 2
        return text[start:end]

    fs = consumers['security/selinux/selinuxfs.c']
    for kind in ('context', 'access'):
        signature = 'ssize_t sel_write_' + kind + '(struct file *file, char *buf, size_t size)'
        original = function(fs, 'static ' + signature)
        body = original.replace('sel_write_' + kind, 'my_write_' + kind, 1)
        if android12:
            body = body.replace('\tstruct selinux_fs_info *fsi = file_inode(file)->i_sb->s_fs_info;\n'
                                '\tstruct selinux_state *state = fsi->state;\n', '', 1)
        if kind == 'context':
            body = body.replace('\tu32 sid, len;', '\tu32 len;')
            start = body.index('\tlength = security_context_to_sid(')
            end = body.index('\n\tlength = -ERANGE;', start)
            body = (body[:start] + '\tlength = ksu_susfs_check_context(buf, size, &canon, &len);\n'
                    '\tif (length)\n\t\tgoto out;\n' + body[end:])
        else:
            body = body.replace('\tu32 ssid, tsid;\n', '')
            start = body.index('\tlength = security_context_str_to_sid(')
            end = body.index('\n\tlength = scnprintf(', start)
            body = (body[:start] + '\tlength = ksu_susfs_access(scon, tcon, tclass, &avd);\n'
                    '\tif (length)\n\t\tgoto out;\n' + body[end:])
        fs = fs.replace(original, original + '\n\n#ifdef CONFIG_KSU_SUSFS\n' + body + '\n#endif', 1)
        fs = fs.replace('extern ssize_t my_write_' + kind, 'static ssize_t my_write_' + kind, 1)
    fs = fs.replace('static ssize_t my_write_context',
                    'extern int ksu_susfs_check_context(const char *, u32, char **, u32 *);\n'
                    'extern int ksu_susfs_access(const char *, const char *, u16, struct av_decision *);\n'
                    'static ssize_t my_write_context', 1)
    if 'security/selinux/hooks.c' not in consumers:
        return {'security/selinux/selinuxfs.c': fs}
    hooks = consumers['security/selinux/hooks.c']
    signature = 'static int selinux_setprocattr(const char *name, void *value, size_t size)'
    original = function(hooks, signature)
    body = original.replace('selinux_setprocattr', 'my_setprocattr', 1)
    body = body.replace('security_context_to_sid(' + ('&selinux_state, ' if android12 else '') +
                        'value, size,\n\t\t\t\t\t\t&sid, GFP_KERNEL)',
                        'ksu_susfs_current_sid(value, size, &sid)', 1)
    if 'ksu_susfs_current_sid(value' not in body:
        raise CompatibilityError('unsupported Android15 setprocattr conversion')
    hooks = hooks.replace(original, original + '\n\n#ifdef CONFIG_KSU_SUSFS\n' + body + '\n#endif', 1)
    hooks = hooks.replace('extern int my_setprocattr',
                          'extern int ksu_susfs_current_sid(const char *, u32, u32 *);\nstatic int my_setprocattr', 1)
    return dict(zip(A15_CONSUMERS, (fs, hooks)))



def android15_native_dependency(name, raw):
    """Derive only the two reviewed native-preinit corrections."""
    text = raw.decode()
    if name == 'kernel/preinit/preinit.c':
        return text.replace('if (*retval && *preinit_fd > 0)',
                            'if (*retval && *preinit_fd >= 0)', 1).encode()
    if name == 'kernel/tools/code_generation/preinit_runner/preinit_runner.mk':
        text = text.replace('$(warning -- $(REPO_NAME): $(KSU_UAPI_INC) not found, preinit disabled)\n'
                            'ccflags-y += -DKSU_NO_PREINIT',
                            '$(error required target UAPI headers unavailable at $(KSU_UAPI_INC))', 1)
        # Preprocess the actual runner with its actual flags. This validates the
        # complete include closure, including generated ARM64 asm headers.
        anchor = '\nKSU_RUNNER_LIBS :='
        probe = ('\nKSU_RUNNER_UAPI_OK := $(shell $(CC) $(KSU_RUNNER_CFLAGS) -E '
                 '$(KSU_RUNNER_SRC)/runner.c -o /dev/null >/dev/null 2>&1 && echo yes)\n'
                 'ifneq ($(KSU_RUNNER_UAPI_OK),yes)\n'
                 '$(error required target UAPI headers cannot preprocess preinit runner at $(KSU_UAPI_INC))\n'
                 'endif\n')
        text = text.replace(anchor, probe + anchor, 1)
        return text.encode()
    return raw

def integrate_android15(root, susfs_commit, common_commit, source, *, verify=False):
    import subprocess
    import tempfile
    try:
        from .susfs_patch_contract import isolated_apply, scratch_directory
    except ImportError:
        from susfs_patch_contract import isolated_apply, scratch_directory
    if source is None or validate_candidate(source['files']) == 'historical':
        return None
    try:
        from . import susfs_current_pair as pair
    except ImportError:
        import susfs_current_pair as pair
    extended = android12_extended(source)
    current_pair = pair.supported(susfs_commit, common_commit, source['identity']['commit'], source=source)
    historical_pair = susfs_commit in A15_SUSFS_IDENTITIES and common_commit == A15_COMMON
    if not current_pair and not historical_pair:
        raise CompatibilityError('unsupported Android15 SUSFS/common identity')
    def blob(repo, commit, name):
        return subprocess.check_output(['git', '-C', str(root / repo), 'show', commit + ':' + name], timeout=30)
    patch = blob('susfs4ksu', susfs_commit, A15_PATCH)
    local_patch = root / 'susfs4ksu' / A15_PATCH
    if (hashlib.sha256(patch).hexdigest() != (pair.patch_sha(susfs_commit) if current_pair else A15_PATCH_SHA) or local_patch.is_symlink()
            or local_patch.read_bytes() != patch):
        raise CompatibilityError('immutable Android15 SUSFS patch changed')
    before = {}
    with tempfile.TemporaryDirectory(dir=scratch_directory(), prefix='a15-selinux-') as directory:
        names = (*A15_CONSUMERS, 'fs/exec.c')
        for name in names:
            path = pathlib.Path(directory) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob('kernel/common', common_commit, name))
        isolated_apply(directory, patch, *('--include=' + name for name in names)).check_returncode()
        before = {name: (pathlib.Path(directory) / name).read_text() for name in A15_CONSUMERS}
        exec_before = (pathlib.Path(directory) / 'fs/exec.c').read_text()
    producer, consumers = adapt_android15(before, source=source, susfs_commit=susfs_commit)
    exec_after = android15_exec_consumer(exec_before, source=source)
    native_pairs = []
    if source['identity']['commit'] == A15_CURRENT or extended:
        checkout = root / 'kernel/BakaSU'
        if extended:
            try:
                from . import android12_bakasu_source as closure, bakasu_source
            except ImportError:
                import android12_bakasu_source as closure, bakasu_source
            closure.check_modes(checkout, source['modes'])
        dependencies = ({n: h for n, h in source['hashes'].items() if n not in bakasu_source.SOURCE_PATHS}
                        if extended else A15_CURRENT_DEPENDENCIES)
        modes = source['modes'] if extended else A15_CURRENT_DEPENDENCY_MODES
        for name, digest in dependencies.items():
            raw = blob('kernel/BakaSU', source['identity']['commit'], name)
            path = checkout / name
            mode = modes[name]
            tree = subprocess.check_output(['git', '-C', str(checkout), 'ls-tree',
                                            source['identity']['commit'], '--', name], timeout=30).decode().strip()
            expected_oid = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
            derived = android15_native_dependency(name, raw)
            if extended and current_pair and name in pair.BAKA_HASHES:
                derived = pair.adapt_baka(name, raw.decode(), source=source, susfs_commit=susfs_commit).encode()
            if extended and susfs_commit == pair.CURRENT_SUSFS and name == 'kernel/Kconfig':
                derived = pair.priority_config(raw)
            valid_parents = all(not parent.is_symlink() for parent in path.parents
                                if parent != checkout and checkout in parent.parents)
            try:
                info = path.lstat()
                if mode == '120000':
                    local_ok = stat.S_ISLNK(info.st_mode) and os.fsencode(os.readlink(path)) == raw
                else:
                    local_ok = (stat.S_ISREG(info.st_mode) and not info.st_mode & 0o111
                                and path.read_bytes() in ((derived,) if verify else (raw, derived)))
            except OSError:
                local_ok = False
            if (hashlib.sha256(raw).hexdigest() != digest
                    or tree != f'{mode} blob {expected_oid}\t{name}'
                    or not valid_parents or not local_ok):
                raise CompatibilityError('immutable Android15 native init dependency changed: ' + name)
            if derived != raw:
                native_pairs.append((path, raw.decode(), derived.decode()))
    producer_name = 'kernel/feature/selinux_hide.c'
    # Bind the selected proof to the immutable Baka Git object as well.
    selected_baka = source['identity']['commit']
    if blob('kernel/BakaSU', selected_baka, producer_name).decode() != source['files'][producer_name]:
        raise CompatibilityError('immutable Android15 Baka producer changed')
    for name in ('kernel/selinux/rules.c', 'kernel/include/ksu.h'):
        path = root / 'kernel/BakaSU' / name
        if (path.is_symlink() or path.read_text() != source['files'][name]
                or blob('kernel/BakaSU', selected_baka, name).decode() != source['files'][name]):
            raise CompatibilityError('immutable Android15 policy lifetime dependency changed')
    pairs = [(root / 'kernel/BakaSU' / producer_name, source['files'][producer_name], producer)]
    pairs += [(root / 'kernel/common' / name, before[name], consumers[name]) for name in A15_CONSUMERS]
    pairs.append((root / 'kernel/common/fs/exec.c', exec_before, exec_after))
    pairs += native_pairs
    if current_pair:
        pairs += pair.pairs(root, blob, verify=verify,
                            susfs_commit=susfs_commit, common_commit=common_commit, source=source)
    for path, old, new in pairs:
        if path.is_symlink() or path.read_text() not in ((new,) if verify else (old, new)):
            raise CompatibilityError('selected Android15 SELinux producer/consumer changed')
    if not verify:
        for path, old, new in pairs:
            path.write_text(new)
    # Build identity is appended after integration; keep correction evidence stable.
    return {str(path.relative_to(root)): dict(
                before_sha256=hashlib.sha256(old.removesuffix(pair.IDENTITY_MARKER).encode()).hexdigest(),
                after_sha256=hashlib.sha256(new.removesuffix(pair.IDENTITY_MARKER).encode()).hexdigest())
            for path, old, new in pairs}


def _linkage_text(text: str, *, source=None) -> tuple[str, str]:
    if source is not None:
        try:
            from .bakasu_source import source_file
        except ImportError:
            from bakasu_source import source_file
        files = {name: source_file(source, name) for name in source['files']}
        validate_candidate(files)
        if text != files['kernel/feature/selinux_hide.c']:
            raise CompatibilityError('candidate SELinux source changed')
        return 'upstream-fixed', text
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != BAKASU_SHA256:
        raise CompatibilityError("BakaSU selinux_hide source identity changed")
    return "upstream-fixed", text


def rewrite(path: pathlib.Path, *, linkage: bool = False, source=None) -> str:
    supplied = pathlib.Path(path)
    if supplied.is_symlink():
        raise CompatibilityError("selinux_hide source must be a regular non-symlink file")
    absolute = pathlib.Path(os.path.abspath(os.fspath(supplied)))
    flags = os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        fd = os.open(absolute, flags)
    except OSError as error:
        raise CompatibilityError(
            "selinux_hide source must be a regular non-symlink file"
        ) from error
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise CompatibilityError("selinux_hide source must be a regular file")
        chunks = []
        while True:
            chunk = os.read(fd, 131072)
            if not chunk:
                break
            chunks.append(chunk)
        try:
            text = b"".join(chunks).decode("utf-8")
        except UnicodeDecodeError as error:
            raise CompatibilityError("selinux_hide source is not UTF-8") from error
        form, result = _linkage_text(text, source=source)
        updated = result.encode("utf-8")
        os.lseek(fd, 0, os.SEEK_SET)
        view = memoryview(updated)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise CompatibilityError("selinux_hide source write made no progress")
            view = view[written:]
        os.ftruncate(fd, len(updated))
        os.fsync(fd)
        after = os.lstat(absolute)
        if stat.S_ISLNK(after.st_mode) or (after.st_dev, after.st_ino) != (
            before.st_dev,
            before.st_ino,
        ):
            raise CompatibilityError("selinux_hide source path changed during rewrite")
        return form
    finally:
        os.close(fd)


def main() -> int:
    args = sys.argv[1:]
    linkage = args[:1] == ["--linkage"]
    if linkage:
        args = args[1:]
    if len(args) != 1:
        raise SystemExit(f"usage: {sys.argv[0]} [--linkage] SELINUX_HIDE_C")
    print(rewrite(pathlib.Path(args[0]), linkage=linkage))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
