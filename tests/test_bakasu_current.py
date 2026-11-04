"""Fresh real upstream bytes; lifecycle transport/calibration remain synthetic fixtures."""
import copy
import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests import _disk_scratch
from tools import bakasu_source, selinux_hide_compat as hide
from tools import refresh_android15_6_6_components as refresh
from tools import bakasu_baseline, bakasu_workflow
from tests.bakasu_producer_fixture import Android15Fixture, historical_build
from tests import test_susfs_read_context as read_tests

FIXTURE = Path(__file__).parent / 'fixtures/bakasu-d5e9e025/source.json.gz'


def current_data():
    return json.loads(gzip.decompress(FIXTURE.read_bytes()))


def current_source():
    data = current_data()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for name, raw in data['files'].items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(raw)
        return bakasu_source.candidate(root, data['identity'], data['hashes'])


class CurrentSourceTests(unittest.TestCase):
    def test_real_source_and_incompatible_mutations(self):
        data = current_data()
        source = current_source()
        self.assertEqual(source['hashes'], hide.A15_CURRENT_HASHES)
        self.assertEqual(data['dependency_hashes'], hide.A15_CURRENT_DEPENDENCIES)
        producer = hide.android15_producer(source)
        self.assertEqual(producer, source['files']['kernel/feature/selinux_hide.c'] + hide.A15_WRAPPERS)
        # Both hashes and actual ABI/lifetime checks reject self-consistent input
        # mutations. No credentials or network observations enter these tests.
        for name, old, new in (
            ('kernel/feature/selinux_hide.c', 'u32 *orig_sid_p, int *orig_rc_p', 'u32 *orig_sid_p, long *orig_rc_p'),
            ('kernel/feature/selinux_hide.c', 'mutex_lock(&selinux_hide_mutex);', '/* missing lock */'),
            ('kernel/selinux/rules.c', 'backup_sepolicy = ksu_dup_sepolicy(old_pol);', 'backup_sepolicy = old_pol;'),
        ):
            bad = copy.deepcopy(source)
            self.assertIn(old, bad['files'][name])
            bad['files'][name] = bad['files'][name].replace(old, new)
            bad['hashes'][name] = hashlib.sha256(bad['files'][name].encode()).hexdigest()
            with self.subTest(name=name), self.assertRaises(hide.CompatibilityError):
                hide.validate_candidate(bad['files'])
            with self.assertRaises(hide.CompatibilityError):
                hide.android15_producer(bad)
        self.assertEqual(hide.android12_producer(source),
                         source['files']['kernel/feature/selinux_hide.c'] + hide.WRAPPERS)


class CurrentIntegrationTests(unittest.TestCase):
    # Reuse non-compiling checks with current real source and retained consumers.
    refresh818 = True
    exec_base = staticmethod(lambda patch: current_data()['exec_base'])
    test_exact_five_file_integration_idempotency_and_derived_oracles = read_tests.Android15ReadTests.test_exact_five_file_integration_idempotency_and_derived_oracles
    test_mutations_immutable_inputs_evidence_and_identity_rejected = read_tests.Android15ReadTests.test_mutations_immutable_inputs_evidence_and_identity_rejected
    test_selected_immutable_baka_objects_must_match_proof = read_tests.Android15ReadTests.test_selected_immutable_baka_objects_must_match_proof

    def fixture(self, root):
        _, old_commits, old_git, state = read_tests.Android15ReadTests.fixture(self, root)
        source = current_source()
        for name, raw in {**source['files'], **current_data()['dependencies']}.items():
            path = root / 'kernel/BakaSU' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if current_data()['dependency_modes'].get(name) == '120000':
                path.symlink_to(raw)
            else:
                path.write_text(raw)
        bakasu_source.apply(root / 'kernel/BakaSU', source=source)
        commits = (*old_commits[:2], source['identity']['commit'])
        def git(command, **kwargs):
            if command[0] == 'git' and Path(command[2]).name == 'BakaSU':
                if command[3:] == ['rev-parse', 'HEAD']:
                    return commits[2].encode()
                if command[3] == 'ls-tree':
                    name = command[-1]
                    mode = current_data()['dependency_modes'][name]
                    raw = current_data()['dependencies'][name].encode()
                    oid = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
                    return f'{mode} blob {oid}\t{name}\n'.encode()
                revision, name = command[4].split(':', 1)
                self.assertEqual(revision, commits[2])
                return {**source['files'], **current_data()['dependencies']}[name].encode()
            return old_git(command, **kwargs)
        return source, commits, git, state

    def test_native_preinit_calls_and_dependency_mutation(self):
        from tests.test_susfs_read_context import adapter
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, commits, git, _ = self.fixture(root)
            before = (root / 'kernel/common/fs/exec.c').read_bytes()
            with mock.patch.object(module.subprocess, 'check_output', side_effect=git):
                record = module.integrate(root, *commits, source=source, family='android15')
                self.assertEqual((root / 'kernel/common/fs/exec.c').read_text(), hide.android15_exec_consumer(before.decode(), source=source))
                self.assertNotIn(b'#define KSU_NO_PREINIT', before)
                self.assertEqual(before.count(b'ksu_setup_preinit_file('), 2)
                self.assertEqual(before.count(b'ksu_preinit_handle_post_execveat('), 2)
                for name in hide.A15_CURRENT_DEPENDENCIES:
                    if current_data()['dependency_modes'][name] == '120000':
                        continue
                    path = root / 'kernel/BakaSU' / name
                    original = path.read_bytes()
                    path.write_bytes(original + b'/* incompatible dependency */')
                    with self.subTest(name=name), self.assertRaisesRegex(hide.CompatibilityError, 'native init dependency'):
                        module.verify(root, *commits, source=source, family='android15')
                    path.write_bytes(original)
                self.assertEqual(module.verify(root, *commits, source=source, family='android15'), record)

    def test_native_dependency_object_mismatch_rejects_before_writes(self):
        from tests.test_susfs_read_context import adapter
        module = adapter()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, commits, git, _ = self.fixture(root)
            before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
            for name in hide.A15_CURRENT_DEPENDENCIES:
                def changed_object(command, **kwargs):
                    raw = git(command, **kwargs)
                    if (Path(command[2]).name == 'BakaSU'
                            and command[3:] == ['show', commits[2] + ':' + name]):
                        return raw + b'/* incompatible object */'
                    return raw
                with self.subTest(name=name), mock.patch.object(
                        module.subprocess, 'check_output', side_effect=changed_object):
                    with self.assertRaisesRegex(hide.CompatibilityError, 'native init dependency'):
                        module.integrate(root, *commits, source=source, family='android15')
                self.assertEqual({p: p.read_bytes() for p in root.rglob('*') if p.is_file()}, before)


