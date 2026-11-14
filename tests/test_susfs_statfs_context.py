"""run663 and run701 exact upstream/applied sources; no compiler is invoked."""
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
DATA = json.loads(gzip.decompress((ROOT / 'tests/fixtures/android12-run663-statfs.json.gz').read_bytes()))
NEW_DATA = json.loads(gzip.decompress((ROOT / 'tests/fixtures/android12-run701-statfs.json.gz').read_bytes()))
NEW_RAW = NEW_DATA['applied']['text'].encode()
RAW = DATA['applied']['text'].encode()
NAME = b'susfs_sus_kstat_spoof_vfs_statfs'
DECL = b'extern int ' + NAME + b'(struct inode *inode, struct kstatfs *buf, bool *is_fuse);\n'
GUARD = b'#ifdef CONFIG_KSU_SUSFS_SUS_KSTAT\n'
ANCHOR = GUARD + b'static int susfs_statfs_by_dentry('
FIXED = RAW.replace(DECL, b'').replace(ANCHOR, GUARD + DECL + b'static int susfs_statfs_by_dentry(')


def adapter():
    from tools import susfs_statfs_context
    return susfs_statfs_context


class StatfsContextTests(unittest.TestCase):
    def test_required_declaration_precedes_first_use(self):
        # RED uses the real applied source before an adapter exists.
        raw = adapter().adapt(RAW) if importlib.util.find_spec('tools.susfs_statfs_context') else RAW
        call = b'if (!' + NAME + b'('
        self.assertLess(raw.index(DECL), raw.index(call),
                        'run663: guarded statfs call precedes its required extern declaration')

    def test_exact_upstream_patch_reproduces_applied_source(self):
        for item in DATA.values():
            self.assertEqual(hashlib.sha256(item['text'].encode()).hexdigest(), item['sha256'])
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'fs/statfs.c'
            path.parent.mkdir()
            path.write_text(DATA['base']['text'])
            isolated_apply(directory, DATA['patch']['text'].encode(), '--include=fs/statfs.c').check_returncode()
            self.assertEqual(path.read_bytes(), RAW)
        self.assertGreater(RAW.index(DECL), RAW.index(b'if (!' + NAME))

    def test_only_declaration_moves_and_already_fixed_is_accepted(self):
        self.assertEqual(adapter().adapt(RAW), FIXED)
        self.assertEqual(adapter().adapt(FIXED), FIXED)
        self.assertEqual(RAW.replace(DECL, b''), FIXED.replace(DECL, b''))
        # Legitimate earlier declaration in its own top-level feature guard.
        early = RAW.replace(DECL, b'').replace(b'#include "internal.h"\n',
            b'#include "internal.h"\n' + GUARD + DECL + b'#endif\n')
        self.assertEqual(adapter().adapt(early), early)

    def test_unknown_duplicate_signature_and_guard_fail_closed(self):
        for raw in (RAW.replace(b'extern int ' + NAME, b'extern bool ' + NAME),
                    RAW + DECL, RAW.replace(DECL, b''),
                    RAW.replace(ANCHOR, b'#ifdef CONFIG_KSU_SUSFS\nstatic int susfs_statfs_by_dentry('),
                    RAW.replace(GUARD, b'#ifndef CONFIG_KSU_SUSFS_SUS_KSTAT\n'),
                    RAW.replace(b'bool *is_fuse);', b'int *is_fuse);'),
                    b'#ifdef CONFIG_OTHER\n' + RAW + b'#endif\n',
                    RAW.replace(DECL, b'').replace(ANCHOR, GUARD + b'static void unrelated(void) {\n' + DECL + b'}\nstatic int susfs_statfs_by_dentry(')):
            with self.subTest(raw=raw[:100]), self.assertRaisesRegex(ValueError, 'shape|guard'):
                adapter().adapt(raw)

    def test_feature_contexts_preserve_body_and_visibility(self):
        # Evaluate only conditional visibility, no preprocessing/compiler process.
        def active(raw, enabled):
            stack = [True]; output = []
            for line in raw[:raw.index(b'int user_statfs(')].splitlines(keepends=True):
                if line.startswith(b'#ifdef '):
                    stack.append(stack[-1] and line.split()[1] in enabled)
                elif line.startswith(b'#if defined('):
                    stack.append(stack[-1] and any(name in line for name in enabled))
                elif line.startswith(b'#endif'):
                    stack.pop()
                elif stack[-1]: output.append(line)
            return b''.join(output)
        for enabled in (set(), {b'CONFIG_KSU_SUSFS'},
                        {b'CONFIG_KSU_SUSFS', b'CONFIG_KSU_SUSFS_SUS_MOUNT'},
                        {b'CONFIG_KSU_SUSFS', b'CONFIG_KSU_SUSFS_SUS_KSTAT'}):
            before, after = active(RAW, enabled), active(adapter().adapt(RAW), enabled)
            self.assertEqual(before.replace(DECL, b''), after.replace(DECL, b''))
            if b'CONFIG_KSU_SUSFS_SUS_KSTAT' in enabled:
                self.assertLess(after.index(DECL), after.index(b'if (!' + NAME))
            else:
                self.assertNotIn(NAME, after)

    def test_bound_evidence_source_tampering_and_modes(self):
        self.check_bound_evidence(DATA, RAW, FIXED, 'adapted')

    def check_bound_evidence(self, data, raw, fixed, mode):
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            patch = root / 'susfs4ksu' / module.PATCH
            patch.parent.mkdir(parents=True)
            patch.write_text(data['patch']['text'])
            path = root / 'kernel/common/fs/statfs.c'
            path.parent.mkdir(parents=True)
            path.write_bytes(raw)
            path.chmod(0o640)
            commits = (data['patch']['commit'], data['base']['commit'])
            actual_output = subprocess.check_output
            def git(command, **kwargs):
                if command[0] != 'git': return actual_output(command, **kwargs)
                which = 0 if command[2].endswith('susfs4ksu') else 1
                if command[-1] == 'HEAD': return (commits[which] + '\n').encode()
                return data['patch' if which == 0 else 'base']['text'].encode()
            with mock.patch.object(module.subprocess, 'check_output', side_effect=git):
                record = module.integrate(root, *commits)
                self.assertEqual(record["mode"], mode)
                self.assertEqual(path.read_bytes(), fixed)
                self.assertEqual(path.stat().st_mode & 0o777, 0o640)
                self.assertEqual(module.integrate(root, *commits), record)
                self.assertEqual(module.verify(root, *commits), record)
                for key in record:
                    (root / module.EVIDENCE).write_text(json.dumps(dict(record, **{key: 'tampered'})))
                    for operation in (module.integrate, module.verify):
                        with self.subTest(key=key), self.assertRaises(ValueError):
                            operation(root, *commits)
                (root / module.EVIDENCE).write_text(json.dumps(record))
                path.write_bytes(fixed + b'/* tampered */\n')
                with self.assertRaises(ValueError): module.verify(root, *commits)
                with self.assertRaises(ValueError): module.integrate(root, *commits)
                path.write_bytes(fixed)
                patch.write_bytes(patch.read_bytes() + b'\n')
                with self.assertRaisesRegex(ValueError, 'immutable'): module.verify(root, *commits)
                self.assertEqual(path.read_bytes(), fixed)

    def test_exact_run701_upstream_fixed(self):
        module = adapter()
        self.assertEqual(NEW_DATA['patch']['commit'], '9892175b4acec7ee844e113b8d02c0f4d12cdfac')
        for item in NEW_DATA.values():
            self.assertEqual(hashlib.sha256(item['text'].encode()).hexdigest(), item['sha256'])
            if 'blob' in item:
                raw = item['text'].encode()
                self.assertEqual(hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest(), item['blob'])
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'fs/statfs.c'
            path.parent.mkdir()
            path.write_text(NEW_DATA['base']['text'])
            isolated_apply(directory, NEW_DATA['patch']['text'].encode(), '--include=fs/statfs.c').check_returncode()
            self.assertEqual(path.read_bytes(), NEW_RAW)
        self.assertEqual(module.adapt(NEW_RAW), NEW_RAW)
        self.assertEqual(module.adapt(module.adapt(NEW_RAW)), NEW_RAW)
        self.check_bound_evidence(NEW_DATA, NEW_RAW, NEW_RAW, 'upstream-fixed')

    def test_run701_unknown_structure_and_guards_fail_closed(self):
        module = adapter()
        for raw in (
                NEW_RAW.replace(DECL, b''),
                NEW_RAW + DECL,
                NEW_RAW.replace(b'extern int ' + NAME, b'extern bool ' + NAME),
                NEW_RAW.replace(GUARD, b'#ifndef CONFIG_KSU_SUSFS_SUS_KSTAT\n'),
                b'#ifdef CONFIG_OTHER\n' + NEW_RAW + b'#endif\n',
                NEW_RAW.replace(GUARD + b'int statfs_by_dentry_wrapper',
                                b'#ifdef CONFIG_OTHER\nint statfs_by_dentry_wrapper'),
                NEW_RAW.replace(b'struct vfsmount *mnt, struct kstatfs *buf, bool *is_fuse)',
                                b'struct kstatfs *buf, bool *is_fuse)'),
                NEW_RAW.replace(b'calculate_f_flags_wrapper', b'unknown_wrapper'),
                NEW_RAW.replace(module.CALL.rstrip(b'\n') + b' {\n', module.CALL),
                NEW_RAW.replace(DECL, b'static void unrelated(void) {\n' + DECL + b'}\n'),
                NEW_RAW.replace(DECL, b'') + GUARD + DECL + b'#endif\n',
                NEW_RAW.replace(GUARD + b'int statfs_by_dentry_wrapper',
                                GUARD + b'/* unknown context */\nint statfs_by_dentry_wrapper'),
                NEW_RAW.replace(GUARD + b'int statfs_by_dentry_wrapper',
                                GUARD + b'#else\nint statfs_by_dentry_wrapper')):
            with self.subTest(raw=raw[:100]), self.assertRaisesRegex(ValueError, 'shape|guard'):
                module.adapt(raw)

    def test_production_shared_boundary_and_evidence_consumers(self):
        text = (ROOT / 'build-gki-5.10.sh').read_text()
        setup = text.split('setup_susfs() {', 1)[1].split('\nsetup_nomount()', 1)[0]
        self.assertLess(setup.index('apply_patch_required'), setup.index('tools/susfs_statfs_context.py" adapt'))
        main = text.split('\nmain() {', 1)[1]
        self.assertLess(main.index('\n  setup_susfs\n'), main.index('  if [[ "$SOURCE_ONLY" == 1 ]]; then'))
        self.assertIn('tools/susfs_statfs_context.py" verify', text.split('assert_component_identities() {')[1])
        self.assertIn('"susfs_statfs_context": json.load(open(os.environ["PROV_SUSFS_STATFS_CONTEXT"]', text)
        self.assertNotIn('susfs_statfs_context', (ROOT / 'build-gki-6.6.sh').read_text())
        from tools import refresh_source_contract as source
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            manifest = root / 'manifest.xml'; manifest.write_bytes(b'manifest')
            inputs = dict(manifest_sha256=hashlib.sha256(b'manifest').hexdigest(),
                          projects=[dict(path='build', commit='b'*40), dict(path='common', commit='c'*40)])
            (root / 'source-inputs.json').write_text(json.dumps(inputs))
            for name in ('kernel/build', 'kernel/common', 'kernel/BakaSU', 'susfs4ksu'):
                (root / name / '.git').mkdir(parents=True)
            from tests.bakasu_source_fixture import prepare_source
            prepare_source(root)
            from tests.bakasu_producer_fixture import historical_workspace
            workspace = historical_workspace(root)
            def git(command, **kwargs):
                if 'diff' in command or 'ls-files' in command: return b''
                return ('9097b1a1c6c889756201bbc5713a84a9b23f7908' if pathlib.Path(command[2]).name == 'BakaSU'
                        else {'build':'b','common':'c','susfs4ksu':'e'}[pathlib.Path(command[2]).name]*40)
            with mock.patch.object(source.subprocess, 'check_output', side_effect=git), \
                    mock.patch('tools.susfs_read_context.verify', return_value={}):
                with mock.patch.object(adapter(), 'verify', return_value={'verified': True}) as verify:
                    source.finish(manifest, root, workspace=workspace)
                    verify.assert_called_once_with(root, 'e'*40, 'c'*40)
                    self.assertEqual(json.loads((root / 'source-integration.json').read_text())[
                        'susfs_statfs_context'], {'verified': True})
                with mock.patch.object(adapter(), 'verify', side_effect=ValueError('tampered')):
                    with self.assertRaisesRegex(ValueError, 'tampered'): source.finish(manifest, root, workspace=workspace)

    def test_normal_build_clean_flags_lineage_without_creating_commit(self):
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            patch = root / 'susfs4ksu' / module.PATCH
            patch.parent.mkdir(parents=True); patch.write_text(DATA['patch']['text'])
            path = root / 'kernel/common/fs/statfs.c'
            path.parent.mkdir(parents=True); path.write_bytes(RAW)
            commits = (DATA['patch']['commit'], DATA['base']['commit'])
            current = commits[1]; parents = [commits[1]]
            actual_output = subprocess.check_output
            def git(command, **kwargs):
                if command[0] != 'git': return actual_output(command, **kwargs)
                susfs = command[2].endswith('susfs4ksu')
                if 'rev-parse' in command: return (commits[0] if susfs else current).encode()
                if 'rev-list' in command: return ' '.join([current, *parents]).encode()
                return DATA['patch' if susfs else 'base']['text'].encode()
            with mock.patch.object(module.subprocess, 'check_output', side_effect=git):
                record = module.integrate(root, *commits)
                current = 'd' * 40  # Normal clean-flags commit, never created by tests.
                self.assertEqual(module.verify(root, *commits), record)
                for invalid in ([], ['e'*40], [commits[1], 'e'*40]):
                    parents = invalid
                    with self.subTest(parents=parents), self.assertRaisesRegex(ValueError, 'commit|lineage'):
                        module.verify(root, *commits)
