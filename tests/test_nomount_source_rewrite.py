"""Exact reviewed identities; transport fixtures, never a synthetic rewrite approval.

Set NOMOUNT_REWRITE_MODULE to the separately downloaded exact upstream ZIP for
producer/download tests; NOMOUNT_REWRITE_49BE79A_MODULE and
NOMOUNT_REWRITE_E5FE8A7_MODULE select the subsequent exact ZIPs.
No module binary is published as a test artifact.
"""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from tests import _disk_scratch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from tools import nomount_contract as contract
from tools import nomount_refresh as refresh

DISCOVER = refresh.discover
LIVE = refresh.assert_transition_live
REPROVE = refresh.reprove_snapshot


class SharedObservationTests(unittest.TestCase):
    def module(self, pair):
        return SimpleNamespace(nomount_refresh=refresh, nomount_identity=lambda: pair,
                               ls_remote=mock.Mock(return_value='unrelated remote'))

    def test_historical_and_current_records_reprove_and_preserve_tip_controls(self):
        from tests.nomount_fixture import approved_snapshot_pair, nomount_observation
        for pair, head in ((approved_snapshot_pair(), refresh.CROWDIN_HEAD),
                           *((contract.reviewed_source_rewrite(head)['new'], head) for head in contract.REVIEWED_REWRITES)):
            module = self.module(pair)
            transition = dict(old=pair, new=pair, audit=None)
            if head == refresh.CROWDIN_HEAD:
                transition['freshness'] = copy.deepcopy(refresh.SNAPSHOT_FRESHNESS)
            with self.subTest(head=head), nomount_observation(module) as observation:
                self.assertEqual(observation.pair, pair)
                self.assertEqual(module.ls_remote('other', 'ref'), 'unrelated remote')
                REPROVE(transition, module.ls_remote)
                with self.assertRaises(KeyError):
                    refresh.api('unknown/record')
                with nomount_observation(module, 'f'*40) as nested:
                    self.assertIs(nested, observation)
                    with self.assertRaises(contract.ContractError):
                        REPROVE(transition, module.ls_remote)
                REPROVE(transition, module.ls_remote)

    def test_unknown_and_malformed_pairs_refused(self):
        from tests.nomount_fixture import approved_snapshot_pair, nomount_observation
        for original in (approved_snapshot_pair(), *(contract.reviewed_source_rewrite(head)['new'] for head in contract.REVIEWED_REWRITES)):
            for field, value in (('commit', 'f'*40), ('module_asset_size', 1)):
                pair = copy.deepcopy(original)
                pair[field] = value
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'unknown or malformed'):
                    with nomount_observation(self.module(pair)):
                        self.fail('invalid pair accepted')

    def test_current_records_are_exact_and_malformed_proof_is_rejected(self):
        from tests.nomount_fixture import SnapshotObservation
        observation = SnapshotObservation()
        self.addCleanup(observation.doCleanups)
        observation.setUp(contract.reviewed_source_rewrite()['new'])
        recorded = json.loads((ROOT/'tests/fixtures/nomount-reviewed-source-rewrite-api.json').read_text())
        self.assertEqual(observation.responses, recorded)
        comparison = next(path for path in recorded if path.startswith('compare/'))
        observation.responses[comparison]['ahead_by'] += 1
        pair = observation.pair
        with self.assertRaises(contract.ContractError):
            REPROVE(dict(old=pair, new=pair, audit=None), lambda *_: observation.observed_head)


