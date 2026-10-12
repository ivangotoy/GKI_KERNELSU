"""Real run663 caller/header/definition regression; never invokes a compiler."""
import difflib
import gzip
import hashlib
import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock
from tests import _disk_scratch
from tools.susfs_patch_contract import isolated_apply

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA = json.loads(gzip.decompress((ROOT / 'tests/fixtures/android12-run663-read.json.gz').read_bytes()))
RAW, DEFINITION, HEADER = (DATA[k]['text'].encode() for k in ('applied', 'definition', 'header'))
NAME = b'ksu_handle_sys_read'
SIGNATURE = b'void ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr, size_t *count_ptr)'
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
        self.assertIn(DECL, raw, 'R663-READ-SIGNATURE: active caller must match selected three-argument void definition/header')
        self.assertIn(SIGNATURE + b';', HEADER)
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
        for definition, header in ((DEFINITION.replace(SIGNATURE, SIGNATURE.replace(b'void ', b'int ', 1)), HEADER),
                                   (DEFINITION + SIGNATURE + b'\n{ }\n', HEADER),
                                   (DEFINITION, HEADER + SIGNATURE + b';\n'),
                                   (DEFINITION, HEADER.replace(b'char __user **buf_ptr', b'char __user *buf_ptr'))):
            with self.assertRaises(ValueError): adapter().adapt(RAW, definition, header)

    def fixture(self, root, fixed_upstream=False):
        module = adapter()
        items = {k:dict(v) for k,v in DATA.items() if k != 'applied'}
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
                               root / 'kernel/KernelSU-Next/kernel/runtime/ksud.h',
                               root / 'kernel/KernelSU-Next/kernel/runtime/ksud_integration.c'):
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
        self.assertIn('tools/susfs_read_context.py" adapt \\\n    "$BUILD_DIR" "$SUSFS_COMMIT" "$SELECTED_HEAD_COMMIT" "$KERNELSU_COMMIT"', setup)
        self.assertIn('tools/susfs_read_context.py" verify', text.split('assert_component_identities() {')[1])
        self.assertIn('"susfs_read_context": json.load(open(os.environ["PROV_SUSFS_READ_CONTEXT"]', text)
        self.assertNotIn('susfs_read_context', (ROOT / 'build-gki-6.6.sh').read_text())
        from tools import refresh_source_contract as source
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            manifest = root / 'manifest.xml'; manifest.write_bytes(b'manifest')
            (root / 'source-inputs.json').write_text(json.dumps(dict(
                manifest_sha256=hashlib.sha256(b'manifest').hexdigest(),
                projects=[dict(path='build', commit='b'*40), dict(path='common', commit='c'*40)])))
            for name in ('kernel/build', 'kernel/common', 'kernel/KernelSU-Next', 'susfs4ksu'):
                (root / name / '.git').mkdir(parents=True)
            (root / 'kernelsu-official-freshness.json').write_text(json.dumps(dict(pre_build=dict(
                identity=dict(version=33275, tag='v3.3.0')))))
            def git(command, **kwargs):
                if 'diff' in command: return b''
                return {'build':'b','common':'c','KernelSU-Next':'d','susfs4ksu':'e'}[pathlib.Path(command[2]).name]*40
            with mock.patch.object(source.subprocess, 'check_output', side_effect=git), \
                    mock.patch('tools.kernelsu_kbuild_context.verify', return_value={}), \
                    mock.patch('tools.susfs_statfs_context.verify', return_value={}):
                with mock.patch.object(module := adapter(), 'verify', return_value={'verified':True}) as verify:
                    source.finish(manifest, root)
                    verify.assert_called_once_with(root, 'e'*40, 'c'*40, 'd'*40)
                    self.assertEqual(json.loads((root / 'source-integration.json').read_text())['susfs_read_context'], {'verified':True})
                with mock.patch.object(module, 'verify', side_effect=ValueError('tampered')):
                    with self.assertRaisesRegex(ValueError, 'tampered'): source.finish(manifest, root)

    def test_already_correct_new_upstream_identity(self):
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory); path, commits, git = self.fixture(root, True)
            with mock.patch.object(module.subprocess, 'check_output', side_effect=git):
                record = module.integrate(root, *commits)
                self.assertEqual(record['mode'], 'upstream-fixed')
                self.assertEqual(path.read_bytes(), FIXED)
                self.assertEqual(module.verify(root, *commits), record)
