"""Run830 immutable source regression; network and calibration are offline fixtures."""
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import _disk_scratch
from tests import test_susfs_current_pair as previous
from tests.bakasu_producer_fixture import Android15Fixture, root_observation
from tests.test_bakasu_preinit_correction import image
from tools import bakasu_baseline, bakasu_contract, bakasu_workflow
from tools import refresh_android15_6_6_components as refresh
from tools import refresh_source_contract
from tools import selinux_hide_compat as hide, susfs_current_pair as pair
from tools import susfs_read_context as read, susfs_source_context as context

ROOT = Path(__file__).resolve().parents[1]
CAPTURE = ROOT / 'tests/fixtures/android15-run830-source.json.gz'


def retained():
    record = json.loads(gzip.decompress(CAPTURE.read_bytes()))
    original = (json.dumps(record['plan'], indent=2, sort_keys=True) + '\n').encode()
    if hashlib.sha256(original).hexdigest() != record['retained_plan_sha256']:
        raise AssertionError('retained original run830 plan changed')
    return record


def data():
    captured = retained()
    result = json.loads(gzip.decompress(previous.FIXTURE.read_bytes()))
    result.update({key: captured[key] for key in ('susfs_commit', 'common_commit', 'bakasu_commit')})
    result['susfs']['fs/susfs.c'] = captured['worker']
    # Reuse bytes only after checking every selected Git blob's identity. These
    # are captures from the selected commits, not relabeled historical evidence.
    for repo, files in (
        ('common', result['base']),
        ('susfs', {context.PATCH_PATH: result['patch'],
                   **{'kernel_patches/' + n: t for n, t in result['susfs'].items()}}),
    ):
        assert set(files) == set(captured['objects'][repo])
        for name, text in files.items():
            raw = text.encode()
            evidence = captured['objects'][repo][name]
            assert evidence == dict(mode='100644', sha256=hashlib.sha256(raw).hexdigest(),
                blob=hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()), name
    assert result['source'] == captured['plan']['root_selection']['source']
    return result