class CurrentLifecycleTests(Android15Fixture, unittest.TestCase):
    def test_pending_frozen_unchanged(self):
        self.root_source = current_source()
        (self.root / 'build-gki-5.10.sh').write_text(historical_build())
        sibling = (self.root / 'build-gki-5.10.sh').read_bytes()
        plan, profile = self.apply()
        self.assertEqual(profile['kernelsu_identity']['commit'], hide.A15_CURRENT)
        self.assertEqual(profile['kernelsu_identity']['version'], 35252)
        self.assertEqual(refresh.calibration_state(profile), 'pending')
        with self.assertRaisesRegex(ValueError, 'ordinary build rejects pending'):
            bakasu_baseline.validate_record(self.root, 'android15-6.6', allow_pending=False)
        # Existing explicit synthetic test calibration, never an artifact claim.
        result = self.calibration(profile)
        digest = refresh.sha256_bytes(self.plan_path.read_bytes())
        approval = self.plan_path.with_name('android15-6.6-component-refresh-approval.json')
        refresh.freeze_calibration(self.cfg, result, self.plan_path, approval,
                                   'a'*40, '123', '1', 'fixture', digest)
        self.data = json.loads(self.cfg.read_text())
        self.assertEqual(refresh.calibration_state(self.data), 'frozen')
        refresh.validate_plan(plan, self.data, applied=True)
        bakasu_workflow.bound_plan(self.root, self.data, 'a'*40, digest, True)
        bakasu_baseline.validate_record(self.root, 'android15-6.6', allow_pending=False)
        self.patch(refresh, 'ls_remote', lambda url, ref: self.data['selected_head_commit'] if url == refresh.COMMON_URL
                   else self.data['manifest_head'] if url == refresh.MANIFEST_URL
                   else next(self.data['dependencies'][name] for name, meta in refresh.COMPONENTS.items() if meta['url'] == url))
        self.patch(refresh, 'git_text', lambda repo, *args: '1'*40 if args[0] == 'rev-parse'
                   else 'unchanged fixture' if args[0] == 'log' else '')
        noop_path = self.root / 'noop.json'
        noop = refresh.discover(self.cfg, self.root/'noop-audit', noop_path)
        self.assertFalse(noop['changes_detected'])
        self.assertFalse(noop['calibration_required'])
        before = self.cfg.read_bytes()
        self.assertFalse(refresh.apply_plan(self.cfg, self.plan_path, noop))
        self.assertEqual(self.cfg.read_bytes(), before)
        bakasu_workflow.bound_plan(self.root, self.data, 'a'*40,
                                  refresh.sha256_bytes(noop_path.read_bytes()), False, plan_path=noop_path)
        self.assertEqual((self.root / 'build-gki-5.10.sh').read_bytes(), sibling)
