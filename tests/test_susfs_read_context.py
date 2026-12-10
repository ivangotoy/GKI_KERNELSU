"""Real run663 caller/header/definition regression; never invokes a compiler."""
import difflib
import gzip
import hashlib
import importlib.util
import json
import pathlib
import re
import subprocess
import tempfile
import unittest
from unittest import mock
from tests import _disk_scratch
from tools.susfs_patch_contract import isolated_apply

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA = json.loads(gzip.decompress((ROOT / 'tests/fixtures/android12-run663-read.json.gz').read_bytes()))
# Retain the real common/SUSFS caller fixture, bind its ABI to pinned BakaSU.
BAKA = ROOT / 'tests/fixtures/bakasu-9097b1a1/kernel/runtime'
for key, name in (('definition', 'ksud_integration.c'), ('header', 'ksud.h')):
    raw = (json.loads((BAKA / (name + '.json')).read_text()).encode()
           if name.endswith('.c') else (BAKA / name).read_bytes())
    DATA[key] = dict(repo='kernel/BakaSU', path='kernel/runtime/' + name,
                     commit='9097b1a1c6c889756201bbc5713a84a9b23f7908',
                     text=raw.decode(), sha256=hashlib.sha256(raw).hexdigest())
RAW, DEFINITION, HEADER = (DATA[k]['text'].encode() for k in ('applied', 'definition', 'header'))
NAME = b'ksu_handle_sys_read'
SIGNATURE = b'int ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr, size_t *count_ptr)'
OLD_DECL = b'extern __attribute__((cold)) void ksu_handle_sys_read(unsigned int fd);'
DECL = b'extern __attribute__((cold)) ' + SIGNATURE + b';'
OLD_CALL = b'ksu_handle_sys_read(fd);'
CALL = b'ksu_handle_sys_read(fd, &buf, &count);'
FIXED = RAW.replace(OLD_DECL, DECL).replace(OLD_CALL, CALL)


def adapter():
    from tools import susfs_read_context
    return susfs_read_context


