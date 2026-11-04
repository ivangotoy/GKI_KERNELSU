"""Exact reviewed Android12 Baka source closure; identities remain producer-bound.

Captured from the complete trusted-host audit of main 516d3e87 on 2026-11-02.
Accept the same consumed bytes at forward identities, never arbitrary mixtures.
Android15 shares this upstream closure; its integration transforms remain family-specific.
"""
import hashlib

HASHES = {
    "kernel/Kbuild": "b3a3f70fa96935fef441dfef12abf9808195b7806b88f911980226f65a095e60",
    "kernel/Kconfig": "2f10a71bc72dbb082fb9beaaaa59a292c5875b0c18f0f914d5489030a77f342d",
    "kernel/compat/apatch_conflict.h": "9143625b9c820dca71114677b7ac20a92dd728cca12c844be53b7981931a5c2b",
    "kernel/compat/kernel_compat.h": "2ac7d86964e5ae1471b515d5ed70211b6b6dc5c7102f8ba507a4c157da5e61de",
    "kernel/core/init.c": "19b0202f82efcb66542e2e45897931521364382494380a4f78cee4b0c0529f88",
    "kernel/feature/adb_root.h": "5f52b45eb53e6d554239291981e084d16fa2e80e2c656cd9456e76e4791f968e",
    "kernel/feature/dynamic_manager.h": "d4380130fce7f201f1e831941d249ab93edafc22575904628c0f2417ed20df1b",
    "kernel/feature/kernel_umount.h": "5ec6c536d1dadbd84be5e735425547bc792d9f0b0b43adc4b8eca1f5266b0993",
    "kernel/feature/module_blacklist.h": "746dabd2ee63c5cf924defc0d5d86196f5e9d727480e6abecdc046dc207fed0e",
    "kernel/feature/selinux_hide.c": "802cb44b9e2d59ca4de2517ceeb290fdcca050fec599b8e3f7eee52f193e50e7",
    "kernel/feature/selinux_hide.h": "a2342ccd4a26f5d76608759461b7a9fc7b8e99c6abba4027a548fc044bc3fb33",
    "kernel/feature/shell_su_adb_only.h": "5fef4f8cc23d6338991ab30e442136c3b8eb0ad07fc479faecfff8b28f4e4652",
    "kernel/feature/sucompat.h": "e18cda16748775dc9a3d53710fe2601a20c3a81c207114f127ad84eb61539473",
    "kernel/feature/sulog.h": "753991b56d0b4c431cfc33a8deea683fa57b6f05ee13c8d66028a921e69eb046",
    "kernel/hook/lsm_hook_magic.h": "693dec72aaaa81400693f69f5ada53c01542166835188f2609eab9a8a2278ef4",
    "kernel/hook/lsm_hooks.h": "907da32b82f30a0af30665aa7dd06e3dcdec9cab43249384a61ce4ba792acf75",
    "kernel/hook/patch_memory.h": "a50dfa8768c89d1f31f0b1133f44b4386c4765e75b64fc96d390fd9eeef947fc",
    "kernel/hook/setuid_hook.h": "12b482823dc03e1fe3deba94f409078c8ec40ef23cb1a8e7e1eb208072663f5c",
    "kernel/hook/syscall_event_bridge.h": "252afbb7af93659d4494732d88be5ff59d0d9f4aa5fd6c2f4b3ad99d9906d3fe",
    "kernel/hook/syscall_hook.h": "6d279f14d2a14a82f252a30d0d6701bffa22642ee371c4a1a6714d259b293e14",
    "kernel/hook/syscall_hook_manager.h": "1278d2aa40e3640682560a2a9502782462d6cc0b5f4908fe090fbbfa231a2c91",
    "kernel/hook/tp_marker.h": "af7de3d73905ce31bb3ccbc7d354496991ff98af8e643a03ff21f6df122fcceb",
    "kernel/include/arch.h": "84cd3804faab495620913616236e20c2ffc8f7ad4ca591fd0383d835cf7194b9",
    "kernel/include/klog.h": "880615619bc43207bf5f6227a8317ce2b6925f298a4e4816f1889596e3c98cdb",
    "kernel/include/ksu.h": "94a3745ba0d155400666035c54e587e3dfb49cf8956695a6600ec390db745bea",
    "kernel/include/uapi": "3056129f5da5ffe0db7ca7a0fab29c199575727e55bb5bafc884f510af398de4",
    "kernel/infra/btf_parser.c": "cc81049786568bd9adad4b8428d4f13165433e277a555863e4c837efaff5cac2",
    "kernel/infra/btf_parser.h": "56efa2dce3f33d650745ec172927f6b2275a5b0085283a80227d9e66be10d3b5",
    "kernel/infra/file_wrapper.c": "81dfdf4ff567d3ba6127846ab2519f7d65cbaa0f1ea2fac8ddd70d99e9759426",
    "kernel/infra/file_wrapper.h": "58b15b29daba43699a82fc2f42fcdf927f9cdcd01cf079f7f3f9ce67b2dd89c9",
    "kernel/infra/symbol_resolver.h": "8e25a7c0f42e7d4d52302327fb33a458816b0e000b319610bc36be366f10d6f3",
    "kernel/manager/apk_sign.h": "52ae73d04abc842e2277c3d7360cb325220569c1f888d09837ea5427ff34771f",
    "kernel/manager/manager_identity.h": "371fef1e9a91bb269090a28f4dcc4c182c9eb2f696ce9c1380c61210ab1af358",
    "kernel/manager/manager_observer.h": "511ed234c8336dc33a23aa59cbebacaacfcffbb6ef1e005167e95df0801b6714",
    "kernel/manager/manager_sign.h": "f387367c04f8c2bfcb7bd7bb46316dd1e802e92c87e20b5d2590256f564397ea",
    "kernel/manager/throne_tracker.c": "ccb8e63b10e145d894d83bfcae937bde5b605717991d58c61ac59329776a0dbb",
    "kernel/manager/throne_tracker.h": "9ada871b770067b94753712a69c65123954ac23f83a583c85713d518b4ec40b0",
    "kernel/policy/allowlist.h": "3d7ec32595e7116bbfbf357588053152ab0af657329cf77db73428c55968c1e7",
    "kernel/policy/app_profile.h": "7474eb42ba4b42578630df3409a569f5cd6c687bc507a7c49af5913e37545a71",
    "kernel/policy/feature.h": "2f004ac54aca75e79d3a58c247e5115e31eb3cfb48b07cb38f73135fbee73a5e",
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
    "kernel/runtime/ksud.h": "c9991da7e3c482d564254fc246a0f7cb8cc60536e91793b364cf885535764427",
    "kernel/runtime/ksud_boot.h": "fcca35b39def78c0f386320cd3c05ae297c5bb7303a3cd523d780abdf3536e39",
    "kernel/runtime/ksud_integration.c": "db4cb4beff6b0dc3b10d5d08760e45eecee32e88ff459d85df531c4cf0591ef6",
    "kernel/selinux/inode.c": "aef8e935b89222f7d2ebb71b830c56d658a08f423c06a1e0a11b37b6163e890f",
    "kernel/selinux/rules.c": "d599f97877dcff4a59201ca32dd9f765f734823d043b9569504f6eb66397b2e5",
    "kernel/selinux/selinux.c": "7bc8b69fa235f1a199c0940bbf18761c30b7ff388d23ae6a1c4db0ed32957678",
    "kernel/selinux/selinux.h": "1aff9acf8e3cda760a086ea2f054e963825652403abf97c0711997385d3bbca2",
    "kernel/selinux/selinux_defs.h": "4d167aa3f2d8f8f78e3ffe9f0f21b536685403c998a286239e8204914136cb66",
    "kernel/selinux/sepolicy.h": "b3ce9d15a8e79804f294e0c1104325b28bf33c732f331b47fdcd5485a3570472",
    "kernel/sulog/event.h": "afe01c64e6c9785d264002a1e27e14e8bdb788a6dc951ab7839eb962a1526993",
    "kernel/sulog/fd.h": "27e263a9a4369f41b10af69e6854d1f633cc68c24abd3d47b7c772d7e6edd7f1",
    "kernel/supercall/dispatch.c": "184d407c951fe8465816343a943f0990d15217fd54eac1c92f0306df80e2ac82",
    "kernel/supercall/internal.h": "6c7f9a9576bc25facacb4fa44a81fc142fcc0c47c3845265b03526fea14f2718",
    "kernel/supercall/supercall.h": "27ee3497a8fdbf117fe05aa56a764d84bcdea7bfc6a7dc68a3f4c8191f6ad9fa",
    "kernel/tools/code_generation/preinit_runner/preinit_runner.mk": "3461eaa72bd7ca96933fae3797b7f6e828c127ea042118dbc43d902361dd5c65",
    "kernel/tools/susfs_compat.mk": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e",
    "uapi/app_profile.h": "dffad173122bb7bb183a61b5c24269e3cb36e3d4f22598cd34c0130945bed615",
    "uapi/feature.h": "173db5f7255ea4d4718499c47136909211db18fffaf5a59ede2d8329c25dd109",
    "uapi/ksu.h": "0fd450a02d80ffd0ee0ae0294e6e6a12135ae0b67e67778ff994df7b83eddc77",
    "uapi/selinux.h": "4a881bdd7d849fc53ba93b50a5491930dc24dcb461e7b8ee7d15e540217b9e77",
    "uapi/sulog.h": "a84726fb3e103f134b0900a0c41ece3d6ce72f89ba97ad2fc4365729f7c64a9c",
    "uapi/supercall.h": "ca9b0db60a58ad8252d268f75b4283676e2fb95c5274d5b8f482ac74607e7d9d"
}


