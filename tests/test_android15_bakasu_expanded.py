"""Retained real upstream closure; transport and compiled calibration are fixtures."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import _disk_scratch
from tests.test_android12_bakasu_source import source as expanded_source
from tests import test_android15_run830_integration as legacy
from tests import test_susfs_current_pair as previous
from tests.bakasu_producer_fixture import Android15Fixture
from tests.test_bakasu_preinit_correction import image, run_exec_harness
from tools import bakasu_source as baka, bakasu_contract as contract
from tools import bakasu_baseline, bakasu_workflow, refresh_source_contract
from tools import refresh_android15_6_6_components as refresh
from tools import susfs_read_context as read
from tools import selinux_hide_compat as hide


def data():
    result = legacy.data()
    source = expanded_source()
    result.update(source=source, bakasu_commit=source['identity']['commit'])
    result['baka'] = {n: source['files'][n] for n in result['baka'] if n in source['files']}
    result['native'] = dict(dependencies={n: t for n, t in source['files'].items()
                                        if n not in baka.SOURCE_PATHS},
                            dependency_modes=source['modes'])
    return result


class ExpandedIntegrationTests(unittest.TestCase):
    def test_full_integration_and_every_reader(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, commits, git = previous.fixture(root, data())
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                record = read.integrate(root, *commits, source=source, family='android15')
                self.assertEqual(read.integrate(root, *commits, source=source, family='android15'), record)
                self.assertEqual(read.verify(root, *commits, source=source, family='android15'), record)
                for family in ('android15', None):
                    proof = contract.load_source_evidence(root, source=source, family=family)
                    self.assertEqual(proof['upstream_source_sha256'], source['hashes'])
                for name in ('kernel/infra/btf_parser.c', 'kernel/infra/btf_parser.h',
                             'kernel/selinux/inode.c', 'kernel/selinux/selinux.h'):
                    self.assertEqual((root/'kernel/BakaSU'/name).read_text(), source['files'][name])
            consumer = (root/'kernel/common/fs/exec.c').read_text()
            producer = (root/'kernel/BakaSU/kernel/preinit/preinit.c').read_text()
            self.assertEqual(run_exec_harness(root, consumer, producer).returncode, 0)
            self.assertIn('susfs_parse_priority_app_strings();',
                          (root/'kernel/BakaSU/kernel/manager/throne_tracker.c').read_text())
            self.assertIn('susfs_set_priority_uid_filter(arg);',
                          (root/'kernel/BakaSU/kernel/supercall/dispatch.c').read_text())

    def test_every_dependency_local_and_git_tamper_rejects_atomically(self):
        for integrated in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, commits, git = previous.fixture(root, data())
                with mock.patch.object(subprocess, 'check_output', side_effect=git):
                    if integrated:
                        read.integrate(root, *commits, source=source, family='android15')
                    for name in source['files']:
                        if name in baka.SOURCE_PATHS:
                            continue
                        path = root/'kernel/BakaSU'/name
                        if path.is_symlink():
                            original = path.readlink()
                            path.unlink(); path.symlink_to('unsupported')
                        else:
                            original = path.read_bytes(); path.write_bytes(original + b'/* tamper */')
                        before = image(root)
                        with self.subTest(integrated=integrated, name=name), self.assertRaises((ValueError, hide.CompatibilityError)):
                            hide.integrate_android15(root, *commits[:2], source, verify=integrated)
                        self.assertEqual(image(root), before)
                        if path.is_symlink():
                            path.unlink(); path.symlink_to(original)
                        else:
                            path.write_bytes(original)
                for name in ('kernel/selinux/inode.c', 'kernel/selinux/selinux.h', 'kernel/core/init.c'):
                    def changed(command, **kwargs):
                        raw = git(command, **kwargs)
                        return raw + b'/* wrong object */' if command[-1] == commits[2] + ':' + name else raw
                    before = image(root)
                    with mock.patch.object(subprocess, 'check_output', side_effect=changed), self.assertRaises((ValueError, hide.CompatibilityError)):
                        hide.integrate_android15(root, *commits[:2], source, verify=integrated)
                    self.assertEqual(image(root), before)

    def test_old_new_selections_and_incomplete_mixed_tampered_rejection(self):
        for source in (legacy.data()['source'], expanded_source()):
            paths = baka.SOURCE_PATHS[:2]
            after = baka.transform(*(source['files'][n] for n in paths), source=source)
            proof = {n: dict(before_sha256=source['hashes'][n],
                            after_sha256=hashlib.sha256(t.encode()).hexdigest()) for n, t in zip(paths, after)}
            if 'modes' in source:
                proof.update(upstream_source_sha256=source['hashes'], upstream_source_modes=source['modes'])
            selected = dict(family='android15-6.6', source=source, identity=contract.identity(source=source),
                            component=dict(name='BakaSU', url=refresh_source_contract.BAKASU_URL,
                                           ref='refs/heads/main', old=hide.A15_CURRENT,
                                           new=source['identity']['commit'],
                                           relation='unchanged' if source['identity']['commit'] == hide.A15_CURRENT else 'forward'),
                            transformation=proof)
            contract.validate_selection(selected, 'android15')
            for name in source['files']:
                bad = copy.deepcopy(selected)
                del bad['source']['files'][name]; del bad['source']['hashes'][name]
                with self.assertRaises((ValueError, KeyError)):
                    contract.validate_selection(bad, 'android15')
            if 'modes' not in source:
                continue
            for name in source['files']:
                for rehash in (False, True):
                    bad = copy.deepcopy(selected)
                    bad['source']['files'][name] += '\n'
                    if rehash:
                        bad['source']['hashes'][name] = hashlib.sha256(bad['source']['files'][name].encode()).hexdigest()
                    with self.assertRaises(ValueError):
                        contract.validate_selection(bad, 'android15')
            bad = copy.deepcopy(selected)
            for name in ('kernel/Kbuild', 'kernel/selinux/selinux.h'):
                old = legacy.data()
                text = old['source']['files'].get(name, old['baka'].get(name))
                bad['source']['files'][name] = text
                bad['source']['hashes'][name] = hashlib.sha256(text.encode()).hexdigest()
            with self.assertRaises(ValueError): contract.validate_selection(bad, 'android15')

    def test_actual_retained_git_objects_produce_both_family_selections(self):
        repository = os.environ.get('GKI_BAKASU_AUDIT_REPOSITORY')
        if not repository:
            self.skipTest('set GKI_BAKASU_AUDIT_REPOSITORY to complete retained upstream audit')
        def git(repo, *args):
            return subprocess.check_output(['git', f'--git-dir={repo}', *args], text=True).strip()
        for family in ('android12-5.10', 'android15-6.6'):
            result = refresh_source_contract.bakasu_snapshot(Path(repository), hide.A15_CURRENT,
                expanded_source()['identity']['commit'], family, git, _disk_scratch.ROOT)
            self.assertEqual(result['source'], expanded_source())
            contract.validate_selection(result, 'android12' if family.startswith('android12') else 'android15')


class ExpandedLifecycleTests(Android15Fixture, unittest.TestCase):
    def test_apply_integration_pending_freeze_and_bound_handoff(self):
        # Own the exact retained seven-file starting selection and current pin.
        old = legacy.retained()['plan']
        self.plan_path.write_text(json.dumps(old))
        self.data['kernelsu_identity'] = old['kernelsu']
        self.data['dependencies']['bakasu'] = old['kernelsu']['commit']
        self.cfg.write_text(json.dumps(self.data))
        self.root_source = expanded_source()
        plan, pending = self.apply()
        self.assertEqual(plan['root_selection']['component']['old'], hide.A15_CURRENT)
        self.assertEqual(contract.selected_source(self.root, 'android15'), expanded_source())
        bakasu_baseline.validate_record(self.root, 'android15-6.6', allow_pending=True)
        with self.assertRaisesRegex(ValueError, 'ordinary build rejects pending'):
            bakasu_baseline.validate_record(self.root, 'android15-6.6', allow_pending=False)
        sources = self.root/'sources'; sources.mkdir()
        source, commits, git = previous.fixture(sources, data())
        with mock.patch.object(subprocess, 'check_output', side_effect=git):
            record = read.integrate(sources, *commits, source=source, family='android15')
            self.assertEqual(read.verify(sources, *commits, source=source, family='android15'), record)
            contract.load_source_evidence(sources, source=source, family='android15')
        # Emit from the actual integrated fixture, with synthetic compiled bytes.
        from tools import gki_6_6_contract as gki
        inventory = self.root/'inventory.json'
        inventory.write_text(json.dumps(dict(config_sha256='e'*64, build_identity=
            gki.observed_build_identity(pending, pending['build_identity']['kernel_release'],
                                       gki.wild_build_epoch(pending), 'a'*40))))
        payload = self.root/'Image.fixture'; payload.write_bytes(b'NOT A KERNEL: synthetic calibration fixture')
        result = self.root/'calibration.fixture.json'
        (sources/'bakasu-pin-integrity.json').write_text(json.dumps(dict(schema_version=1,
            policy='frozen-immutable-pins', identity=plan['kernelsu'],
            phases=['pre_build', 'post_compile', 'pre_package'])))
        digest = refresh.sha256_bytes(self.plan_path.read_bytes())
        def transport(command, **kwargs):
            if command == ['git', '-C', str(self.root), 'rev-parse', 'HEAD']:
                return 'a'*40
            return git(command, **kwargs)
        with mock.patch.dict(os.environ, GKI_REFRESH_PLAN_FILE=str(self.plan_path),
                             GKI_REFRESH_PLAN_SHA256=digest, GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1'), \
                mock.patch.object(subprocess, 'check_output', side_effect=transport):
            bakasu_workflow.emit(self.root, sources, inventory, payload, result)
        approval = self.plan_path.with_name('android15-6.6-component-refresh-approval.json')
        original = result.read_bytes()
        before = self.cfg.read_bytes(), approval.read_bytes()
        tampered = json.loads(original)
        tampered['bakasu_source'] = old['bakasu_source']
        result.write_text(json.dumps(tampered))
        with self.assertRaises(refresh.RefreshError):
            refresh.freeze_calibration(self.cfg, result, self.plan_path, approval,
                                       'a'*40, '123', '1', 'fixture', digest)
        self.assertEqual((self.cfg.read_bytes(), approval.read_bytes()), before)
        result.write_bytes(original)
        refresh.freeze_calibration(self.cfg, result, self.plan_path, approval,
                                   'a'*40, '123', '1', 'fixture', digest)
        frozen = json.loads(self.cfg.read_text())
        refresh.validate_plan(plan, frozen, applied=True)
        bakasu_workflow.bound_plan(self.root, frozen, plan['base_repository_commit'], digest, True)
        bakasu_baseline.validate_record(self.root, 'android15-6.6', allow_pending=False)


if __name__ == '__main__': unittest.main()