class ReadContextTests(unittest.TestCase):
    def test_real_source_signature_agreement_and_argument_lvalues(self):
        raw = adapter().adapt(RAW, DEFINITION, HEADER) if importlib.util.find_spec('tools.susfs_read_context') else RAW
        self.assertIn(DECL, raw, 'R663-READ-SIGNATURE: active caller must match selected three-argument int definition/header')
        self.assertNotIn(NAME, HEADER)
        self.assertIn(SIGNATURE + b'\n{', DEFINITION)
        self.assertIn(CALL, raw)
        self.assertIn(b'SYSCALL_DEFINE3(read, unsigned int, fd, char __user *, buf, size_t, count)', raw)

    def test_real_patch_reconstructs_caller(self):
        for item in DATA.values():
            self.assertEqual(hashlib.sha256(item['text'].encode()).hexdigest(), item['sha256'])
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'fs/read_write.c'
            path.parent.mkdir(); path.write_text(DATA['base']['text'])
            isolated_apply(directory, DATA['patch']['text'].encode(), '--include=fs/read_write.c').check_returncode()
            self.assertEqual(path.read_bytes(), RAW)
        self.assertNotIn(DECL, RAW)

    def test_exact_two_site_delta_preserves_body_guards_and_key(self):
        result = adapter().adapt(RAW, DEFINITION, HEADER)
        self.assertEqual(result, FIXED)
        self.assertEqual(result.replace(DECL, OLD_DECL).replace(CALL, OLD_CALL), RAW)
        self.assertEqual(adapter().adapt(FIXED, DEFINITION, HEADER), FIXED)
        self.assertIn(b'DEFINE_STATIC_KEY_TRUE(ksu_is_init_rc_hook_enabled)', DEFINITION)

    def test_unknown_duplicate_partial_and_guard_shapes_rejected(self):
        for raw in (RAW + OLD_DECL, RAW.replace(OLD_CALL, b'ksu_handle_sys_read(&fd);'),
                    RAW.replace(OLD_DECL, DECL), RAW.replace(OLD_CALL, CALL),
                    RAW.replace(b'__attribute__((cold)) ', b''),
                    RAW.replace(b'#ifdef CONFIG_KSU_SUSFS', b'#ifndef CONFIG_KSU_SUSFS'),
                    RAW.replace(b'static_branch_unlikely', b'static_branch_likely'),
                    RAW.replace(b'return ksys_read(fd, buf, count);', b'return 0;'),
                    RAW.replace(b'char __user *, buf', b'const char __user *, buf'),
                    b'#ifdef CONFIG_OTHER\n' + RAW + b'#endif\n'):
            with self.subTest(raw=hashlib.sha256(raw).hexdigest()), self.assertRaises(ValueError):
                adapter().adapt(raw, DEFINITION, HEADER)
        for definition, header in ((DEFINITION.replace(SIGNATURE, SIGNATURE.replace(b'int ', b'void ', 1)), HEADER),
                                   (DEFINITION + SIGNATURE + b'\n{ }\n', HEADER),
                                   (DEFINITION, HEADER + SIGNATURE + b';\n'),
                                   (DEFINITION, HEADER + b'/* source tamper */')):
            with self.assertRaises(ValueError): adapter().adapt(RAW, definition, header)

    def fixture(self, root, fixed_upstream=False, source=None):
        module = adapter()
        items = {k:dict(v) for k,v in DATA.items() if k != 'applied'}
        if source is not None:
            for key in ('definition', 'header'):
                items[key]['text'] = source['files'][items[key]['path']]
                items[key]['commit'] = source['identity']['commit']
        if fixed_upstream:
            items['patch']['commit'] = 'a' * 40
            items['patch']['text'] = ''.join(difflib.unified_diff(DATA['base']['text'].splitlines(True), FIXED.decode().splitlines(True), fromfile='a/fs/read_write.c', tofile='b/fs/read_write.c'))
        for item in items.values():
            path = root / item['repo'] / item['path']; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(item['text'])
        path = root / 'kernel/common/fs/read_write.c'; path.write_bytes(FIXED if fixed_upstream else RAW); path.chmod(0o640)
        commits = (items['patch']['commit'], items['base']['commit'], items['definition']['commit'])
        actual = subprocess.check_output
        def git(command, **kwargs):
            if command[0] != 'git': return actual(command, **kwargs)
            repo = str(pathlib.Path(command[2]).relative_to(root))
            candidates = [v for v in items.values() if v['repo'] == repo]
            if 'rev-parse' in command: return candidates[0]['commit'].encode()
            commit, name = command[-1].split(':', 1)
            return next(v['text'].encode() for v in candidates if v['path'] == name and v['commit'] == commit)
        return path, commits, git

    def test_bound_sources_evidence_modes_and_tampering(self):
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory); path, commits, git = self.fixture(root)
            with mock.patch.object(module.subprocess, 'check_output', side_effect=git):
                record = module.integrate(root, *commits)
                self.assertEqual(path.read_bytes(), FIXED)
                self.assertEqual(path.stat().st_mode & 0o777, 0o640)
                self.assertEqual(module.integrate(root, *commits), record)
                self.assertEqual(module.verify(root, *commits), record)
                for key in record:
                    (root / module.EVIDENCE).write_text(json.dumps(dict(record, **{key:'tampered'})))
                    for operation in (module.integrate, module.verify):
                        with self.subTest(key=key), self.assertRaises(ValueError): operation(root, *commits)
                (root / module.EVIDENCE).write_text(json.dumps(record))
                for target in (path, root / 'susfs4ksu' / module.PATCH,
                               root / 'kernel/BakaSU/kernel/runtime/ksud.h',
                               root / 'kernel/BakaSU/kernel/runtime/ksud_integration.c'):
                    original = target.read_bytes(); target.write_bytes(original + b'\n')
                    for operation in (module.integrate, module.verify):
                        with self.subTest(target=target), self.assertRaises(ValueError): operation(root, *commits)
                    target.write_bytes(original)
                for i in range(3):
                    wrong = list(commits); wrong[i] = 'f' * 40
                    with self.subTest(identity=i), self.assertRaises(ValueError): module.verify(root, *wrong)

    def test_normal_derived_common_lineage_and_no_other_identity_exception(self):
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory); path, commits, original_git = self.fixture(root)
            current = commits[1]; parents = [commits[1]]
            def git(command, **kwargs):
                if command[0] == 'git' and command[2].endswith('kernel/common'):
                    if 'rev-parse' in command: return current.encode()
                    if 'rev-list' in command: return ' '.join([current, *parents]).encode()
                return original_git(command, **kwargs)
            with mock.patch.object(module.subprocess, 'check_output', side_effect=git):
                record = module.integrate(root, *commits)
                current = 'd' * 40
                self.assertEqual(module.verify(root, *commits), record)
                for parents in ([], ['e' * 40], [commits[1], 'e' * 40]):
                    with self.subTest(parents=parents), self.assertRaisesRegex(ValueError, 'lineage'):
                        module.verify(root, *commits)

    def test_production_shared_boundary_and_both_source_identities_consumed(self):
        text = (ROOT / 'build-gki-5.10.sh').read_text()
        setup = text.split('setup_susfs() {', 1)[1].split('\nsetup_nomount()', 1)[0]
        self.assertIn('tools/susfs_read_context.py" --workspace "$WORKSPACE" adapt \\\n    "$BUILD_DIR" "$SUSFS_COMMIT" "$SELECTED_HEAD_COMMIT" "$KERNELSU_COMMIT"', setup)
        self.assertIn('tools/susfs_read_context.py" --workspace "$WORKSPACE" verify', text.split('assert_component_identities() {')[1])
        self.assertIn('"susfs_read_context": json.load(open(os.environ["PROV_SUSFS_READ_CONTEXT"]', text)
        a15 = (ROOT / 'build-gki-6.6.sh').read_text()
        self.assertEqual(a15.count('--family android15 adapt'), 1)
        self.assertEqual(a15.count('--family android15 verify'), 2)
        self.assertIn('"susfs_read_context": verify_read(', a15)
        from tools import refresh_source_contract as source
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            manifest = root / 'manifest.xml'; manifest.write_bytes(b'manifest')
            (root / 'source-inputs.json').write_text(json.dumps(dict(
                manifest_sha256=hashlib.sha256(b'manifest').hexdigest(),
                projects=[dict(path='build', commit='b'*40), dict(path='common', commit='c'*40)])))
            for name in ('kernel/build', 'kernel/common', 'kernel/BakaSU', 'susfs4ksu'):
                (root / name / '.git').mkdir(parents=True)
            from tests.bakasu_source_fixture import prepare_source
            prepare_source(root)
            from tests.bakasu_producer_fixture import historical_workspace
            workspace = root / 'workspace'
            workspace.mkdir()
            historical_workspace(workspace)
            def git(command, **kwargs):
                if 'diff' in command or 'ls-files' in command: return b''
                return ('9097b1a1c6c889756201bbc5713a84a9b23f7908' if pathlib.Path(command[2]).name == 'BakaSU'
                        else {'build':'b','common':'c','susfs4ksu':'e'}[pathlib.Path(command[2]).name]*40)
            with mock.patch.object(source.subprocess, 'check_output', side_effect=git), \
                    mock.patch('tools.susfs_statfs_context.verify', return_value={}):
                with mock.patch.object(module := adapter(), 'verify', return_value={'verified':True}) as verify:
                    source.finish(manifest, root, workspace=workspace, family='android12')
                    verify.assert_called_once_with(root, 'e'*40, 'c'*40, '9097b1a1c6c889756201bbc5713a84a9b23f7908', source=None)
                    self.assertEqual(json.loads((root / 'source-integration.json').read_text())['susfs_read_context'], {'verified':True})
                with mock.patch.object(module, 'verify', side_effect=ValueError('tampered')):
                    with self.assertRaisesRegex(ValueError, 'tampered'):
                        source.finish(manifest, root, workspace=workspace, family='android12')
                inputs = json.loads((root / 'source-inputs.json').read_text())
                inputs['projects'] = [p for p in inputs['projects'] if p['path'] == 'common']
                (root / 'source-inputs.json').write_text(json.dumps(inputs))
                with mock.patch.object(module, 'verify', return_value={'verified': 'android15'}) as verify:
                    source.finish(manifest, root, workspace=workspace, family='android15')
                    verify.assert_called_once_with(root, 'e'*40, 'c'*40,
                        '9097b1a1c6c889756201bbc5713a84a9b23f7908', source=None, family='android15')
                with mock.patch.object(module, 'verify', side_effect=ValueError('a15 tampered')):
                    with self.assertRaisesRegex(ValueError, 'a15 tampered'):
                        source.finish(manifest, root, workspace=workspace, family='android15')

    def test_already_correct_new_upstream_identity(self):
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory); path, commits, git = self.fixture(root, True)
            with mock.patch.object(module.subprocess, 'check_output', side_effect=git):
                record = module.integrate(root, *commits)
                self.assertEqual(record['mode'], 'upstream-fixed')
                self.assertEqual(path.read_bytes(), FIXED)
                self.assertEqual(module.verify(root, *commits), record)