class Run830IntegrationTests(unittest.TestCase):
    @staticmethod
    def fixture(root):
        return previous.fixture(root, data())

    # Same mutation oracles exercise both selected and historical input pairs.
    test_dependency_mutations = previous.CurrentPairTests.test_new_dependencies_mutations_reject_atomically_and_after_integration
    test_missing_priority_hooks = previous.CurrentPairTests.test_priority_hooks_cannot_be_absent_before_or_after_integration
    test_consumer_guards = previous.CurrentPairTests.test_new_consumer_requires_exact_pair_and_full_bytes

    def test_selected_sources_roundtrip_and_all_evidence_readers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = self.fixture(root)
            self.assertEqual(commits, (pair.REFRESH_SUSFS, pair.REFRESH_COMMON, pair.BAKA))
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                record = read.integrate(root, *commits, source=source, family='android15')
                self.assertEqual(len(record['selinux']), 13)
                self.assertEqual(read.integrate(root, *commits, source=source, family='android15'), record)
                self.assertEqual(read.verify(root, *commits, source=source, family='android15'), record)
                context.load_evidence(root, *commits[:2])
                for family in ('android15', None):
                    self.assertEqual(bakasu_contract.load_source_evidence(root, source=source, family=family),
                                     json.loads((root/'bakasu-source.json').read_text()))
                worker = root/'kernel/common/fs/susfs.c'
                self.assertEqual(worker.read_text().count('synchronize_rcu();'),
                                 retained()['worker'].count('synchronize_rcu();'))
                self.assertIn('generation != susfs_priority_app_strings_generation', worker.read_text())
                self.assertIn('schedule_work(&susfs_priority_app_strings_work)', worker.read_text())
                priority = worker.read_text().split('static void susfs_priority_app_strings_worker(', 1)[1]
                self.assertNotIn('kthread_run(', priority.split('/*\n * Lockless lookup', 1)[0])
                worker.write_text(worker.read_text() + pair.IDENTITY_MARKER)
                self.assertEqual(read.verify(root, *commits, source=source, family='android15'), record)

    def test_mixed_or_unknown_pairs_reject_before_object_reads(self):
        source = data()['source']
        for susfs, common in ((pair.SUSFS, pair.REFRESH_COMMON),
                              (pair.REFRESH_SUSFS, pair.COMMON),
                              ('f'*40, pair.REFRESH_COMMON),
                              (pair.REFRESH_SUSFS, 'f'*40)):
            with self.subTest(susfs=susfs, common=common), mock.patch.object(subprocess, 'check_output') as git:
                with self.assertRaisesRegex(hide.CompatibilityError, 'SUSFS/common identity'):
                    hide.integrate_android15(Path('.'), susfs, common, source)
                git.assert_not_called()
        with self.assertRaises(ValueError):
            pair.adapt_priority(retained()['worker'])  # Old pin cannot accept new worker.
        old = json.loads(gzip.decompress(previous.FIXTURE.read_bytes()))['susfs']['fs/susfs.c']
        with self.assertRaises(ValueError):
            pair.adapt_priority(old, susfs_commit=pair.REFRESH_SUSFS)

    def test_immutable_selected_objects_cannot_differ_from_local_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = self.fixture(root)
            before = image(root)
            for repo, name in (('susfs4ksu', 'kernel_patches/fs/susfs.c'),
                               ('common', 'security/selinux/hooks.c'),
                               ('common', 'block/ioprio.c'), ('common', 'kernel/sys.c')):
                def changed(command, **kwargs):
                    raw = git(command, **kwargs)
                    if (Path(command[2]).name == repo and command[3] == 'show'
                            and command[4].endswith(':' + name)):
                        return raw + b'/* incompatible object */'
                    return raw
                with self.subTest(repo=repo, name=name), mock.patch.object(
                        subprocess, 'check_output', side_effect=changed):
                    with self.assertRaises((ValueError, hide.CompatibilityError)):
                        read.integrate(root, *commits, source=source, family='android15')
                self.assertEqual(image(root), before)

    def test_source_finish_reproves_selected_integration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = self.fixture(root)
            manifest = root/'manifest.xml'
            manifest.write_text(retained()['plan']['source_transition']['resolved_manifest_xml'])
            projects = refresh_source_contract.source_projects(manifest)
            (root/'source-inputs.json').write_text(json.dumps(dict(
                manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(), projects=projects)))
            for name in ('kernel/common', 'kernel/build/kernel', 'kernel/BakaSU', 'susfs4ksu'):
                (root/name/'.git').mkdir(parents=True)
            (root/'bakasu-pin-integrity.json').write_text(json.dumps(dict(
                schema_version=1, policy='frozen-immutable-pins', phases=['pre_build'],
                identity=retained()['plan']['kernelsu'])))
            workspace = root/'workspace'
            workspace.mkdir()
            from tests.bakasu_producer_fixture import historical_workspace
            historical_workspace(workspace)
            profile_path = workspace/bakasu_workflow.PROFILE
            profile = json.loads(profile_path.read_text())
            plan = retained()['plan']
            profile['dependencies']['bakasu'] = plan['kernelsu']['commit']
            profile['kernelsu_identity'] = plan['kernelsu']
            profile_path.write_text(json.dumps(profile))
            (workspace/bakasu_workflow.PLAN).write_text(json.dumps(plan))
            # Only repository enumeration/transport are synthetic in this finish
            # fixture. Integration and every source-evidence validator are real.
            def transport(command, **kwargs):
                if command[0] == 'git':
                    if command[3] in ('diff', 'ls-files'):
                        return b''
                    if Path(command[2]) == root/'kernel/build/kernel':
                        return next(p['commit'] for p in projects if p['path'] == 'build/kernel')
                    if command[3:] == ['rev-parse', 'HEAD'] and kwargs.get('text'):
                        return git(command, **kwargs).decode()
                return git(command, **kwargs)
            with mock.patch.object(subprocess, 'check_output', side_effect=transport):
                record = read.integrate(root, *commits, source=source, family='android15')
                refresh_source_contract.finish(manifest, root, workspace=workspace, family='android15')
                finished = json.loads((root/'source-integration.json').read_text())
                self.assertFalse(finished['compilation_performed'])
                self.assertTrue(finished['repositories'])
                self.assertTrue(all(set(item) == {'commit', 'diff_sha256', 'untracked_sha256'}
                                    for item in finished['repositories'].values()))
                self.assertEqual(finished['susfs_read_context'], record)
                worker = root/'kernel/common/fs/susfs.c'
                worker.write_text(worker.read_text() + '/* incompatible */')
                with self.assertRaises(ValueError):
                    refresh_source_contract.finish(manifest, root, workspace=workspace, family='android15')