MODES = {name: ('120000' if name == 'kernel/include/uapi' else '100644') for name in HASHES}


def selected(source):
    return set(source['files']) == set(HASHES)


def validate(source):
    if (set(source) != {'identity', 'hashes', 'files', 'modes'}
            or source['modes'] != MODES
            or set(source['files']) != set(HASHES) or source['hashes'] != HASHES
            or any(hashlib.sha256(source['files'][n].encode()).hexdigest() != digest
                   for n, digest in HASHES.items())):
        raise ValueError('unsupported Android12 Baka source closure')
    return source


def check_modes(checkout, modes):
    import os
    import stat
    if modes != MODES:
        raise ValueError('unsupported Android12 Baka source modes')
    for name, mode in MODES.items():
        path = checkout / name
        info = path.lstat()
        valid = stat.S_ISLNK(info.st_mode) if mode == '120000' else (
            stat.S_ISREG(info.st_mode) and not info.st_mode & 0o111)
        if (not valid or any(p.is_symlink() for p in path.parents if checkout in p.parents)):
            raise ValueError('Android12 Baka source mode changed: ' + name)
        if mode == '120000' and hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest() != HASHES[name]:
            raise ValueError('Android12 Baka UAPI link changed')


def verify_local(checkout, source, *, integrated, family=None):
    """Reprove retained dependencies for phase/provenance readers as well."""
    import os
    try:
        from . import bakasu_source, selinux_hide_compat as hide, susfs_current_pair as priority
    except ImportError:
        import bakasu_source, selinux_hide_compat as hide, susfs_current_pair as priority
    validate(source)
    check_modes(checkout, source['modes'])
    if family == 'android15':
        # Select the exact A15 priority guard from the staged immutable pair.
        # This does not change Android12's independent source/pair selection.
        import json
        record_path = checkout.parent.parent / 'susfs-read-context.json'
        susfs_commit = None
        if record_path.exists() or record_path.is_symlink():
            if record_path.is_symlink():
                raise ValueError('Android15 read record must be regular')
            record = json.loads(record_path.read_text())
            susfs_commit = record.get('susfs_commit')
            if (record.get('kind') != 'android15-susfs-read-signature'
                    or record.get('kernelsu_commit') != source['identity']['commit']
                    or not priority.supported(susfs_commit, record.get('common_commit'),
                                              source['identity']['commit'], source=source)
                    or record.get('patch_sha256') != priority.patch_sha(susfs_commit)):
                raise ValueError('Android15 source pair record changed')
        for name in HASHES:
            if name in bakasu_source.SOURCE_PATHS:
                continue
            path = checkout / name
            raw = source['files'][name].encode()
            if name == 'kernel/include/uapi':
                valid = path.is_symlink() and os.fsencode(os.readlink(path)) == raw
            else:
                derived = hide.android15_native_dependency(name, raw)
                if name in priority.BAKA_HASHES:
                    derived = priority.adapt_baka(name, raw.decode(), source=source, susfs_commit=susfs_commit).encode()
                if susfs_commit == priority.CURRENT_SUSFS and name == 'kernel/Kconfig':
                    derived = priority.priority_config(raw)
                valid = path.read_bytes() in ((derived,) if integrated else (raw, derived))
            if not valid:
                raise ValueError('Android15 Baka dependency changed: ' + name)
        return
    # A staged read record selects the exact native guard/Kconfig form. Before
    # staging, snapshot/apply readers may see either reviewed integration stage.
    pair_record = checkout.parent.parent/'susfs-read-context.json'
    current_pair = None
    if pair_record.exists() or pair_record.is_symlink():
        import json
        try:
            from .android12_current_pair import NEW_PATCH_SHA, PATCH_SHA
        except ImportError:
            from android12_current_pair import NEW_PATCH_SHA, PATCH_SHA
        if pair_record.is_symlink():
            raise ValueError('Android12 read record must be regular')
        record = json.loads(pair_record.read_text())
        if (record.get('kind') != 'android12-susfs-read-signature'
                or record.get('kernelsu_commit') != source['identity']['commit']
                or record.get('patch_sha256') not in (PATCH_SHA, NEW_PATCH_SHA)):
            raise ValueError('Android12 source pair record changed')
        current_pair = record['patch_sha256'] == NEW_PATCH_SHA
        integrated = True
    for name in HASHES:
        if name in bakasu_source.SOURCE_PATHS:
            continue
        path = checkout / name
        raw = source['files'][name].encode()
        if name == 'kernel/include/uapi':
            valid = path.is_symlink() and os.fsencode(os.readlink(path)) == raw
        else:
            derived = hide.android15_native_dependency(name, raw)
            alternatives = (derived,)
            if name in priority.BAKA_HASHES and name != 'kernel/selinux/selinux.h':
                derived = priority.adapt_baka(name, raw.decode()).encode()
                modern = priority.adapt_baka(name, raw.decode(), android12_priority=True).encode()
                alternatives = (derived, modern) if current_pair is None else ((modern,) if current_pair else (derived,))
            if name == 'kernel/Kconfig':
                try:
                    from .android12_current_pair import priority_config
                except ImportError:
                    from android12_current_pair import priority_config
                modern = priority_config(raw)
                alternatives = (raw, modern) if current_pair is None else ((modern,) if current_pair else (raw,))
            valid = (not path.is_symlink() and path.is_file()
                     and path.read_bytes() in (alternatives if integrated else (raw, *alternatives)))
        if not valid:
            raise ValueError('Android12 Baka dependency changed: ' + name)