class CandidateReadTests(unittest.TestCase):
    def test_candidate_integrated_evidence_and_wrong_commit(self):
        from tests.bakasu_source_fixture import candidate_source
        source = candidate_source()
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            path, commits, git = ReadContextTests().fixture(root, source=source)
            from tests.test_selinux_hide_compat import CandidateSelinuxTests
            from tools import susfs_patch_contract
            consumer = CandidateSelinuxTests().consumer()
            selinux = root / 'kernel/common/security/selinux/selinuxfs.c'
            selinux.parent.mkdir(parents=True)
            selinux.write_text(consumer)
            producer = root / 'kernel/BakaSU/kernel/feature/selinux_hide.c'
            producer.parent.mkdir(parents=True)
            producer.write_text(source['files']['kernel/feature/selinux_hide.c'])
            def blobs(command, **kwargs):
                if command[-1].endswith(':security/selinux/selinuxfs.c'):
                    return b'synthetic SELinux preimage transport'
                return git(command, **kwargs)
            def apply_selinux(directory, patch, *options):
                # The ABI gate consumes exact retained postimage fragments;
                # this test owns synthetic patch transport, not upstream proof.
                self.assertEqual(options, ('--include=security/selinux/selinuxfs.c',))
                (pathlib.Path(directory) / 'security/selinux/selinuxfs.c').write_text(consumer)
                return subprocess.CompletedProcess([], 0)
            with mock.patch.object(module.subprocess, 'check_output', side_effect=blobs), \
                    mock.patch.object(susfs_patch_contract, 'isolated_apply', side_effect=apply_selinux):
                record = module.integrate(root, *commits, source=source)
                self.assertEqual(path.read_bytes(), FIXED)
                self.assertEqual(record['kernelsu_commit'], source['identity']['commit'])
                self.assertEqual(module.verify(root, *commits, source=source), record)
                with self.assertRaises(ValueError):
                    module.verify(root, commits[0], commits[1], 'f' * 40, source=source)

    def test_candidate_signature_and_tamper(self):
        from tests.bakasu_source_fixture import candidate_source
        source = candidate_source()
        definition = source['files']['kernel/runtime/ksud_integration.c'].encode()
        header = source['files']['kernel/runtime/ksud.h'].encode()
        self.assertEqual(adapter().adapt(RAW, definition, header, source=source), FIXED)
        self.assertEqual(adapter().adapt(FIXED, definition, header, source=source), FIXED)
        with self.assertRaises(ValueError): adapter().adapt(RAW, definition + b'\n', header, source=source)
        with self.assertRaises(ValueError): adapter().adapt(RAW, definition, header)