class Run830LifecycleTests(unittest.TestCase):
    calibration = Android15Fixture.calibration

    def test_exact_plan_apply_pending_source_consumers_and_synthetic_freeze(self):
        capture = retained(); plan = capture['plan']
        with tempfile.TemporaryDirectory() as directory:
            self.root = Path(directory)/'candidate'
            self.root.mkdir()
            profile = json.loads((ROOT/'tests/fixtures/android15-run830-base-profile.json').read_text())['profile']
            nomount = json.loads((ROOT/'.github/config/nomount.json').read_text())
            paths = [bakasu_workflow.PROFILE, bakasu_workflow.PLAN,
                     'reproducibility/android15-6.6-component-refresh-approval.json',
                     '.github/config/nomount.json', '.github/config/susfs-patches.json',
                     profile['resolved_manifest']['path']]
            for name in paths:
                target = self.root/name; target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT/name, target)
            shutil.copyfile(ROOT/'tests/fixtures/android15-migration-resolved-manifest.xml', self.root/profile['resolved_manifest']['path'])
            # Own the retained plan's pre-apply source and component tuple.
            profile['dependencies'] = {key: item['old'] for key,item in plan['components'].items()}
            from tools import bakasu_contract
            profile['kernelsu_identity'] = plan['kernelsu']
            # These lifecycle observations are explicitly synthetic. Preserve the immutable
            # historical source tuple while exercising the current toolchain contract.
            from tools.zyc18_toolchain import EXPECTED
            profile['official_toolchain'] = dict(EXPECTED)
            plan['official_toolchain'] = dict(EXPECTED)
            plan['policy']['toolchain'] = 'immutable-experimental-zyc-clang-18.0.0git-20240124-fulllto'
            profile.update(bakasu_contract.review_metadata())
            for key,value in profile.items():
                if key in plan['source_transition']['target_boundary']:
                    plan['source_transition']['target_boundary'][key] = value
            plan['source_transition']['target_boundary'] = refresh.validated_source_target_boundary(profile, plan['source_transition'])
            plan['recalibration_requested'] = True
            profile['candidate_calibration'] = refresh.pending_calibration()
            (self.root/bakasu_workflow.PROFILE).write_text(json.dumps(profile))
            (self.root/'.github/config/nomount.json').write_text(json.dumps(plan['nomount']['old']))
            from tests.nomount_fixture import bind_module_cache
            bind_module_cache(self, self.root)
            self.cfg = self.root/bakasu_workflow.PROFILE
            self.plan_path = self.root/bakasu_workflow.PLAN
            self.plan_path.write_text(json.dumps(plan))
            assets = Path(directory)/'assets'; assets.mkdir()
            asset = plan['nomount']['new']
            # Retained original NoMount module, validated by production asset_bytes.
            # Portable fixture runs obtain it explicitly from the retained evidence.
            import os
            asset_path = os.environ.get('GKI_RUN830_ASSET')
            if not asset_path:
                self.skipTest('set GKI_RUN830_ASSET to retained run830 NoMount module')
            shutil.copyfile(asset_path, assets/Path(asset['module_asset_path']).name)
            with mock.patch.object(refresh, 'NOMOUNT_CONTRACT', self.root/'.github/config/nomount.json'), \
                    mock.patch.object(refresh.nomount_refresh, 'reprove_snapshot'), \
                    mock.patch.object(refresh.refresh_source_contract, 'reprove_droidspaces'), \
                    root_observation(refresh, selection=plan['root_selection']):
                self.assertTrue(refresh.apply_plan(self.cfg, self.plan_path, plan, asset_dir=assets))
                bind_module_cache(self, self.root)
                digest = refresh.sha256_bytes(self.plan_path.read_bytes())
                self.assertEqual(json.loads(self.plan_path.read_text()), plan)
                pending = json.loads(self.cfg.read_text())
                self.assertEqual(refresh.calibration_state(pending), 'pending')
                refresh.validate_plan(plan, pending, applied=True)
                with self.assertRaisesRegex(ValueError, 'ordinary build rejects pending'):
                    bakasu_baseline.validate_record(self.root, 'android15-6.6', allow_pending=False)
                sources = Path(directory)/'sources'; sources.mkdir()
                source, commits, git = previous.fixture(sources, data())
                self.assertEqual(bakasu_contract.selected_source(self.root, 'android15'), source)
                with mock.patch.object(subprocess, 'check_output', side_effect=git):
                    record = read.integrate(sources, *commits, source=source, family='android15')
                    self.assertEqual(read.verify(sources, *commits, source=source, family='android15'), record)
                    bakasu_contract.load_source_evidence(sources, source=source, family='android15')
                # Explicitly synthetic compiled-config evidence exercises freeze;
                # no kernel build or real calibration is claimed by this fixture.
                result = self.calibration(pending)
                approval = self.plan_path.with_name('android15-6.6-component-refresh-approval.json')
                refresh.freeze_calibration(self.cfg, result, self.plan_path, approval,
                                           'a'*40, '123', '1', 'fixture', digest)
                frozen = json.loads(self.cfg.read_text())
                self.assertEqual(refresh.calibration_state(frozen), 'frozen')
                refresh.validate_plan(plan, frozen, applied=True)
                bakasu_workflow.bound_plan(self.root, frozen, plan['base_repository_commit'], digest, True)
                bakasu_baseline.validate_record(self.root, 'android15-6.6', allow_pending=False)
