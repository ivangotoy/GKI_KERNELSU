"""Current plan's exact objects; no old SUSFS fixture is an acceptance oracle."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import _disk_scratch
from tests.test_bakasu_current import current_data
from tests.test_bakasu_preinit_correction import image, run_exec_harness, function
from tools import bakasu_contract, bakasu_source, selinux_hide_compat as hide
from tools import susfs_current_pair as pair, susfs_read_context as read, susfs_source_context as context
from tools.susfs_patch_contract import isolated_apply

FIXTURE = Path(__file__).parent / 'fixtures/susfs-c51cd8aa-current-pair.json.gz'


def fixture(root, data=None):
    if data is None:
        data = json.loads(gzip.decompress(FIXTURE.read_bytes()))
    source = data['source']
    native = data.get('native') or current_data()
    commits = (data['susfs_commit'], data['common_commit'], data['bakasu_commit'])
    original_git = subprocess.check_output
    repositories = json.loads(os.environ['GKI_CURRENT_PAIR_OBJECTS']) if 'GKI_CURRENT_PAIR_OBJECTS' in os.environ else None
    def blob(repo, commit, name):
        if repositories:
            return original_git(['git', '-C', repositories[repo], 'show', commit + ':' + name])
        files = {'common': data['base'], 'BakaSU': {**source['files'], **native['dependencies'], **data['baka']},
                 'susfs4ksu': {context.PATCH_PATH: data['patch'],
                              **{'kernel_patches/' + k: v for k, v in data['susfs'].items()}}}[repo]
        return files[name].encode()
    # Current Git runs also compare every immutable input with the captured fixture.
    for repo, prefix, commit, files in (
        ('common', 'kernel/common', commits[1], data['base']),
        ('BakaSU', 'kernel/BakaSU', commits[2], {**source['files'], **native['dependencies'], **data['baka']}),
        ('susfs4ksu', 'susfs4ksu', commits[0], {context.PATCH_PATH: data['patch'],
                              **{'kernel_patches/' + k: v for k, v in data['susfs'].items()}})):
        for name, text in files.items():
            raw = blob(repo, commit, name)
            assert raw == text.encode(), (repo, name)
            path = root / prefix / name; path.parent.mkdir(parents=True, exist_ok=True)
            if repo == 'BakaSU' and native['dependency_modes'].get(name) == '120000':
                path.symlink_to(raw.decode())
            else:
                path.write_bytes(raw)
    candidate = bakasu_source.candidate(root/'kernel/BakaSU', source['identity'], source['hashes'], modes=source.get('modes'))
    assert candidate == source
    record = bakasu_source.apply(root/'kernel/BakaSU', source=source)
    (root/'bakasu-source.json').write_text(json.dumps(record))
    patch = blob('susfs4ksu', commits[0], context.PATCH_PATH)
    base = blob('common', commits[1], 'fs/super.c')
    adapted = context.adapt(patch, base, pair.patch_sha(commits[0]))
    isolated_apply(root/'kernel/common', adapted, '--check').check_returncode()
    isolated_apply(root/'kernel/common', adapted).check_returncode()
    (root/'susfs-source-context.patch').write_bytes(adapted)
    (root/'susfs-source-context.json').write_text(json.dumps(context.evidence(patch, base, adapted, pair.patch_sha(commits[0]))))
    for name, raw in data['susfs'].items():
        path = root/'kernel/common'/name;path.parent.mkdir(parents=True, exist_ok=True);path.write_text(raw)
    def git(command, **kwargs):
        if command[0] != 'git': return original_git(command, **kwargs)
        repo = Path(command[2]).name
        commit = dict(zip(('susfs4ksu', 'common', 'BakaSU'), commits))[repo]
        if command[3:] == ['rev-parse', 'HEAD']: return commit.encode()
        if command[3] == 'show':
            revision, name = command[4].split(':', 1)
            if revision != commit: raise ValueError('wrong immutable source revision')
            return blob(repo, commit, name)
        if command[3] == 'ls-tree':
            if repositories: return original_git(['git', '-C', repositories[repo], *command[3:]], **kwargs)
            name = command[-1]; raw = blob(repo, commit, name)
            oid = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
            return f'{native["dependency_modes"][name]} blob {oid}\t{name}\n'.encode()
        raise AssertionError(command)
    return source, commits, git


class CurrentPairTests(unittest.TestCase):
    fixture = staticmethod(fixture)

    def test_full_patch_current_objects_integration_and_downstream_reproof(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = fixture(root)
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                record = read.integrate(root, *commits, source=source, family='android15')
                self.assertEqual(len(record['selinux']), 13)
                self.assertEqual(read.integrate(root, *commits, source=source, family='android15'), record)
                self.assertEqual(read.verify(root, *commits, source=source, family='android15'), record)
                for family in ('android15', None):
                    self.assertEqual(bakasu_contract.load_source_evidence(root, source=source, family=family),
                                     json.loads((root/'bakasu-source.json').read_text()))
                context.load_evidence(root, *commits[:2])
                # Match the subsequent production build-identity append exactly.
                path = root/'kernel/common/fs/susfs.c'
                path.write_text(path.read_text() + pair.IDENTITY_MARKER)
                self.assertEqual(read.verify(root, *commits, source=source, family='android15'), record)
            consumer = (root/'kernel/common/fs/exec.c').read_text()
            producer = (root/'kernel/BakaSU/kernel/preinit/preinit.c').read_text()
            self.assertEqual(run_exec_harness(root, consumer, producer).returncode, 0)
            observer = (root/'kernel/BakaSU/kernel/manager/throne_tracker.c').read_text()
            dispatch = (root/'kernel/BakaSU/kernel/supercall/dispatch.c').read_text()
            self.assertIn('susfs_parse_priority_app_strings();', observer)
            self.assertIn('susfs_set_priority_uid_filter(arg);', dispatch)
            for name in ('block/ioprio.c', 'kernel/sys.c'):
                self.assertIn('susfs_is_priority_uid_filtered(uid.val)', (root/'kernel/common'/name).read_text())

    def test_actual_priority_worker_setter_interleavings(self):
        data = self.priority_data() if hasattr(self, 'priority_data') else json.loads(gzip.decompress(FIXTURE.read_bytes()))
        raw = data['susfs']['fs/susfs.c']
        adapted = pair.adapt_priority(raw, susfs_commit=data['susfs_commit'])
        # Execute the actual adapted setter, worker, request and state declarations.
        state = adapted[adapted.index('struct susfs_priority_uid_filter_bitmap {'):adapted.index('/*\n * Checks whether')]
        code = state + function(adapted, 'void susfs_set_priority_uid_filter(')
        code += adapted[adapted.index('static void susfs_priority_app_strings_worker('):adapted.index('/*\n * Lockless lookup')]
        harness = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
typedef uint64_t u64;
#define __user
#define __rcu
#define GFP_KERNEL 0
#define __GFP_ZERO 0
#define SUSFS_PRIORITY_UID_FILTER_BITMAP_LEN 1
#define SUSFS_LOGI(...) ((void)0)
#define SUSFS_LOGE(...) ((void)0)
struct rcu_head { int unused; };
struct cred { int unused; } cred;
struct st_susfs_priority_uid_filter { char app_strings[64]; int err; };
static int locked, creds, fail_alloc, fail_cred, fail_parse;
static void synchronize_rcu(void) { assert(!locked); }
static int action, uid_version = 1, parses, retired_count, freed_count;
static void *retired[64];
static void *allocate(size_t n) { if (fail_alloc) { fail_alloc--; return NULL; } return calloc(1,n); }
#define kvmalloc(n,f) allocate(n)
#define kzalloc(n,f) allocate(n)
#define kvfree(p) free(p)
#define kfree(p) free(p)
#define DEFINE_MUTEX(n) int n
#define mutex_lock(p) do { assert(!locked); locked = 1; } while (0)
#define mutex_unlock(p) do { assert(locked); locked = 0; } while (0)
#define lockdep_is_held(p) locked
#define rcu_dereference_protected(p,c) (assert(c), (p))
#define rcu_assign_pointer(p,v) do { assert(locked); (p) = (v); } while (0)
#define kfree_rcu(p,r) do { if (p) retired[retired_count++] = (p); } while (0)
static int copy_from_user(void *a, void *b, size_t n) { memcpy(a,b,n); return 0; }
static int copy_to_user(void *a, void *b, size_t n) { memcpy(a,b,n); return 0; }
static struct cred *susfs_switch_to_ksu_domain(void) {
 if (fail_cred) { fail_cred--; return NULL; } creds++; return &cred;
}
static void susfs_restore_creds(struct cred *c) { assert(c == &cred && creds); creds--; }
struct work_struct { void (*fn)(struct work_struct *); bool pending, running; };
#define DECLARE_WORK(n,f) struct work_struct n = { .fn = f }
static bool schedule_work(struct work_struct *w) { bool old = w->pending; w->pending = true; return !old; }
static void run_one(struct work_struct *w) {
 assert(w->pending && !w->running); w->pending = false; w->running = true;
 w->fn(w); w->running = false; assert(!locked && !creds);
}
void susfs_set_priority_uid_filter(void **);
void susfs_parse_priority_app_strings(void);
static void set_filter(const char *name) {
 struct st_susfs_priority_uid_filter info = {0}; strcpy(info.app_strings,name);
 void *arg = &info; susfs_set_priority_uid_filter(&arg); assert(!info.err);
}
static int susfs_parse_priority_app_names(char *s, unsigned long *bits, bool skip) {
 assert(!locked && creds); parses++;
 *bits = (s[0] == 'A' ? 100 : 200) + uid_version;
 if (skip && action) {
  int a = action; action = 0;
  if (a == 1) set_filter("B");
  else { uid_version++; susfs_parse_priority_app_strings(); susfs_parse_priority_app_strings(); }
 }
 return fail_parse ? -EINVAL : 0;
}
''' + code + r'''
int main(void) {
 set_filter("A");
 void *reader = priority_uid_filter_bitmap;
 susfs_parse_priority_app_strings(); action = 1;
 run_one(&susfs_priority_app_strings_work);
 assert(!strcmp(susfs_priority_app_strings,"B"));
 assert(priority_uid_filter_bitmap->bits[0] == 201); /* stale A cannot publish */
 assert(retired_count == 1 && retired[0] == reader && !freed_count);
 assert(((struct susfs_priority_uid_filter_bitmap *)reader)->bits[0] == 101);
 susfs_parse_priority_app_strings(); action = 2;
 run_one(&susfs_priority_app_strings_work);
 assert(susfs_priority_app_strings_work.pending); /* request during resolution retained */
 assert(priority_uid_filter_bitmap->bits[0] == 201);
 run_one(&susfs_priority_app_strings_work);
 assert(priority_uid_filter_bitmap->bits[0] == 202);
 assert(!susfs_priority_app_strings_work.pending);
 /* A request at the completion boundary also queues a fresh invocation. */
 susfs_parse_priority_app_strings(); run_one(&susfs_priority_app_strings_work);
 for (int failure = 0; failure < 3; failure++) {
  void *before = priority_uid_filter_bitmap;
  fail_alloc = failure == 0; fail_cred = failure == 1; fail_parse = failure == 2;
  susfs_parse_priority_app_strings(); run_one(&susfs_priority_app_strings_work);
  assert(priority_uid_filter_bitmap == before && !susfs_priority_app_strings_work.pending);
  fail_parse = 0;
 }
 /* Simulate the RCU grace period only after the reader has finished. */
 for (int i = 0; i < retired_count; i++) { free(retired[i]); freed_count++; }
 free(priority_uid_filter_bitmap); free(susfs_priority_app_strings);
 assert(parses >= 6 && freed_count == retired_count); return 0;
}
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); path = root/'worker.c'; path.write_text(harness)
            argv = ['/usr/bin/cc', '-std=gnu11', '-Werror=implicit-function-declaration',
                    str(path), '-o', str(root/'worker')]
            result = subprocess.run(argv, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([str(root/'worker')], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_active_66_package_route_and_dispatch_execute(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = self.fixture(root)
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                read.integrate(root, *commits, source=source, family='android15')
            rename = function((root/'kernel/BakaSU/kernel/manager/throne_tracker.c').read_text(),
                              'void ksu_handle_rename(')
            dispatch = function((root/'kernel/BakaSU/kernel/supercall/dispatch.c').read_text(),
                                'int ksu_handle_susfs_cmd(')
            header = (root/'kernel/common/include/linux/susfs.h').read_text()
            # Use the actual producer declarations and command IDs in the probe.
            names = ('susfs_parse_priority_app_strings', 'susfs_set_priority_uid_filter',
                     'susfs_set_avc_log_spoofing', 'susfs_get_enabled_features', 'susfs_show_variant', 'susfs_show_version')
            declarations = '\n'.join(line for line in header.splitlines()
                                     if any(line.startswith('void ' + name + '(') for name in names))
            definitions = '\n'.join(line for line in (root/'kernel/common/include/linux/susfs_def.h').read_text().splitlines()
                                    if line.startswith('#define CMD_SUSFS_'))
            harness = r'''#include <assert.h>
#include <string.h>
#define __user
#define IS_ERR(x) 0
#define pr_err(...) ((void)0)
#define pr_info(...) ((void)0)
#define TRACK_THRONE_FROM_RENAMEAT 1
#define TRACK_THRONE_FORCE_SYNCHRONOUS 2
struct dentry { char *d_iname; };
struct task { int mm; } task = {1}, *current = &task;
static int uid = 1000, refreshed, tracked, dispatched;
static int current_uid(void) { return uid; }
static int ksu_get_uid_t(int value) { return value; }
static char *dentry_path_raw(struct dentry *d, char *buf, int size) { return "/data/system/packages.list"; }
static void track_throne(int flags) { assert(flags == 3); tracked++; }
''' + declarations + '\n' + definitions + '\n' + r'''
void susfs_parse_priority_app_strings(void) { refreshed++; }
void susfs_set_priority_uid_filter(void **arg) { assert(*arg == &task); dispatched++; }
void susfs_set_avc_log_spoofing(void **arg) { assert(0); }
void susfs_get_enabled_features(void **arg) { assert(0); }
void susfs_show_variant(void **arg) { assert(0); }
void susfs_show_version(void **arg) { assert(0); }
''' + rename + dispatch + r'''
int main(void) {
 struct dentry old = {"packages.list.tmp"}, good = {"packages.list"}, other = {"other"};
 ksu_handle_rename(&old, &other); assert(!refreshed && !tracked);
 uid = 10001; ksu_handle_rename(&old, &good); assert(!refreshed && !tracked);
 uid = 1000; task.mm = 0; ksu_handle_rename(&old, &good); assert(!refreshed && !tracked);
 task.mm = 1; ksu_handle_rename(&old, &good);
 assert(tracked == 1);
#if defined(CONFIG_KSU_SUSFS_PRIORITY_UID_FILTER) || (defined(CONFIG_KSU_SUSFS) && !defined(CURRENT_PRIORITY_GUARD))
 assert(refreshed == 1);
#else
 assert(refreshed == 0);
#endif
 void *arg = &task; ksu_handle_susfs_cmd(CMD_SUSFS_SET_PRIORITY_UID_FILTER, &arg);
#if defined(CONFIG_KSU_SUSFS_PRIORITY_UID_FILTER) || !defined(CURRENT_PRIORITY_GUARD)
 assert(dispatched == 1);
#else
 assert(dispatched == 0);
#endif
 return 0;
}
'''
            path = root/'priority-probe.c';path.write_text(harness)
            for enabled in ((None, False, True) if commits[0] == pair.CURRENT_SUSFS else (False, True)):
                command = ['/usr/bin/cc', '-std=gnu11', '-Werror=implicit-function-declaration']
                if commits[0] == pair.CURRENT_SUSFS:
                    command += ['-DCURRENT_PRIORITY_GUARD']
                    if enabled is not None: command += ['-DCONFIG_KSU_SUSFS']
                    if enabled: command += ['-DCONFIG_KSU_SUSFS_PRIORITY_UID_FILTER']
                elif enabled: command += ['-DCONFIG_KSU_SUSFS']
                result = subprocess.run(command + [str(path), '-o', str(root/'priority-probe')], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                subprocess.run([str(root/'priority-probe')], check=True, capture_output=True)

    def test_new_dependencies_mutations_reject_atomically_and_after_integration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = self.fixture(root)
            paths = [root/'kernel/BakaSU'/n for n in pair.BAKA_HASHES]
            paths += [root/prefix/n for prefix in ('kernel/common', 'susfs4ksu/kernel_patches') for n in pair.SUSFS_HASHES]
            paths += [root/'susfs4ksu'/context.PATCH_PATH]
            paths += [root/'kernel/common'/n for n in pair.PRIORITY_CONSUMERS]
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                for path in paths:
                    raw = path.read_bytes();path.write_bytes(raw + b'/* incompatible */')
                    before = image(root)
                    with self.subTest(path=path), self.assertRaises((ValueError, hide.CompatibilityError)):
                        read.integrate(root, *commits, source=source, family='android15')
                    self.assertEqual(image(root), before)
                    path.write_bytes(raw)
                read.integrate(root, *commits, source=source, family='android15')
                for path in paths:
                    raw = path.read_bytes();path.write_bytes(raw + b'/* incompatible */')
                    with self.subTest(path=path), self.assertRaises((ValueError, hide.CompatibilityError)):
                        read.verify(root, *commits, source=source, family='android15')
                    for family in ('android15', None):
                        with self.subTest(reader='source-evidence', family=family, path=path), self.assertRaises((ValueError, hide.CompatibilityError)):
                            bakasu_contract.load_source_evidence(root, source=source, family=family)
                    path.write_bytes(raw)

    def test_priority_hooks_cannot_be_absent_before_or_after_integration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = self.fixture(root)
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                for integrated in (False, True):
                    if integrated:
                        read.integrate(root, *commits, source=source, family='android15')
                    for name in pair.PRIORITY_CONSUMERS:
                        path = root/'kernel/common'/name; raw = path.read_bytes()
                        for missing in (False, True):
                            if missing:
                                path.unlink()
                            else:
                                path.write_bytes(raw.replace(b'susfs_is_priority_uid_filtered(uid.val)', b'false'))
                            before = image(root)
                            with self.subTest(name=name, missing=missing, integrated=integrated):
                                with self.assertRaises((ValueError, hide.CompatibilityError)):
                                    read.integrate(root, *commits, source=source, family='android15')
                                self.assertEqual(image(root), before)
                                if integrated:
                                    for family in ('android15', None):
                                        with self.assertRaises((ValueError, hide.CompatibilityError)):
                                            bakasu_contract.load_source_evidence(root, source=source, family=family)
                            path.write_bytes(raw)

    def test_new_consumer_requires_exact_pair_and_full_bytes(self):
        from tools.susfs_patch_contract import scratch_directory
        with tempfile.TemporaryDirectory(dir=scratch_directory()) as directory:
            root = Path(directory); source, commits, git = self.fixture(root)
            consumers = {n: (root/'kernel/common'/n).read_text() for n in pair.CONSUMERS}
            hide.adapt_android15(consumers, source=source, susfs_commit=commits[0])
            for name in consumers:
                bad = dict(consumers);bad[name] += '/* incompatible */'
                with self.subTest(name=name), self.assertRaises((ValueError, hide.CompatibilityError)):
                    hide.adapt_android15(bad, source=source, susfs_commit=commits[0])
            with self.assertRaises((ValueError, hide.CompatibilityError)):
                hide.adapt_android15(consumers, source=source)  # Historical oracle stays strict.
            bad = json.loads(json.dumps(source));bad['identity']['commit'] = hide.A15_BAKA
            with self.assertRaises((ValueError, hide.CompatibilityError)):
                hide.adapt_android15(consumers, source=bad, susfs_commit=commits[0])


def current_android15_data():
    """Authentic c7f670f5/8454d10d bytes, with retained expanded Baka closure."""
    from tests.test_android15_bakasu_expanded import data as expanded
    data = expanded()
    selected = json.loads(gzip.decompress(FIXTURE.read_bytes()))['android15_c7f670f5']
    for repo, files in (('common', selected['base']), ('susfs', {
            context.PATCH_PATH: selected['patch'],
            **{'kernel_patches/' + n: t for n, t in selected['susfs'].items()}})):
        assert set(files) == set(selected['objects'][repo])
        for name, text in files.items():
            raw = text.encode()
            evidence = selected['objects'][repo][name]
            assert evidence == dict(mode='100644', sha256=hashlib.sha256(raw).hexdigest(),
                blob=hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()), name
    data.update({n: selected[n] for n in ('susfs_commit', 'common_commit', 'patch', 'base', 'susfs')})
    return data


class CurrentAndroid15TupleTests(unittest.TestCase):
    fixture = staticmethod(lambda root: fixture(root, current_android15_data()))
    priority_data = staticmethod(current_android15_data)
    test_worker_interleavings = CurrentPairTests.test_actual_priority_worker_setter_interleavings
    test_guarded_rename_and_dispatch = CurrentPairTests.test_active_66_package_route_and_dispatch_execute
    test_dependencies_reject_atomically = CurrentPairTests.test_new_dependencies_mutations_reject_atomically_and_after_integration
    test_priority_hooks_required = CurrentPairTests.test_priority_hooks_cannot_be_absent_before_or_after_integration
    def test_exact_consumer_bytes_and_expanded_source_required(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = self.fixture(root)
            consumers = {n: (root/'kernel/common'/n).read_text() for n in pair.CONSUMERS}
            hide.adapt_android15(consumers, source=source, susfs_commit=commits[0])
            for name in consumers:
                changed = dict(consumers); changed[name] += '/* changed */'
                with self.subTest(name=name), self.assertRaises((ValueError, hide.CompatibilityError)):
                    hide.adapt_android15(changed, source=source, susfs_commit=commits[0])
            from tests.test_android15_run830_integration import data as old_data
            with self.assertRaises((ValueError, hide.CompatibilityError)):
                hide.adapt_android15(consumers, source=old_data()['source'], susfs_commit=commits[0])

    def test_actual_tuple_and_every_reader(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, commits, git = self.fixture(root)
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                record = read.integrate(root, *commits, source=source, family='android15')
                self.assertEqual(read.verify(root, *commits, source=source, family='android15'), record)
                self.assertEqual(read.integrate(root, *commits, source=source, family='android15'), record)
                for family in ('android15', None):
                    bakasu_contract.load_source_evidence(root, source=source, family=family)
                context.load_evidence(root, *commits[:2])
                for name in pair.CURRENT_AUXILIARY:
                    self.assertEqual(record['selinux']['kernel/common/' + name]['after_sha256'],
                                     pair.CURRENT_AUXILIARY[name])
                worker = root/'kernel/common/fs/susfs.c'
                self.assertIn('O_RDONLY | O_NOATIME', worker.read_text())
                self.assertIn('generation != susfs_priority_app_strings_generation', worker.read_text())
                worker.write_text(worker.read_text() + pair.IDENTITY_MARKER)
                self.assertEqual(read.verify(root, *commits, source=source, family='android15'), record)
                for name in ('kernel/manager/throne_tracker.c', 'kernel/supercall/dispatch.c', 'kernel/Kconfig'):
                    self.assertIn('CONFIG_KSU_SUSFS_PRIORITY_UID_FILTER' if name.endswith('.c')
                                  else 'config KSU_SUSFS_PRIORITY_UID_FILTER',
                                  (root/'kernel/BakaSU'/name).read_text())
            consumer = (root/'kernel/common/fs/exec.c').read_text()
            producer = (root/'kernel/BakaSU/kernel/preinit/preinit.c').read_text()
            self.assertEqual(run_exec_harness(root, consumer, producer).returncode, 0)

    def test_policy_auxiliaries_reproved_and_mixed_sources_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = self.fixture(root)
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                for integrated in (False, True):
                    if integrated:
                        read.integrate(root, *commits, source=source, family='android15')
                    for name in pair.CURRENT_AUXILIARY:
                        path = root/'kernel/common'/name; raw = path.read_bytes()
                        path.write_bytes(raw + b'/* tamper */'); before = image(root)
                        with self.subTest(name=name, integrated=integrated), self.assertRaises((ValueError, hide.CompatibilityError)):
                            read.integrate(root, *commits, source=source, family='android15')
                        self.assertEqual(image(root), before); path.write_bytes(raw)
            for s, c in ((pair.CURRENT_SUSFS, pair.REFRESH_COMMON),
                         (pair.REFRESH_SUSFS, pair.CURRENT_COMMON)):
                with mock.patch.object(subprocess, 'check_output') as transport:
                    with self.assertRaises(hide.CompatibilityError):
                        hide.integrate_android15(root, s, c, source)
                    transport.assert_not_called()
            self.assertFalse(pair.supported(pair.CURRENT_SUSFS, pair.CURRENT_COMMON, pair.BAKA))

    def test_exact_retained_plan_apply_emitter_freeze_and_handoff_fixture(self):
        """No real calibration: isolated fixture, fixed remote observations only."""
        import shutil
        from tools import refresh_android15_6_6_components as refresh
        from tools import refresh_source_contract, bakasu_workflow, bakasu_baseline
        from tools import gki_6_6_contract as gki
        captured = json.loads(gzip.decompress(FIXTURE.read_bytes()))['android15_c7f670f5']
        plan = captured['nonpublishable_fixture_plan']
        self.assertEqual(plan['root_selection']['source'], current_android15_data()['source'])
        with tempfile.TemporaryDirectory(prefix='NONPUBLISHABLE-a15-tuple-') as directory:
            root = Path(directory)
            (root/'NONPUBLISHABLE').write_text('Synthetic compiled evidence; no kernel build or live freshness proof.\n')
            for name, text in captured['baseline'].items():
                path = root/name; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)
            cfg = root/bakasu_workflow.PROFILE
            report = root/bakasu_workflow.PLAN
            plan_path = root/'fixture-plan.json'; plan_path.write_text(json.dumps(plan, indent=2, sort_keys=True) + '\n')
            pair_contract = json.loads((root/'.github/config/nomount.json').read_text())
            from tests.nomount_fixture import bind_module_cache
            bind_module_cache(self, root)
            # Network transport is explicitly offline. Source bytes and all
            # producer, consumer, calibration and handoff validators remain real.
            def root_proof(workspace, audit_root=None, *, selection=None, applied=False):
                self.assertEqual(selection, plan['root_selection'])
                self.assertEqual(json.loads((workspace/bakasu_workflow.PROFILE).read_text())['dependencies']['bakasu'],
                                 selection['component']['new' if applied else 'old'])
                return selection['transformation']
            def droid_proof(value):
                self.assertEqual(value['droidspaces_source_contract'], plan['droidspaces_source_contract'])
            with mock.patch.object(refresh, 'NOMOUNT_CONTRACT', root/'.github/config/nomount.json'), \
                    mock.patch.object(refresh, 'reprove_root_source', side_effect=root_proof), \
                    mock.patch.object(refresh.refresh_source_contract, 'reprove_droidspaces', side_effect=droid_proof), \
                    mock.patch.object(refresh.nomount_refresh, 'reprove_snapshot'):
                self.assertTrue(refresh.apply_plan(cfg, report, plan))
                bind_module_cache(self, root)
                pending = json.loads(cfg.read_text())
                self.assertEqual(pending['selected_head_commit'], pair.CURRENT_COMMON)
                self.assertEqual(pending['dependencies']['susfs'], pair.CURRENT_SUSFS)
                self.assertEqual(pending['build_profile']['lto_mode'],
                                 json.loads(captured['baseline'][bakasu_workflow.PROFILE])['build_profile']['lto_mode'])
                bakasu_baseline.validate_record(root, 'android15-6.6', allow_pending=True)
                with self.assertRaisesRegex(ValueError, 'pending'):
                    bakasu_baseline.validate_record(root, 'android15-6.6', allow_pending=False)
                sources = root/'sources'
                selected, commits, git = self.fixture(sources)
                with mock.patch.object(subprocess, 'check_output', side_effect=git):
                    integrated = read.integrate(sources, *commits, source=selected, family='android15')
                    self.assertEqual(read.verify(sources, *commits, source=selected, family='android15'), integrated)
                inventory = root/'SYNTHETIC-inventory.json'
                inventory.write_text(json.dumps(dict(config_sha256='e'*64, build_identity=
                    gki.observed_build_identity(pending, pending['build_identity']['kernel_release'],
                                               gki.wild_build_epoch(pending), 'a'*40))))
                payload = root/'SYNTHETIC-Image'; payload.write_bytes(b'NOT A KERNEL: synthetic fixture only')
                result = root/'SYNTHETIC-calibration.json'
                (sources/'bakasu-pin-integrity.json').write_text(json.dumps(dict(schema_version=1,
                    policy='frozen-immutable-pins', identity=plan['kernelsu'],
                    phases=['pre_build', 'post_compile', 'pre_package'])))
                digest = refresh.sha256_bytes(plan_path.read_bytes())
                def transport(command, **kwargs):
                    if command == ['git', '-C', str(root), 'rev-parse', 'HEAD']:
                        return 'a'*40
                    return git(command, **kwargs)
                with mock.patch.dict(os.environ, GKI_REFRESH_PLAN_FILE=str(plan_path),
                                     GKI_REFRESH_PLAN_SHA256=digest, GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1'), \
                        mock.patch.object(subprocess, 'check_output', side_effect=transport):
                    bakasu_workflow.emit(root, sources, inventory, payload, result)
                approval = report.with_name('android15-6.6-component-refresh-approval.json')
                original = result.read_bytes(); before = cfg.read_bytes(), approval.read_bytes()
                bad = json.loads(original); bad['bakasu_source'] = {}
                result.write_text(json.dumps(bad))
                with self.assertRaises(refresh.RefreshError):
                    refresh.freeze_calibration(cfg, result, plan_path, approval, 'a'*40, '123', '1', 'fixture', digest)
                self.assertEqual((cfg.read_bytes(), approval.read_bytes()), before)
                result.write_bytes(original)
                refresh.freeze_calibration(cfg, result, plan_path, approval, 'a'*40, '123', '1', 'fixture', digest)
                frozen = json.loads(cfg.read_text())
                refresh.validate_plan(plan, frozen, applied=True)
                bakasu_workflow.bound_plan(root, frozen, plan['base_repository_commit'], digest, True)
                bakasu_baseline.validate_record(root, 'android15-6.6', allow_pending=False)

    def test_packages_list_resolver_executes_actual_selected_body(self):
        raw = current_android15_data()['susfs']['fs/susfs.c']
        code = function(raw, 'static bool susfs_is_valid_app_name(')
        code += function(raw, 'static int susfs_resolve_priority_app_uid(')
        harness = r'''#define _GNU_SOURCE
#include <assert.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <sys/types.h>
#include <stdint.h>
#define SUSFS_PRIORITY_UID_FILTER_MIN_UID 10000
#define SUSFS_PRIORITY_UID_FILTER_MAX_UID 19999
#define SUSFS_LOGE(...) ((void)0)
#define IS_ERR(p) ((intptr_t)(p) < 0)
#define PTR_ERR(p) ((int)(intptr_t)(p))
struct file { int unused; } file;
static const char *contents;
static int opened, closed, fail_open, fail_alloc, short_read;
static struct file *filp_open(const char *path, int flags, int mode) {
 assert(!strcmp(path,"/data/system/packages.list"));
 assert(flags == (O_RDONLY | O_NOATIME));
 if (fail_open) return (void *)(intptr_t)-EACCES;
 opened++; return &file;
}
static struct file *file_inode(struct file *f) { assert(f == &file); return f; }
static size_t i_size_read(struct file *f) { return strlen(contents); }
static void filp_close(struct file *f, void *ignored) { assert(f == &file); closed++; }
static void *vmalloc(size_t n) { return fail_alloc ? NULL : malloc(n); }
static void vfree(void *p) { free(p); }
static int kernel_read(struct file *f, char *buf, size_t n, loff_t *pos) {
 assert(f == &file && !*pos); memcpy(buf, contents, n); return n-short_read;
}
static int kstrtoul(const char *s, int base, unsigned long *v) {
 char *end; errno=0; *v=strtoul(s,&end,base); return errno || *end ? -EINVAL : 0;
}
''' + code + r'''
int main(void) {
 uid_t uid = 0;
 contents="com.other 10002 10002 x\ncom.target 110001 10001 x\n";
 assert(!susfs_resolve_priority_app_uid("com.target", &uid) && uid == 10001);
 assert(susfs_resolve_priority_app_uid("missing", &uid) == -ENOENT);
 int count=opened;
 assert(susfs_resolve_priority_app_uid("../bad", &uid) == -EINVAL && opened==count);
 assert(susfs_resolve_priority_app_uid(NULL, &uid) == -EINVAL);
 assert(susfs_resolve_priority_app_uid("com.target", NULL) == -EINVAL);
 contents="com.target invalid 0\n";
 assert(susfs_resolve_priority_app_uid("com.target", &uid) == -EINVAL);
 contents="com.target 9999 0\n";
 assert(susfs_resolve_priority_app_uid("com.target", &uid) == -EINVAL);
 contents="";
 assert(susfs_resolve_priority_app_uid("com.target", &uid) == -EFBIG);
 contents="com.target 10001 0\n";
 fail_alloc=1; assert(susfs_resolve_priority_app_uid("com.target", &uid) == -ENOMEM); fail_alloc=0;
 short_read=1; assert(susfs_resolve_priority_app_uid("com.target", &uid) == -EIO); short_read=0;
 fail_open=1; assert(susfs_resolve_priority_app_uid("com.target", &uid) == -EACCES);
 assert(opened==closed); return 0;
}
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); path = root/'resolver.c'; path.write_text(harness)
            built = subprocess.run(['/usr/bin/cc', '-std=gnu11', '-Werror=implicit-function-declaration',
                                    str(path), '-o', str(root/'resolver')], capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr)
            result = subprocess.run([str(root/'resolver')], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
