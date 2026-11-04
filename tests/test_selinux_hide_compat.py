"""Pinned BakaSU SELinux identity/ABI; obsolete Next linkage adapters retired."""
import hashlib
import pathlib
import re
import tempfile
import unittest
from tests import _disk_scratch
from tools import selinux_hide_compat as tool

ROOT = pathlib.Path(__file__).resolve().parents[1]
RAW = (ROOT / 'tests/fixtures/bakasu-9097b1a1/kernel/feature/selinux_hide.c').read_bytes()


class SelinuxHideCompatibilityTests(unittest.TestCase):
    def test_exact_source_identity_mode_and_idempotence(self):
        self.assertEqual(hashlib.sha256(RAW).hexdigest(), tool.BAKASU_SHA256)
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'selinux_hide.c'
            path.write_bytes(RAW)
            path.chmod(0o640)
            for linkage in (False, True, True):
                self.assertEqual(tool.rewrite(path, linkage=linkage), 'upstream-fixed')
                self.assertEqual(path.read_bytes(), RAW)
                self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_exact_versioned_abi(self):
        text = RAW.decode()
        declaration = re.search(r'__maybe_static int security_context_to_sid_with_policy\(([^;]+)\);', text)
        self.assertIsNotNone(declaration)
        self.assertEqual(len(declaration[1].split(',')), 6)
        calls = re.findall(r'(?<!int )\bsecurity_context_to_sid_with_policy\(([^;{}]+)\);', text)
        self.assertEqual(len(calls), 4)
        self.assertTrue(all(len(call.split(',')) == 6 for call in calls))
        self.assertTrue(all('backup_sepolicy' in call and 'SECSID_NULL' in call for call in calls))
        self.assertIn('#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 6, 0)', text)
        self.assertIn('security_context_to_sid(&fake_state, buf, size, &sid, GFP_KERNEL)', text)

    def test_identity_abi_partial_and_non_utf8_tamper_rejected_without_writes(self):
        variants = [RAW + b'\n', RAW[:-1], b'\xff',
                    RAW.replace(b'u32 def_sid, gfp_t gfp_flags', b'u32 def_sid, void *gfp_flags'),
                    RAW.replace(b'backup_sepolicy, buf, size, &sid, SECSID_NULL, GFP_KERNEL', b'backup_sepolicy, buf, size, &sid'),
                    RAW.replace(b'KERNEL_VERSION(6, 6, 0)', b'KERNEL_VERSION(5, 10, 0)')]
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'selinux_hide.c'
            for raw in variants:
                path.write_bytes(raw)
                with self.subTest(digest=hashlib.sha256(raw).hexdigest()), self.assertRaises(tool.CompatibilityError):
                    tool.rewrite(path, linkage=True)
                self.assertEqual(path.read_bytes(), raw)

    def test_symlink_rejected_without_touching_referent(self):
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / 'target'
            target.write_bytes(RAW)
            link = target.with_name('link')
            link.symlink_to(target.name)
            with self.assertRaises(tool.CompatibilityError):
                tool.rewrite(link)
            self.assertEqual(target.read_bytes(), RAW)


class CandidateSelinuxTests(unittest.TestCase):
    def consumer(self):
        import json
        # Exact postimage fragments from the retained real Android12 SUSFS patch;
        # this is a source-shape test, not a full kernel compilation fixture.
        patch = json.loads((ROOT / 'tests/fixtures/susfs-82f08351-android12.patch.json').read_text())
        patch = patch.split('diff --git a/security/selinux/selinuxfs.c', 1)[1]
        return '\n'.join(line[1:] for line in patch.splitlines()
                         if line.startswith((' ', '+')) and not line.startswith('+++')) + '\n'

    def test_candidate_consumer_and_locking(self):
        from tests.bakasu_source_fixture import candidate_source
        source = candidate_source()
        consumer = self.consumer()
        upstream, result = tool.adapt_android12(consumer, source=source)
        self.assertNotIn('fake_state', result)
        self.assertTrue(upstream.startswith(source['files']['kernel/feature/selinux_hide.c']))
        self.assertEqual(upstream.count('int ksu_susfs_'), 6)
        self.assertEqual(tool.LEGACY_WRAPPERS.count('mutex_lock(&selinux_hide_mutex);'), 3)
        self.assertEqual(tool.LEGACY_WRAPPERS.count('mutex_unlock(&selinux_hide_mutex);'), 3)
        self.assertEqual(tool.LEGACY_WRAPPERS.count('int rc = -EAGAIN;'), 3)
        self.assertIn('sid, SECSID_NULL, flags, NULL, NULL)', upstream)
        self.assertIn('length = ksu_susfs_compute_av', result)
        self.assertIn('ksu_susfs_context_to_sid(scon, strlen(scon)', result)
        self.assertEqual(result.count('goto out;'), consumer.count('goto out;') + 1)
        self.assertEqual(tool._linkage_text(source['files']['kernel/feature/selinux_hide.c'], source=source)[0], 'upstream-fixed')
        for bad in (consumer + 'extern struct selinux_state fake_state;',
                    consumer.replace('security_context_to_sid(&fake_state, buf, size',
                                     'security_context_to_sid(&fake_state, buf, 0')):
            with self.assertRaises(tool.CompatibilityError): tool.adapt_android12(bad, source=source)