class Android15ReadTests(unittest.TestCase):
    refresh818 = False

    @staticmethod
    def exec_base(patch):
        # Offline patch-context fixture, not a fresh upstream source capture.
        # Keep every original exec hunk byte; unrelated lines are placeholders.
        section = patch.split('diff --git a/fs/exec.c b/fs/exec.c\n', 1)[1].split('diff --git ', 1)[0]
        lines = []
        for hunk in section.split('@@ -')[1:]:
            header, body = hunk.split('\n', 1)
            start = int(header.split(',')[0])
            lines.extend(['/* unrelated exec source */\n'] * (start - 1 - len(lines)))
            lines.extend(line[1:] + '\n' for line in body.splitlines() if line.startswith((' ', '-')))
        # The first hunk opens this unrelated include guard; its closing line
        # lies in omitted source, so supply it in the placeholder region.
        assert lines[70] == '#ifndef __GENKSYMS__\n'
        lines[72] = '#endif\n'
        return ''.join(lines)

    def test_real_read_guard_signature_mutations_and_compiled_call(self):
        from tests.test_selinux_hide_compat import android15_fixture
        data = android15_fixture(self.refresh818); source = data['source']; module = adapter()
        raw = data['applied']['fs/read_write.c'].encode()
        definition = source['files']['kernel/runtime/ksud_integration.c'].encode()
        header = source['files']['kernel/runtime/ksud.h'].encode()
        fixed = module.adapt(raw, definition, header, source=source)
        self.assertEqual(module.adapt(fixed, definition, header, source=source), fixed)
        for bad in (raw + module.OLD_DECL, raw.replace(module.OLD_CALL, module.CALL),
                    raw.replace(module.OLD_DECL, module.DECL),
                    raw.replace(b'#ifdef CONFIG_KSU_SUSFS', b'#ifndef CONFIG_KSU_SUSFS')):
            with self.assertRaises(ValueError): module.adapt(bad, definition, header, source=source)
        # Compile the exact actual Baka read definition against the corrected
        # syscall block; only lower-level kernel operations are modeled.
        start = definition.index(module.SIGNATURE + b'\n{')
        function = definition[start:definition.index(b'\n}', start) + 2].decode()
        declarations = '''#include <stddef.h>
#include <assert.h>
#define CONFIG_KSU_SUSFS
#define __user
struct static_key_true { int enabled; };
struct static_key_true ksu_is_init_rc_hook_enabled = {1};
static int observed;
static void ksu_handle_sys_read_fd(unsigned int fd) { observed = fd; }
static int static_branch_unlikely(struct static_key_true *key) { return key->enabled; }
static long ksys_read(unsigned int fd, char *buf, size_t count) { return count; }
#define SYSCALL_DEFINE3(n,t1,a1,t2,a2,t3,a3) long sys_##n(t1 a1,t2 a2,t3 a3)
'''
        program = declarations + function + '\n' + module.FIXED.decode() + '''
int main(void) { char buf[2]; assert(sys_read(7, buf, 2) == 2); assert(observed == 7); return 0; }
'''
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'read.c'; path.write_text(program)
            result = subprocess.run(['cc', '-std=gnu11', '-Wall', '-Werror', str(path), '-o', str(path.with_suffix(''))],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            subprocess.run([str(path.with_suffix(''))], check=True, capture_output=True)

    def fixture(self, root):
        from tests.test_selinux_hide_compat import android15_fixture
        from tools import selinux_hide_compat as hide, susfs_source_context, bakasu_source
        data = android15_fixture(self.refresh818)
        source = data['source']
        data['base']['fs/exec.c'] = self.exec_base(data['patch'])
        for name, raw in data['base'].items():
            path = root / 'kernel/common' / name
            path.parent.mkdir(parents=True, exist_ok=True); path.write_text(raw)
            if name != 'fs/exec.c':
                self.assertEqual(hashlib.sha256(raw.encode()).hexdigest(), data['checks']['inputs'][name])
        patch = data['patch'].encode()
        self.assertEqual(hashlib.sha256(patch).hexdigest(), hide.A15_PATCH_SHA)
        path = root / 'susfs4ksu' / hide.A15_PATCH
        path.parent.mkdir(parents=True); path.write_bytes(patch)
        adapted = susfs_source_context.adapt(patch, data['base']['fs/super.c'].encode(), hide.A15_PATCH_SHA)
        self.assertEqual(hashlib.sha256(adapted).hexdigest(), data['checks']['super_adapter']['adapted_sha256'])
        isolated_apply(root / 'kernel/common', adapted,
                       *('--include=' + name for name in data['base'])).check_returncode()
        for name, raw in data['applied'].items():
            self.assertEqual((root / 'kernel/common' / name).read_text(), raw)
        for name, raw in source['files'].items():
            path = root / 'kernel/BakaSU' / name
            path.parent.mkdir(parents=True, exist_ok=True); path.write_text(raw)
        bakasu_source.apply(root / 'kernel/BakaSU', source=source)
        commits = (data["susfs_commit"], data["common_commit"], source["identity"]["commit"])
        state = dict(head=hide.A15_COMMON, parents=[hide.A15_COMMON])
        actual = subprocess.check_output
        def git(command, **kwargs):
            if command[0] != 'git': return actual(command, **kwargs)
            repo = pathlib.Path(command[2]).name
            commit = dict(zip(("susfs4ksu", "common", "BakaSU"), commits))[repo]
            if command[3:] == ['rev-parse', 'HEAD']:
                return (state['head'] if repo == 'common' else commit).encode()
            if command[3:7] == ['rev-list', '--parents', '-n', '1']:
                return ' '.join([state['head'], *state['parents']]).encode()
            self.assertEqual(command[3], 'show')
            revision, name = command[4].split(':', 1)
            self.assertEqual(revision, commit)
            if repo == 'susfs4ksu':
                self.assertEqual(name, hide.A15_PATCH); return patch
            return (data['base'] if repo == 'common' else source['files'])[name].encode()
        return source, commits, git, state

    def test_exact_five_file_integration_idempotency_and_derived_oracles(self):
        from tools import bakasu_source, selinux_hide_compat as hide
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source, commits, git, state = self.fixture(root)
            checkout = root / 'kernel/BakaSU'
            # Candidate oracle is still unchanged before the integration phase.
            expected = bakasu_source.verify(checkout, source=source)
            with mock.patch.object(module.subprocess, 'check_output', side_effect=git):
                with self.assertRaises(ValueError):
                    bakasu_source.verify(checkout, source=source, family='android15')
                record = module.integrate(root, *commits, source=source, family='android15')
                self.assertEqual(record['kind'], 'android15-susfs-read-signature')
                self.assertEqual(len(record['selinux']), 6 if source['identity']['commit'] == hide.A15_CURRENT else 4)
                self.assertIn('kernel/common/fs/exec.c', record['selinux'])
                self.assertEqual(module.integrate(root, *commits, source=source, family='android15'), record)
                self.assertEqual(module.verify(root, *commits, source=source, family='android15'), record)
                self.assertEqual(bakasu_source.verify(checkout, source=source, family='android15'), expected)
                # Legacy downstream caller without family must validate the staged record.
                self.assertEqual(bakasu_source.verify(checkout, source=source), expected)
                state['head'] = 'd' * 40
                self.assertEqual(module.verify(root, *commits, source=source, family='android15'), record)
                state['parents'] = ['e' * 40]
                with self.assertRaisesRegex(ValueError, 'lineage'):
                    module.verify(root, *commits, source=source, family='android15')

    def test_mutations_immutable_inputs_evidence_and_identity_rejected(self):
        from tools import selinux_hide_compat as hide
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source, commits, git, state = self.fixture(root)
            with mock.patch.object(module.subprocess, 'check_output', side_effect=git):
                module.integrate(root, *commits, source=source, family='android15')
                paths = ['kernel/common/fs/read_write.c', 'kernel/common/fs/exec.c', 'kernel/common/security/selinux/hooks.c',
                         'kernel/common/security/selinux/selinuxfs.c',
                         'kernel/BakaSU/kernel/feature/selinux_hide.c',
                         'kernel/BakaSU/kernel/runtime/ksud_integration.c',
                         'kernel/BakaSU/kernel/selinux/rules.c', 'kernel/BakaSU/kernel/include/ksu.h',
                         'susfs4ksu/' + hide.A15_PATCH, module.EVIDENCE]
                for name in paths:
                    path = root / name; original = path.read_bytes()
                    path.write_bytes(original + b'/* mutation */')
                    with self.subTest(path=name), self.assertRaises((ValueError, hide.CompatibilityError)):
                        module.verify(root, *commits, source=source, family='android15')
                    path.write_bytes(original)
                for index in range(3):
                    bad = list(commits); bad[index] = 'f' * 40
                    # Test the production identity gate, with the transport reporting
                    # its actual retained identity instead of accepting the wrong pin.
                    with self.subTest(index=index), self.assertRaises(ValueError):
                        module.verify(root, *bad, source=source, family='android15')

    def test_selected_immutable_baka_objects_must_match_proof(self):
        from tools import selinux_hide_compat as hide
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source, commits, git, state = self.fixture(root)
            for name in ('kernel/feature/selinux_hide.c', 'kernel/selinux/rules.c',
                         'kernel/include/ksu.h'):
                def changed_object(command, **kwargs):
                    raw = git(command, **kwargs)
                    if (pathlib.Path(command[2]).name == 'BakaSU'
                            and command[3:] == ['show', commits[2] + ':' + name]):
                        return raw + b'/* object mismatch */'
                    return raw
                before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
                with self.subTest(name=name), mock.patch.object(
                        module.subprocess, 'check_output', side_effect=changed_object):
                    with self.assertRaisesRegex(hide.CompatibilityError, 'immutable Android15'):
                        module.integrate(root, *commits, source=source, family='android15')
                self.assertEqual({p: p.read_bytes() for p in root.rglob('*') if p.is_file()}, before)

    def test_unknown_reviewed_identity_rejected_before_object_reads(self):
        from tools import selinux_hide_compat as hide
        from tests.test_selinux_hide_compat import android15_fixture
        data = android15_fixture(self.refresh818)
        with mock.patch.object(subprocess, 'check_output') as git:
            for susfs, common in (('f' * 40, data['common_commit']),
                                  (data['susfs_commit'], 'f' * 40)):
                with self.subTest(susfs=susfs, common=common), self.assertRaisesRegex(
                        hide.CompatibilityError, 'SUSFS/common identity'):
                    hide.integrate_android15(pathlib.Path('.'), susfs, common, data['source'])
            git.assert_not_called()

    def test_preinit_selection_preserves_baka_exec_hooks(self):
        from tools import selinux_hide_compat as hide
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source, commits, git, state = self.fixture(root)
            path = root / 'kernel/common/fs/exec.c'
            before = path.read_text()
            with mock.patch.object(module.subprocess, 'check_output', side_effect=git):
                module.integrate(root, *commits, source=source, family='android15')
            after = path.read_text()
            self.assertEqual(after.replace(hide.A15_PREINIT_SELECTION, '', 1), before)
            def preprocess(raw, enabled):
                raw = re.sub(r'^\s*#\s*include[^\n]*', '', raw, flags=re.M)
                command = ['cc', '-E', '-P', '-x', 'c']
                if enabled: command += ['-DCONFIG_KSU_SUSFS']
                return subprocess.run(command + ['-'], input=raw, text=True,
                                      capture_output=True, check=True, timeout=30).stdout
            active = preprocess(after, True)
            for name in ('ksu_setup_preinit_file', 'ksu_preinit_handle_post_execveat'):
                self.assertIn(name, preprocess(before, True))
                self.assertNotIn(name, active)
            for name in ('ksu_handle_execveat', 'ksu_handle_execveat_sucompat',
                         'ksu_handle_post_execveat_sucompat'):
                self.assertEqual(active.count(name + '('), 2)
                self.assertNotIn(name, preprocess(after, False))
            for bad in (before.replace('#ifndef KSU_NO_PREINIT', '#ifdef KSU_NO_PREINIT', 1),
                        before + '\n#define KSU_NO_PREINIT\n',
                        before.replace('ksu_setup_preinit_file(', 'unknown(')):
                with self.assertRaises(hide.CompatibilityError): hide.android15_exec_consumer(bad)


class Refresh818ReadTests(Android15ReadTests):
    refresh818 = True


class Run822ReadTests(unittest.TestCase):
    def fixture(self, root):
        from tests.test_selinux_hide_compat import android12_fixture
        from tools import bakasu_source
        data = android12_fixture()
        source = data['source']
        for name, raw in data['base'].items():
            path = root / 'kernel/common' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(raw)
        patch = data['patch'].encode()
        path = root / 'susfs4ksu' / adapter().PATCH
        path.parent.mkdir(parents=True)
        path.write_bytes(patch)
        isolated_apply(root / 'kernel/common', patch,
                       *('--include=' + name for name in data['base'])).check_returncode()
        for name, raw in data['applied'].items():
            self.assertEqual((root / 'kernel/common' / name).read_text(), raw)
        for name, raw in source['files'].items():
            path = root / 'kernel/BakaSU' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(raw)
        bakasu_source.apply(root / 'kernel/BakaSU', source=source)
        commits = (data['susfs_commit'], data['common_commit'], source['identity']['commit'])
        actual = subprocess.check_output
        def git(command, **kwargs):
            if command[0] != 'git':
                return actual(command, **kwargs)
            repo = pathlib.Path(command[2]).name
            commit = dict(zip(('susfs4ksu', 'common', 'BakaSU'), commits))[repo]
            if command[3:] == ['rev-parse', 'HEAD']:
                return commit.encode()
            self.assertEqual(command[3], 'show')
            revision, name = command[4].split(':', 1)
            self.assertEqual(revision, commit)
            if repo == 'susfs4ksu':
                self.assertEqual(name, adapter().PATCH)
                return patch
            return (data['base'] if repo == 'common' else source['files'])[name].encode()
        return source, commits, git

    def test_complete_integration_verify_idempotence_and_baka_oracle(self):
        from tools import bakasu_source
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source, commits, git = self.fixture(root)
            expected = bakasu_source.verify(root / 'kernel/BakaSU', source=source)
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                from tools.selinux_hide_compat import CompatibilityError
                with self.assertRaises((ValueError, CompatibilityError)):
                    adapter().verify(root, *commits, source=source)
                record = adapter().integrate(root, *commits, source=source)
                self.assertEqual(record['mode'], 'adapted')
                before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
                self.assertEqual(adapter().integrate(root, *commits, source=source), record)
                self.assertEqual(adapter().verify(root, *commits, source=source), record)
                self.assertEqual(bakasu_source.verify(root / 'kernel/BakaSU', source=source,
                                                     family='android12'), expected)
                self.assertEqual(before, {p: p.read_bytes() for p in root.rglob('*') if p.is_file()})

    def test_tamper_before_and_after_integration_without_writes(self):
        from tools.selinux_hide_compat import CompatibilityError
        for integrated in (False, True):
            for relative in ('kernel/common/fs/exec.c',
                             'kernel/BakaSU/kernel/runtime/ksud_integration.c',
                             'kernel/BakaSU/kernel/selinux/rules.c',
                             'kernel/BakaSU/kernel/include/ksu.h',
                             'kernel/common/security/selinux/selinuxfs.c',
                             'kernel/common/security/selinux/hooks.c',
                             'kernel/common/fs/read_write.c',
                             'kernel/BakaSU/kernel/feature/selinux_hide.c',
                             'kernel/BakaSU/kernel/runtime/ksud.h',
                             'susfs4ksu/' + adapter().PATCH,
                             *([adapter().EVIDENCE] if integrated else [])):
                with self.subTest(integrated=integrated, path=relative), tempfile.TemporaryDirectory() as directory:
                    root = pathlib.Path(directory)
                    source, commits, git = self.fixture(root)
                    with mock.patch.object(subprocess, 'check_output', side_effect=git):
                        if integrated:
                            adapter().integrate(root, *commits, source=source)
                        path = root / relative
                        path.write_bytes(path.read_bytes() + b'\n')
                        if relative == adapter().EVIDENCE:
                            path.write_text('{}')
                        before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
                        with self.assertRaises((ValueError, CompatibilityError)):
                            adapter().integrate(root, *commits, source=source)
                        self.assertEqual(before, {p: p.read_bytes() for p in root.rglob('*') if p.is_file()})

    def test_preinit_selection_preserves_baka_exec_hooks(self):
        from tools import selinux_hide_compat as hide
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source, commits, git = self.fixture(root)
            path = root / 'kernel/common/fs/exec.c'
            before = path.read_text()
            with mock.patch.object(module.subprocess, 'check_output', side_effect=git):
                module.integrate(root, *commits, source=source)
            after = path.read_text()
            self.assertEqual(after.replace(hide.A15_PREINIT_SELECTION, '', 1), before)
            def preprocess(raw, enabled):
                raw = re.sub(r'^\s*#\s*include[^\n]*', '', raw, flags=re.M)
                command = ['cc', '-E', '-P', '-x', 'c', '-DIS_ENABLED(x)=0']
                if enabled: command += ['-DCONFIG_KSU_SUSFS']
                return subprocess.run(command + ['-'], input=raw, text=True,
                                      capture_output=True, check=True, timeout=30).stdout
            active = preprocess(after, True)
            for name in ('ksu_setup_preinit_file', 'ksu_preinit_handle_post_execveat'):
                self.assertIn(name, preprocess(before, True))
                self.assertNotIn(name, active)
            for name in ('ksu_handle_execveat', 'ksu_handle_execveat_sucompat',
                         'ksu_handle_post_execveat_sucompat'):
                self.assertEqual(active.count(name + '('), 2)
                self.assertNotIn(name, preprocess(after, False))
            for bad in (before.replace('#ifndef KSU_NO_PREINIT', '#ifdef KSU_NO_PREINIT', 1),
                        before + '\n#define KSU_NO_PREINIT\n',
                        before.replace('ksu_setup_preinit_file(', 'unknown(')):
                with self.assertRaises(hide.CompatibilityError): hide.android12_exec_consumer(bad, source=source)


    def test_exec_symlink_and_immutable_producer_atomic_rejection(self):
        from tools import selinux_hide_compat as hide
        from tests.test_selinux_hide_compat import android12_fixture
        for dependency in (*hide.A15_HASHES, 'exec-symlink'):
            with self.subTest(dependency=dependency), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                source, commits, git = self.fixture(root)
                if dependency == 'exec-symlink':
                    path = root / 'kernel/common/fs/exec.c'
                    target = path.with_suffix('.original'); path.rename(target)
                    path.symlink_to(target.name)
                def transport(command, **kwargs):
                    raw = git(command, **kwargs)
                    if (command[0] == 'git' and pathlib.Path(command[2]).name == 'BakaSU'
                            and command[3:] == ['show', commits[2] + ':' + dependency]):
                        return raw + b'\n'
                    return raw
                before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
                with mock.patch.object(subprocess, 'check_output', side_effect=transport):
                    with self.assertRaises((ValueError, hide.CompatibilityError)):
                        adapter().integrate(root, *commits, source=source)
                self.assertEqual(before, {p: p.read_bytes() for p in root.rglob('*') if p.is_file()})
        data = android12_fixture()
        selected = [data['susfs_commit'], data['common_commit'], data['source']['identity']['commit']]
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            heads = dict(zip(('susfs4ksu', 'kernel/common', 'kernel/BakaSU'), selected))
            # The SUSFS patch is read first and must match its (empty) committed bytes.
            patch = root / 'susfs4ksu' / adapter().PATCH
            patch.parent.mkdir(parents=True)
            patch.write_bytes(b'')

            def transport(command, **kwargs):
                head = heads[str(pathlib.Path(command[2]).relative_to(root))].encode()
                return head + b'\n' if command[3:] in (['rev-parse', 'HEAD'], ['rev-list', '--parents', '-n', '1', 'HEAD']) else b''

            with mock.patch.object(subprocess, 'check_output', side_effect=transport):
                # The untampered identities pass the read boundary and fail only later.
                with self.assertRaises(Exception) as caught:
                    adapter().integrate(root, *selected, source=data['source'])
                self.assertNotRegex(str(caught.exception), 'lineage changed|pin changed')
                for index, message in ((0, 'lineage changed'), (1, 'lineage changed'), (2, 'pin changed')):
                    commits = list(selected)
                    commits[index] = 'f' * 40
                    # Identity tampering is rejected by the real read boundary.
                    with self.subTest(index=index), self.assertRaisesRegex(ValueError, message):
                        adapter().integrate(root, *commits, source=data['source'])