class ReviewedRewriteTests(unittest.TestCase):
    head = contract.REVIEWED_REWRITE_HEAD
    module_env = 'NOMOUNT_REWRITE_MODULE'
    version_codes = {'old': 585, 'new': 578}

    def setUp(self):
        self.evidence = contract.reviewed_source_rewrite(self.head)
        self.old, self.new = self.evidence['old'], self.evidence['new']
        record = contract.REVIEWED_REWRITES[self.head][0]
        self.responses = json.loads((ROOT / 'tests/fixtures' / (record.stem + '-api.json')).read_text())
        patch = mock.patch.object(refresh, 'api', side_effect=lambda path: copy.deepcopy(self.responses[path]))
        self.api = patch.start()
        self.addCleanup(patch.stop)
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def payload(self):
        path = os.environ.get(self.module_env)
        if not path:
            self.skipTest(self.module_env + ' must name the exact downloaded ZIP')
        path = Path(path)
        contract.verify_module_asset(self.new, path)
        return path.read_bytes()

    def old_workspace(self):
        workspace = self.root / 'old-workspace'
        config = workspace / '.github/config/nomount.json'
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps(self.old))
        from tests.nomount_fixture import module_asset, bind_module_cache
        source = module_asset(self.old)
        asset = workspace / self.old['module_asset_path']
        asset.parent.mkdir(parents=True)
        asset.write_bytes(source.read_bytes())
        bind_module_cache(self, workspace)
        return workspace

    def test_exact_persisted_evidence_and_rollback_pair(self):
        transition = json.loads(json.dumps(self.evidence))
        self.assertTrue(refresh.validate_transition(transition, self.old))
        self.assertTrue(refresh.validate_transition(transition, self.new, applied=True))
        self.assertEqual(transition['audit']['comparison']['status'], 'diverged')
        self.assertEqual(transition['audit']['version_code_change'], self.version_codes)
        self.assertNotEqual(transition['audit']['comparison']['merge_base_commit']['sha'], self.old['commit'])
        before, after = [{e['path']: e for e in transition['audit']['inventories'][s]} for s in ('old', 'new')]
        self.assertEqual(before.keys(), after.keys())
        self.assertEqual(sorted(p for p in before if before[p]['type'] == 'blob' and before[p] != after[p]),
                         transition['audit']['changed_paths'])
        REPROVE(transition, lambda *_: self.new['commit'])

    def test_persisted_partial_rewrite_and_tuple_tampering_rejected(self):
        changes = [(['old', 'commit'], 'f'*40), (['old', 'kernel_source_tree'], 'f'*40),
                   (['old', 'module_asset_sha256'], 'f'*64), (['new', 'kernel_source_tree'], 'f'*40),
                   (['new', 'module_build', 'artifact_id'], 1),
                   (['new', 'module_build', 'run_id'], 1),
                   (['new', 'module_asset_sha256'], 'f'*64),
                   (['new', 'module_properties', 'versionCode'], str(self.version_codes['new'] + 1)),
                   (['audit', 'comparison', 'merge_base_commit'], {'sha': 'f'*40}),
                   (['audit', 'comparison', 'commits'], []),
                   (['audit', 'old_root_tree'], 'f'*40), (['audit', 'new_root_tree'], 'f'*40),
                   (['audit', 'changed_paths'], ['kernel/src/nomount.c']),
                   (['audit', 'comparison', 'ahead_by'], 14), (['audit', 'comparison', 'behind_by'], 0),
                   (['audit', 'comparison', 'status'], 'ahead'), (['audit', 'inventories'], {}),
                   (['audit'], None)]
        for keys, value in changes:
            bad = copy.deepcopy(self.evidence)
            target = bad
            for key in keys[:-1]: target = target[key]
            target[keys[-1]] = value
            with self.subTest(keys=keys), self.assertRaises(contract.ContractError):
                refresh.validate_transition(bad, self.old)
        bad = copy.deepcopy(self.evidence)
        bad['new'] = self.old
        with self.assertRaises(contract.ContractError):
            refresh.validate_transition(bad, self.old)
        with self.assertRaises(contract.ContractError):
            refresh.validate_transition(self.evidence, self.old, applied=True)

    def test_reproof_rejects_source_count_run_and_artifact_mutation(self):
        comparison = next(k for k in self.responses if k.startswith('compare/'))
        tree = f"git/trees/{self.evidence['audit']['new_root_tree']}?recursive=1"
        run = f"actions/runs/{self.new['module_build']['run_id']}"
        artifacts = run + '/artifacts?per_page=100'
        mutations = [(comparison, lambda o: o.update(ahead_by=14)),
                     (comparison, lambda o: o.update(behind_by=19)),
                     (comparison, lambda o: o.update(total_commits=12)),
                     (tree, lambda o: o.update(sha='f'*40)),
                     (tree, lambda o: o.update(truncated=True)),
                     (tree, lambda o: o['tree'].pop()),
                     (tree, lambda o: o['tree'][0].update(path='unexpected')),
                     (tree, lambda o: o['tree'][0].update(sha='f'*40)),
                     (tree, lambda o: o['tree'][0].update(mode='100755')),
                     (run, lambda o: o.update(id=1)),
                     (run, lambda o: o.update(head_sha=self.old['commit'])),
                     (run, lambda o: o.update(conclusion='failure')),
                     (run, lambda o: o.update(head_branch='master')),
                     (run, lambda o: o.update(path='wrong.yml')),
                     (run, lambda o: o.update(repository={'full_name': 'wrong/repo'})),
                     (comparison, lambda o: o.update(commits=[])),
                     (comparison, lambda o: o.update(merge_base_commit={'sha': 'f'*40})),
                     (artifacts, lambda o: o.update(total_count=0))]
        artifact_index = next(i for i,a in enumerate(self.responses[artifacts]['artifacts'])
                              if a['id'] == self.new['module_build']['artifact_id'])
        for field, value in (('id', 1), ('expired', True), ('digest', 'sha256:'+'f'*64), ('size_in_bytes', 1)):
            mutations.append((artifacts, lambda o, f=field, v=value: o['artifacts'][artifact_index].update({f:v})))
        for index, (path, mutate) in enumerate(mutations):
            original = copy.deepcopy(self.responses[path])
            mutate(self.responses[path])
            with self.subTest(index=index), self.assertRaises(contract.ContractError):
                REPROVE(self.evidence, lambda *_: self.new['commit'])
            self.responses[path] = original

    def test_unchanged_pair_cli_and_tip_races_still_reprove(self):
        unchanged = {'old': self.new, 'new': self.new, 'audit': None}
        for transition in (self.evidence, unchanged):
            self.assertIsNone(REPROVE(transition, lambda *_: self.new['commit']))
            for tips in (['f'*40], [self.new['commit'], 'f'*40]):
                with self.subTest(tips=tips), self.assertRaises(contract.ContractError):
                    REPROVE(transition, mock.Mock(side_effect=tips))
        workspace = self.old_workspace()
        config = workspace / '.github/config/nomount.json'
        config.write_text(json.dumps(self.new))
        (workspace / self.new['module_asset_path']).write_bytes(self.payload())
        self.assertEqual(DISCOVER(workspace, self.root, lambda *_: self.new['commit']), unchanged)
        from tools import remote_branch as remote
        with mock.patch.object(sys, 'argv', ['nomount_refresh.py', '--contract', str(config), '--live', self.new['commit']]), \
                mock.patch.object(remote, 'exact_remote_branch', return_value='f'*40):
            with self.assertRaises(contract.ContractError): refresh.main()

    def test_discovery_exact_bytes_and_corruption(self):
        payload = self.payload()
        workspace = self.old_workspace()
        with mock.patch.object(refresh, 'request_bytes', return_value=payload):
            transition = DISCOVER(workspace, self.root, lambda *_: self.new['commit'])
        self.assertEqual(transition, self.evidence)
        self.assertEqual(refresh.asset_bytes(transition, self.root), payload)
        with mock.patch.object(refresh, 'request_bytes', return_value=payload+b'corrupt'):
            with self.assertRaisesRegex(contract.ContractError, 'digest/size'):
                DISCOVER(workspace, self.root/'bad', lambda *_: self.new['commit'])
        (self.root / Path(self.new['module_asset_path']).name).write_bytes(payload+b'corrupt')
        with self.assertRaises(contract.ContractError): refresh.asset_bytes(transition, self.root)

    def test_unreviewed_divergence_and_later_movement_rejected(self):
        comparison = next(k for k in self.responses if k.startswith('compare/'))
        later = 'f'*40
        self.responses[comparison.replace(self.new['commit'], later)] = self.responses[comparison]
        workspace = self.old_workspace()
        with self.assertRaisesRegex(contract.ContractError, 'bounded forward descendant'):
            DISCOVER(workspace, self.root, lambda *_: later)
        bad = copy.deepcopy(self.evidence)
        bad['old']['module_build']['artifact_id'] += 1
        (workspace / '.github/config/nomount.json').write_text(json.dumps(bad['old']))
        with self.assertRaisesRegex(contract.ContractError, 'exact reviewed rewrite'):
            DISCOVER(workspace, self.root, lambda *_: self.new['commit'])

    def test_both_real_producers_discover_persist_apply_and_reprove(self):
        from tests.test_refresh_android12_bakasu import Android12BakaProducerTests
        from tests.test_refresh_android15_bakasu import BakaProducerTests
        from tools import refresh_android12_components as a12
        from tools import refresh_android15_6_6_components as a15
        from tests.nomount_fixture import producer_modules
        payload = self.payload()
        workspace = self.old_workspace()
        for fixture_type, producer, field in ((Android12BakaProducerTests, a12, 'nomount_transition'),
                                               (BakaProducerTests, a15, 'nomount')):
            fixture = fixture_type()
            try:
                # Own the reviewed pair before setup binds pending calibration.
                for module in producer_modules(producer):
                    fixture.patch(module, 'NOMOUNT_CONTRACT', workspace/'.github/config/nomount.json')
                fixture.setUp()
                fixture.patch(refresh, 'discover', DISCOVER)
                fixture.patch(refresh, 'assert_transition_live', LIVE)
                fixture.patch(refresh, 'reprove_snapshot', REPROVE)
                fixture.patch(refresh, 'request_bytes', lambda url: payload if url == self.new['module_asset_url'] else self.fail(url))
                fixture.patch(producer, 'ls_remote', lambda url, ref: self.new['commit']
                              if url == self.new['repository'] else fixture.remote(url, ref))
                plan = fixture.discover()
                persisted = json.loads(fixture.output.read_bytes())
                self.assertEqual(persisted, plan)
                self.assertEqual(persisted[field], self.evidence)
                self.assertTrue(plan['calibration_required'])
                def apply():
                    if producer is a12:
                        return producer.apply_plan(fixture.build, fixture.validator, fixture.plan_path,
                                                   fixture.approval, persisted, asset_dir=fixture.root)
                    return producer.apply_plan(fixture.cfg, fixture.plan_path, persisted, asset_dir=fixture.root)
                original_audit = persisted[field]['audit']
                for audit in (None, {**original_audit, 'changed_paths': ['kernel/src/nomount.c']}):
                    persisted[field]['audit'] = audit
                    with self.assertRaises((contract.ContractError, producer.RefreshError)):
                        apply()
                persisted[field]['audit'] = original_audit
                # Apply must reprove before any write, even for a valid persisted plan.
                with mock.patch.object(producer, 'ls_remote', return_value='f'*40):
                    with self.assertRaises(contract.ContractError): apply()
                self.assertEqual(contract.load_contract(fixture.root/'.github/config/nomount.json'), self.old)
                # Fail after package/config writes; actual transaction rollback must restore bytes.
                paths = [fixture.root/'.github/config/nomount.json',
                         fixture.root/self.old['module_asset_path'], fixture.plan_path]
                paths += ([fixture.build, fixture.validator, fixture.approval] if producer is a12
                          else [fixture.cfg, fixture.plan_path.with_name('android15-6.6-component-refresh-approval.json')])
                originals = {p: p.read_bytes() if p.exists() else None for p in paths}
                write = producer.atomic_write
                failed = False
                def fail_once(path, raw):
                    nonlocal failed
                    if path == fixture.plan_path and not failed:
                        failed = True
                        raise OSError('injected rewrite transaction failure')
                    write(path, raw)
                with mock.patch.object(producer, 'atomic_write', side_effect=fail_once):
                    with self.assertRaises(OSError):
                        apply()
                self.assertTrue(failed)
                self.assertEqual(originals, {p: p.read_bytes() if p.exists() else None for p in paths})
                self.assertFalse((fixture.root/self.new['module_asset_path']).exists())
                self.assertTrue(apply())
                self.assertEqual(contract.load_contract(fixture.root/'.github/config/nomount.json'), self.new)
                self.assertEqual(json.loads(fixture.plan_path.read_bytes())[field], self.evidence)
                self.assertEqual((fixture.root/self.old['module_asset_path']).read_bytes(),
                                 (workspace/self.old['module_asset_path']).read_bytes())
                from tests.nomount_fixture import bind_module_cache
                bind_module_cache(fixture, fixture.root)
                self.assertEqual(DISCOVER(fixture.root, fixture.root/'unchanged',
                                         lambda *_: self.new['commit']),
                                 dict(old=self.new, new=self.new, audit=None))
                if producer is a12:
                    producer.validate_plan(persisted, fixture.build.read_text(), expected_component_pins='new')
                    result = fixture.calibration(persisted)
                    with mock.patch.object(producer, 'ls_remote', return_value='f'*40):
                        with self.assertRaises(contract.ContractError): fixture.freeze(result)
                    fixture.freeze(result)
                else:
                    profile = json.loads(fixture.cfg.read_bytes())
                    producer.validate_plan(persisted, profile, applied=True)
                    result = fixture.calibration(profile)
                    args = (fixture.cfg, result, fixture.plan_path, fixture.root/'approval.json',
                            'a'*40, '123', '1', 'fixture', producer.sha256_bytes(fixture.plan_path.read_bytes()))
                    with mock.patch.object(producer, 'ls_remote', return_value='f'*40):
                        with self.assertRaises(contract.ContractError): producer.freeze_calibration(*args)
                    producer.freeze_calibration(*args)
            finally:
                fixture.doCleanups()