def android15_fixture(refresh818=False):
    import gzip
    import json
    data = json.loads(gzip.decompress((ROOT / 'tests/fixtures/susfs-c3e3d945/retained.json.gz').read_bytes()))
    data['susfs_commit'] = tool.A15_SUSFS
    data['common_commit'] = tool.A15_COMMON
    if refresh818:
        retained = json.loads(gzip.decompress((ROOT / 'tests/fixtures/susfs-4a4cb1be/retained.json.gz').read_bytes()))
        # Reuse reviewed common/patch bytes, never relabel the historical source.
        assert retained['source']['files'] == data['source']['files']
        context = retained['super_adapter']
        assert context['adapted_sha256'] == data['checks']['super_adapter']['adapted_sha256']
        assert context['original_sha256'] == hashlib.sha256(data['patch'].encode()).hexdigest()
        assert context['super_before_sha256'] == hashlib.sha256(data['base']['fs/super.c'].encode()).hexdigest()
        data.update({key: retained[key] for key in ('source', 'susfs_commit', 'common_commit')})
    return data


class Android15SelinuxTests(unittest.TestCase):
    refresh818 = False
    kernel_version = 394752
    wrappers = tool.A15_WRAPPERS
    adapt = staticmethod(tool.adapt_android15)
    producer = staticmethod(tool.android15_producer)
    consumers = tool.A15_CONSUMERS
    bounded_transition = 'security_bounded_transition(tsec->sid, sid)'

    def data(self):
        return android15_fixture(self.refresh818)

    def test_exact_consumer_permission_and_selection_preservation(self):
        data = self.data()
        before = {name: data['applied'][name] for name in self.consumers}
        producer, after = self.adapt(before, source=data['source'])
        self.assertEqual(producer, self.producer(data['source']))
        for name in before:
            # The original stock implementation and SUSFS dispatcher survive.
            for signature in (('static ssize_t sel_write_context', 'static ssize_t sel_write_access')
                              if name.endswith('selinuxfs.c') else ('static int selinux_setprocattr',)):
                start = before[name].index(signature + '(')
                if before[name][start:before[name].index('\n', start)].endswith(';'):
                    start = before[name].index(signature + '(', start + 1)
                original = before[name][start:before[name].index('\n}', start) + 2]
                self.assertIn(original, after[name])
            self.assertEqual(after[name].count('current_uid().val >= 10000'),
                             before[name].count('current_uid().val >= 10000'))
        hooks = after['security/selinux/hooks.c']
        for check in ('PROCESS__SETCURRENT', 'PROCESS__DYNTRANSITION', 'PROCESS__PTRACE',
                      self.bounded_transition, 'abort_creds(new)'):
            self.assertEqual(hooks.count(check), before['security/selinux/hooks.c'].count(check) + 1)
        self.assertIn('ksu_susfs_current_sid(value, size, &sid)', hooks)
        self.assertIn('rc = rc ?: orig_rc;', producer)
        self.assertIn('avd->seqno = 1;', producer)

    def test_exact_identity_duplicates_guards_and_signatures_rejected(self):
        import copy
        data = self.data()
        consumers = {name: data['applied'][name] for name in self.consumers}
        for name in consumers:
            for old, new in (('#ifdef CONFIG_KSU_SUSFS', '#ifndef CONFIG_KSU_SUSFS'),
                             ('size_t size', 'unsigned int size'), ('', '\n')):
                bad = dict(consumers)
                bad[name] = (bad[name] + bad[name] if not old else bad[name].replace(old, new, 1))
                with self.subTest(name=name, old=old), self.assertRaises(tool.CompatibilityError):
                    self.adapt(bad, source=data['source'])
        for name in tool.A15_HASHES:
            bad = copy.deepcopy(data['source'])
            bad['files'][name] += '\n'
            # Even a self-consistent mutated proof is not this recognized ABI.
            bad['hashes'][name] = hashlib.sha256(bad['files'][name].encode()).hexdigest()
            with self.assertRaises(tool.CompatibilityError): self.producer(bad)
        bad = copy.deepcopy(data['source']); bad['identity']['commit'] = 'a' * 40
        with self.assertRaises(tool.CompatibilityError): self.producer(bad)

    def test_actual_feature_guard_preprocessing(self):
        import subprocess
        data = self.data()
        producer, consumers = self.adapt(
            {name: data['applied'][name] for name in self.consumers}, source=data['source'])
        # Preprocess actual translation units, removing only unavailable includes.
        # This proves active definitions, not kernel compilation or linkage.
        def preprocess(text, enabled):
            text = re.sub(r'^\s*#\s*include[^\n]*', '', text, flags=re.M)
            command = ['cc', '-E', '-P', '-x', 'c', '-DIS_ENABLED(x)=0',
                       '-DKERNEL_VERSION(a,b,c)=((a)*65536+(b)*256+(c))',
                       '-DLINUX_VERSION_CODE=' + str(self.kernel_version), '-DKSU_COMPAT_USE_STATIC_KEY']
            if enabled:
                command += ['-DCONFIG_KSU_SUSFS', '-DKSU_COMPAT_HAS_SUSFS_FEATURE_SELINUX_HIDE']
            return subprocess.run(command + ['-'], input=text, text=True, capture_output=True, check=True).stdout
        active = preprocess(producer, True)
        for name in ('ksu_susfs_check_context', 'ksu_susfs_access', 'ksu_susfs_current_sid'):
            self.assertRegex(active, r'int ' + name + r'\([^;]+\)\s*\{')
            self.assertNotIn('int ' + name + '(', preprocess(producer, False))
        for name, raw in consumers.items():
            active = preprocess(raw, True)
            for symbol in (('my_write_context', 'my_write_access') if name.endswith('selinuxfs.c') else ('my_setprocattr',)):
                self.assertEqual(len(re.findall(r'static (?:ssize_t|int) ' + symbol + r'\([^;{}]+\)\s*\{', active)), 1)
                self.assertNotIn(symbol, preprocess(raw, False))

    def test_compiled_policy_helper_abi_and_lock_error_paths(self):
        import subprocess
        data = self.data()
        producer, consumers = self.adapt(
            {name: data['applied'][name] for name in self.consumers}, source=data['source'])
        declarations = '\n'.join(re.findall(r'^extern int ksu_susfs_[^;]+;',
                                           '\n'.join(consumers.values()), flags=re.M))
        # A userspace ABI/locking harness: real generated helper bodies and real
        # consumer declarations, modeled kernel policy primitives, not a kernel.
        header = r'''
#include <stdbool.h>
#include <stddef.h>
#include <string.h>
#include <errno.h>
#include <assert.h>
typedef unsigned int u32;
typedef unsigned short u16;
typedef unsigned int gfp_t;
struct av_decision { u32 allowed, auditallow, auditdeny, seqno, flags; };
struct selinux_policy { void *sidtab; };
struct state { int policy_mutex; struct selinux_policy *policy; };
extern struct state selinux_state;
extern struct selinux_policy *backup_sepolicy;
extern bool ksu_selinux_hide_running;
extern int selinux_hide_mutex, held, policy_rc, original_rc, conversions;
void mutex_lock(int *lock);
void mutex_unlock(int *lock);
#define rcu_access_pointer(p) (p)
#define GFP_KERNEL 0
#define SECSID_NULL 0
#define KERNEL_VERSION(a,b,c) ((a)*65536+(b)*256+(c))
#define LINUX_VERSION_CODE KERNEL_VERSION(6,6,0)
#define KSU_COMPAT_HAS_SUSFS_FEATURE_SELINUX_HIDE
'''
        header = header.replace('KERNEL_VERSION(6,6,0)', str(self.kernel_version))
        primitives = []
        for name in ('security_context_to_sid_with_policy', 'security_sid_to_context_with_policy',
                     'security_compute_av_user_with_policy'):
            match = re.search(r'__maybe_static (?:int|void) ' + name + r'\([^;{}]+\)', producer)
            self.assertIsNotNone(match)
            primitives.append(match[0].replace('__maybe_static ', ''))
        header += '\n' + ';\n'.join(primitives) + ';\n' + declarations + '\n'
        bodies = [r'''{
    assert(held == 2); assert(policy == backup_sepolicy); conversions++;
    if (policy_rc) return policy_rc;
    *sid = 19;
    if (orig_sid_p) *orig_sid_p = 23;
    if (orig_rc_p) *orig_rc_p = original_rc;
    return 0;
}''', r'''{
    assert(held == 2); assert(sid == 19); *scontext = "canon"; *scontext_len = 6; return 0;
}''', r'''{
    assert(held == 2); assert(ssid == 19 && tsid == 19); avd->seqno = 99;
}''']
        harness = r'''
struct selinux_policy policy = { (void *)1 };
struct selinux_policy *backup_sepolicy = &policy;
struct state selinux_state = { 0, &policy };
bool ksu_selinux_hide_running = true;
int selinux_hide_mutex, held, policy_rc, original_rc, conversions;
void mutex_lock(int *lock) {
    assert((held == 0 && lock == &selinux_state.policy_mutex) ||
           (held == 1 && lock == &selinux_hide_mutex)); held++;
}
void mutex_unlock(int *lock) {
    assert((held == 2 && lock == &selinux_hide_mutex) ||
           (held == 1 && lock == &selinux_state.policy_mutex)); held--;
}
int main(void) {
    char *canon = NULL; u32 len = 0, sid = 0; struct av_decision avd;
    assert(!ksu_susfs_check_context("a", 1, &canon, &len)); assert(len == 6 && !held);
    conversions = 0;
    assert(!ksu_susfs_access("a", "b", 2, &avd)); assert(conversions == 2 && avd.seqno == 1 && !held);
    assert(!ksu_susfs_current_sid("a", 1, &sid)); assert(sid == 23 && !held);
    original_rc = -EINVAL;
    assert(ksu_susfs_current_sid("a", 1, &sid) == -EINVAL && !held);
    policy_rc = -ENOMEM;
    assert(ksu_susfs_check_context("a", 1, &canon, &len) == -ENOMEM && !held);
    assert(ksu_susfs_access("a", "b", 2, &avd) == -ENOMEM && !held);
    assert(ksu_susfs_current_sid("a", 1, &sid) == -ENOMEM && !held);
    backup_sepolicy = NULL;
    assert(ksu_susfs_check_context("a", 1, &canon, &len) == -EAGAIN && !held);
    assert(ksu_susfs_access("a", "b", 2, &avd) == -EAGAIN && !held);
    assert(ksu_susfs_current_sid("a", 1, &sid) == -EAGAIN && !held);
    backup_sepolicy = &policy; ksu_selinux_hide_running = false;
    assert(ksu_susfs_current_sid("a", 1, &sid) == -EAGAIN && !held);
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / 'abi.h').write_text(header)
            (root / 'producer.c').write_text('#include "abi.h"\n' + self.wrappers)
            (root / 'consumer.c').write_text('#include "abi.h"\n' + '\n'.join(
                signature + body for signature, body in zip(primitives, bodies)) + harness)
            command = ['cc', '-std=gnu11', '-Wall', '-Werror', '-Wmissing-prototypes',
                       str(root / 'producer.c'), str(root / 'consumer.c'), '-o', str(root / 'abi')]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            subprocess.run([str(root / 'abi')], check=True, capture_output=True)
            if self.kernel_version == 330240:
                # A consumer must not link against a feature-disabled producer,
                # and an incompatible consumer declaration must fail compilation.
                for bad_header in (header.replace('#define KSU_COMPAT_HAS_SUSFS_FEATURE_SELINUX_HIDE', ''),
                                   header.replace('ksu_susfs_current_sid(const char *, u32, u32 *)',
                                                  'ksu_susfs_current_sid(const char *, u32)')):
                    self.assertNotEqual(bad_header, header)
                    (root / 'abi.h').write_text(bad_header)
                    rejected = subprocess.run(command, capture_output=True, text=True)
                    self.assertNotEqual(rejected.returncode, 0, rejected.stderr)
                (root / 'abi.h').write_text(header)



class Refresh818SelinuxTests(Android15SelinuxTests):
    refresh818 = True


def android12_fixture():
    import gzip
    import json
    return json.loads(gzip.decompress(
        (ROOT / 'tests/fixtures/susfs-f43926dc/retained.json.gz').read_bytes()))


class Run822SelinuxTests(Android15SelinuxTests):
    kernel_version = 330240  # 5.10.0
    wrappers = tool.A12_POLICY_WRAPPERS
    adapt = staticmethod(tool.adapt_android12_selected)
    producer = staticmethod(tool.android12_producer)
    consumers = tool.A12_CONSUMERS
    bounded_transition = 'security_bounded_transition(&selinux_state,\n\t\t\t\t\t\t\t    tsec->sid, sid)'

    def data(self):
        return android12_fixture()

    def test_complete_fixture_hashes_and_dispatch_semantics(self):
        from tools.susfs_patch_contract import isolated_apply
        data = self.data()
        self.assertEqual(hashlib.sha256(data['patch'].encode()).hexdigest(), tool.A12_PATCH_SHA)
        self.assertEqual(data['source']['hashes'], tool.A15_HASHES)
        self.assertEqual(data['source']['identity']['commit_count'] + 30700, 35235)
        for group in ('base', 'applied'):
            for name, raw in data[group].items():
                self.assertEqual(hashlib.sha256(raw.encode()).hexdigest(), data['hashes'][group][name])
        with tempfile.TemporaryDirectory() as directory:
            for name, raw in data['base'].items():
                path = pathlib.Path(directory) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(raw)
            isolated_apply(directory, data['patch'].encode(),
                           *('--include=' + name for name in data['base'])).check_returncode()
            for name, raw in data['applied'].items():
                self.assertEqual((pathlib.Path(directory) / name).read_text(), raw)
        before = {name: data['applied'][name] for name in self.consumers}
        producer, after = self.adapt(before, source=data['source'])
        self.assertEqual(tool.adapt_android12(before['security/selinux/selinuxfs.c'], source=data['source']),
                         (producer, after['security/selinux/selinuxfs.c']))
        for name, raw in before.items():
            # Preserve exact dispatcher bodies including fallback only for
            # unselected requests, and explicit 5.10 state permission arguments.
            for match in re.finditer(r'static (?:ssize_t|int) handle_[^;{}]+\{', raw):
                body = raw[match.start():raw.index('\n}', match.end()) + 2]
                self.assertIn(body, after[name])
            self.assertIn('avc_has_perm(&selinux_state,', after[name])
        self.assertEqual(self.wrappers, tool.A15_WRAPPERS.replace(
            'KERNEL_VERSION(6, 6, 0)', 'KERNEL_VERSION(5, 10, 0)', 1))
        self.assertNotIn('security_context_to_sid(&selinux_state', self.wrappers)

    def test_partial_mixed_legacy_unknown_and_disabled_abi_rejected(self):
        import copy
        data = self.data()
        consumers = {name: data['applied'][name] for name in self.consumers}
        for bad in ({}, {next(iter(consumers)): next(iter(consumers.values()))},
                    dict(consumers, unknown=''),
                    dict(consumers, **{'security/selinux/selinuxfs.c': CandidateSelinuxTests().consumer()})):
            with self.assertRaises(tool.CompatibilityError):
                self.adapt(bad, source=data['source'])
        for name in consumers:
            for replacement in (consumers[name][:-1], consumers[name] + '\n',
                                consumers[name].replace('CONFIG_KSU_SUSFS', 'CONFIG_DISABLED'),
                                consumers[name].replace('current_uid().val >= 10000', 'true')):
                bad = dict(consumers); bad[name] = replacement
                with self.assertRaises(tool.CompatibilityError): self.adapt(bad, source=data['source'])
        for name in ('kernel/feature/selinux_hide.c', 'kernel/tools/susfs_compat.mk', 'kernel/include/ksu.h'):
            bad = copy.deepcopy(data['source'])
            bad['files'][name] = bad['files'][name].replace('KSU_COMPAT_HAS_SUSFS_FEATURE_SELINUX_HIDE', 'DISABLED') + '\n'
            bad['hashes'][name] = hashlib.sha256(bad['files'][name].encode()).hexdigest()
            with self.assertRaises(tool.CompatibilityError): self.adapt(consumers, source=bad)


class Run823ExecLinkTests(unittest.TestCase):
    def test_source_derived_semantic_link_probe(self):
        import subprocess
        data = android12_fixture()
        inventory = data['exec_producer']
        self.assertEqual(hashlib.sha256(inventory['text'].encode()).hexdigest(), inventory['sha256'])
        self.assertIn('feature/sucompat.o', data['source']['files']['kernel/Kbuild'])
        self.assertIn('runtime/ksud_integration.o', data['source']['files']['kernel/Kbuild'])
        before = data['applied']['fs/exec.c']
        after = tool.android12_exec_consumer(before, source=data['source'])
        compiler = pathlib.Path('/home/public-builder/Downloads/GKI-toolchain-cache/zyc17/extracted-17.0.0-20230725/bin/clang')
        target = compiler.is_file()
        cc = [str(compiler), '--target=aarch64-linux-gnu', '-fuse-ld=lld', '-nostdlib', '-Wl,-e,main'] if target else ['cc']
        if target:
            self.assertEqual(hashlib.sha256(compiler.read_bytes()).hexdigest(),
                             '32d94bde42b9e477f2f52eccd02926ce7666fc8938ee3a595a7173b16cbc958a')
        def preprocess(raw, enabled):
            raw = re.sub(r'^\s*#\s*include[^\n]*', '', raw, flags=re.M)
            argv = [cc[0], '-E', '-P', '-x', 'c', '-DIS_ENABLED(x)=0',
                    '-DKERNEL_VERSION(a,b,c)=((a)*65536+(b)*256+(c))', '-DLINUX_VERSION_CODE=330240']
            if enabled: argv += ['-DCONFIG_KSU_SUSFS', '-DKSU_COMPAT_USE_STATIC_KEY']
            return subprocess.run(argv + ['-'], input=raw, text=True, capture_output=True,
                                  check=True, timeout=30).stdout
        producer = preprocess(inventory['text'], True)
        definitions = dict(re.findall(r'\bint (ksu_\w+)\(([^{};]+)\)\s*\{', producer))
        missing = {'ksu_setup_preinit_file', 'ksu_preinit_handle_post_execveat'}
        self.assertTrue(missing.isdisjoint(definitions))
        self.assertTrue(all(name not in data['source']['files']['kernel/runtime/ksud_integration.c'] for name in missing))
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for label, raw, enabled in [('before', before, True), ('after', after, True), ('disabled', after, False)]:
                active = preprocess(raw, enabled)
                declarations = dict(re.findall(r'extern int (ksu_\w+)\(([^;]+)\);', active))
                self.assertEqual(set(declarations) - set(definitions), missing if label == 'before' else set())
                # Semantic symbol/ABI link fixture, not a kernel build. Preserve
                # actual declarations/signatures; model producer bodies only.
                header = 'struct filename; struct user_arg_ptr;\n'
                consumer = header + '\n'.join('extern int '+n+'('+args+');' for n,args in declarations.items())
                consumer += '\n' + '\n'.join('int (*volatile ref_'+n+')('+args+') = '+n+';' for n,args in declarations.items())
                consumer += '\nint main(void) { return 0; }\n'
                stubs = header + '\n'.join('int '+n+'('+definitions[n]+') { return 0; }' for n in declarations if n in definitions)
                (root/'consumer.c').write_text(consumer); (root/'producer.c').write_text(stubs)
                result = subprocess.run(cc + ['-Werror', str(root/'consumer.c'), str(root/'producer.c'), '-o', str(root/label)],
                                        capture_output=True, text=True, timeout=30)
                if label == 'before':
                    self.assertNotEqual(result.returncode, 0)
                    for name in missing: self.assertIn(name, result.stderr)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