class Reviewed49be79aTests(ReviewedRewriteTests):
    head = '49be79a1aece523c22d334d240285eab3ae751a9'
    module_env = 'NOMOUNT_REWRITE_49BE79A_MODULE'
    version_codes = {'old': 582, 'new': 582}

    def test_registry_digest_and_unknown_head_fail_closed(self):
        with self.assertRaises(contract.ContractError):
            contract.reviewed_source_rewrite('f'*40)
        path, digest = contract.REVIEWED_REWRITES[self.head]
        with mock.patch.dict(contract.REVIEWED_REWRITES, {self.head: (path, 'f'*64)}):
            with self.assertRaises(contract.ContractError):
                contract.validate_contract(self.new)
        self.assertEqual(contract.REVIEWED_REWRITES[self.head], (path, digest))


class ReviewedE5fe8a7Tests(Reviewed49be79aTests):
    head = 'e5fe8a7f7de1ab209ad5164c2917be0a0bd3b549'
    module_env = 'NOMOUNT_REWRITE_E5FE8A7_MODULE'
    version_codes = {'old': 582, 'new': 583}

    def test_exact_parent_chain_is_required(self):
        self.assertEqual(self.evidence['audit']['commit_parents']['new'],
                         [Reviewed49be79aTests.head])
        self.assertEqual(self.evidence['audit']['comparison']['ahead_by'], 2)
        self.assertEqual(self.evidence['audit']['comparison']['behind_by'], 1)
        for side in ('old', 'new'):
            path = 'git/commits/' + self.evidence[side]['commit']
            original = copy.deepcopy(self.responses[path])
            for parents in ([], [{'sha': 'f'*40}], original['parents'] * 2):
                with self.subTest(side=side, parents=parents):
                    self.responses[path]['parents'] = parents
                    with self.assertRaisesRegex(contract.ContractError, 'commit parents changed'):
                        REPROVE(self.evidence, lambda *_: self.head)
            self.responses[path] = original
        bad = copy.deepcopy(self.evidence)
        del bad['audit']['commit_parents']
        with self.assertRaises(contract.ContractError):
            refresh.validate_transition(bad, self.old)


if __name__ == '__main__':
    unittest.main()
