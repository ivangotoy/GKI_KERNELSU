"""Deterministic producer lifecycle; all synthetic calibration stays in disk scratch."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _disk_scratch

from tools import refresh_android15_6_6_components as r
from tools import bakasu_workflow as workflow
from tools import gki_6_6_contract as gki
from tests.refresh_lifecycle_fixture import droidspaces_evidence, nomount_transition

ROOT = Path(__file__).resolve().parents[1]
H = lambda x: x * 40


from tests.bakasu_producer_fixture import Android15Fixture


class BakaProducerTests(Android15Fixture, unittest.TestCase):









    def test_new_root_selected_lifecycle_and_sibling(self):
        from tests.bakasu_source_fixture import candidate_source
        from tools import bakasu_contract as baka, bakasu_baseline
        self.root_source = candidate_source()
        sibling = self.root / 'build-gki-5.10.sh'
        from tests.bakasu_producer_fixture import historical_build
        sibling.write_text(historical_build())
        sibling_bytes = sibling.read_bytes()
        plan, profile = self.apply()
        self.assertEqual(plan['root_selection']['component']['relation'], 'forward')
        self.assertEqual(profile['kernelsu_identity'], plan['root_selection']['identity'])
        self.assertEqual(gki.load_target(self.cfg), profile)
        self.assertEqual(baka.workspace_profile(self.root, 'android15')['kernelsu_identity'], plan['kernelsu'])
        self.assertEqual(baka.workspace_profile(self.root, 'android12')['kernelsu_identity'], baka.identity())
        with self.assertRaisesRegex(ValueError, 'ordinary build rejects pending'):
            bakasu_baseline.validate_record(self.root, 'android15-6.6', allow_pending=False)
        result = self.calibration(profile)
        original = result.read_bytes()
        bad = json.loads(original)
        bad['bakasu_source'] = r.source_proof()
        result.write_text(json.dumps(bad))
        digest = r.sha256_bytes(self.plan_path.read_bytes())
        approval = self.plan_path.with_name('android15-6.6-component-refresh-approval.json')
        with self.assertRaises(r.RefreshError):
            r.freeze_calibration(self.cfg, result, self.plan_path, approval, H('a'), '123', '1', 'fixture', digest)
        result.write_bytes(original)
        r.freeze_calibration(self.cfg, result, self.plan_path, approval, H('a'), '123', '1', 'fixture', digest)
        bakasu_baseline.validate_record(self.root, 'android15-6.6', allow_pending=False)
        from tools import bakasu_handoff
        import zipfile
        handoff = self.root / 'synthetic-parent-plan.zip'
        with zipfile.ZipFile(handoff, 'w') as bundle:
            bundle.writestr('refresh-plan.json', self.plan_path.read_bytes())
        bakasu_handoff.verify(self.root, 'android15-6.6', handoff,
            r.sha256_bytes(self.plan_path.read_bytes()), plan['base_repository_commit'], True, True)
        frozen = json.loads(self.cfg.read_text())
        workflow.bound_plan(self.root, frozen, H('a'), digest, True)
        self.assertEqual(sibling.read_bytes(), sibling_bytes)
        bad_plan = copy.deepcopy(plan)
        bad_plan['root_selection']['family'] = 'android12-5.10'
        self.plan_path.write_text(json.dumps(bad_plan))
        with self.assertRaises(ValueError): baka.workspace_profile(self.root, 'android15')
        self.assertEqual(baka.workspace_profile(self.root, 'android12')['kernelsu_identity'], baka.identity())

    def test_discovery_apply_freeze_rebound(self):
        plan, profile = self.apply()
        self.assertEqual(plan['components']['bakasu'], plan['root_selection']['component'])
        self.assertEqual(profile['dependencies']['anykernel3'], self.new_component)
        self.assertEqual(profile['selected_head_commit'], self.new_head)
        self.assertEqual(profile['kernelsu_identity']['version'], 35224)
        self.assertFalse(any('Baka' in url for url, _ in self.remote_queries))
        self.assertEqual(r.calibration_state(profile), 'pending')
        gki.validate_target(profile, plan, workspace=self.root)
        with self.assertRaises(ValueError):
            workflow.bound_plan(self.root, profile, H('a'), r.sha256_bytes(self.plan_path.read_bytes()), True)
        result = self.calibration(profile)
        digest = r.sha256_bytes(self.plan_path.read_bytes())
        r.freeze_calibration(self.cfg, result, self.plan_path, self.root/'approval.json',
                             H('a'), '123', '1', 'fixture', digest)
        frozen = json.loads(self.cfg.read_text())
        self.assertEqual(r.calibration_state(frozen), 'frozen')
        r.validate_plan(plan, frozen, applied=True)
        workflow.bound_plan(self.root, frozen, H('a'), digest, True)
        for base, hash_value, performed in ((H('b'), digest, True), (H('a'), '0'*64, True), (H('a'), digest, False)):
            with self.assertRaises((ValueError, r.RefreshError)):
                workflow.bound_plan(self.root, frozen, base, hash_value, performed)

    def test_frozen_no_change_plan_and_stale_epoch(self):
        plan, profile = self.apply()
        result = self.calibration(profile)
        r.freeze_calibration(self.cfg, result, self.plan_path, self.root/'approval.json',
                             H('a'), '123', '1', 'fixture', r.sha256_bytes(self.plan_path.read_bytes()))
        self.data = json.loads(self.cfg.read_text())
        self.patch(r, 'ls_remote', lambda url, ref: self.data['selected_head_commit'] if url == r.COMMON_URL
                   else self.data['manifest_head'] if url == r.MANIFEST_URL
                   else next(self.data['dependencies'][name] for name, meta in r.COMPONENTS.items() if meta['url'] == url))
        self.patch(r, 'git_text', lambda repo, *args: H('1') if args[0] == 'rev-parse'
                   else 'unchanged fixture' if args[0] == 'log' else '')
        noop_path = self.root/'noop.json'
        noop = r.discover(self.cfg, self.root/'noop-audit', noop_path)
        self.assertFalse(noop['changes_detected'])
        self.assertFalse(noop['calibration_required'])
        before = self.cfg.read_bytes()
        self.assertFalse(r.apply_plan(self.cfg, self.plan_path, noop))
        self.assertEqual(self.cfg.read_bytes(), before)
        digest = r.sha256_bytes(noop_path.read_bytes())
        workflow.bound_plan(self.root, self.data, H('a'), digest, False, plan_path=noop_path)
        epoch = self.data['candidate_calibration']['build_epoch']
        with mock.patch.object(r.refresh_source_contract.gki, 'wild_build_epoch', return_value=epoch+1):
            with self.assertRaises(ValueError):
                workflow.bound_plan(self.root, self.data, H('a'), digest, False, plan_path=noop_path)
            stale = r.discover(self.cfg, self.root/'stale-audit', self.root/'stale.json')
        self.assertTrue(stale['recalibration_requested'])
        self.assertTrue(stale['calibration_required'])

    def test_plan_rejects_wrong_root_family_proof_hash_and_calibration(self):
        plan = self.discover()
        mutations = [lambda x: x.update(family='android12-5.10'),
                     lambda x: x.update(root_implementation='next'),
                     lambda x: x['components']['bakasu'].update(new=H('b')),
                     lambda x: x['kernelsu'].update(version=35225),
                     lambda x: x.update(bakasu_source={}),
                     lambda x: x.update(calibration_required=False),
                     lambda x: x.update(kernelsu_official_sync={}),
                     lambda x: x['components']['anykernel3'].update(reverse_commit_count=1),
                     lambda x: x['source_transition']['target_boundary'].update(version='android12-5.10')]
        for mutate in mutations:
            bad = copy.deepcopy(plan); mutate(bad)
            with self.assertRaises((ValueError, RuntimeError)):
                r.validate_plan(bad, self.data)
        with self.assertRaises(r.RefreshError): r.load_bound_plan(self.output, '0'*64)
        self.assertEqual(json.loads(self.cfg.read_text()), self.data)

    def test_calibration_rejects_tampering_without_writes(self):
        plan, profile = self.apply()
        result = self.calibration(profile); original = json.loads(result.read_text())
        digest = r.sha256_bytes(self.plan_path.read_bytes())
        mutations = [lambda x: x.update(kind='android12-5.10-calibration'),
                     lambda x: x.update(official_kernel_freshness={}),
                     lambda x: x.update(root_implementation='next'),
                     lambda x: x.update(bakasu_source={}),
                     lambda x: x.update(refresh_plan_sha256='0'*64),
                     lambda x: x.update(candidate_config_sha256='0'*64),
                     lambda x: x['hashes'].update(normal_image_sha256='0'*64),
                     lambda x: x['kernelsu'].update(commit=H('b')),
                     lambda x: x['root_pin_integrity'].update(phases=['pre_build']),
                     lambda x: x['observed_build_identity'].update(build_epoch=1)]
        before = self.cfg.read_bytes()
        for mutate in mutations:
            bad = copy.deepcopy(original); mutate(bad); result.write_text(json.dumps(bad))
            with self.assertRaises((ValueError, RuntimeError)):
                r.freeze_calibration(self.cfg, result, self.plan_path, self.root/'approval.json',
                                     H('a'), '123', '1', 'fixture', digest)
            self.assertEqual(self.cfg.read_bytes(), before)
            self.assertFalse((self.root/'approval.json').exists())

    def test_root_blob_drift_rejected(self):
        original = self.blob
        def corrupt(repo, commit, path):
            raw, proof = original(repo, commit, path)
            return raw+b'\n', {'sha256': r.sha256_bytes(raw+b'\n')}
        self.patch(r.refresh_source_contract, 'blob', corrupt)
        with self.assertRaises((ValueError, RuntimeError)):
            r.reprove_root_source(self.root)

    def test_main_discover_and_family_routing(self):
        real = subprocess.run
        def ancestor(command, **kw):
            if '--is-ancestor' in command: return subprocess.CompletedProcess(command, 0)
            return real(command, **kw)
        with mock.patch.object(subprocess, 'run', ancestor), mock.patch('sys.argv',
                ['refresh', '--root', str(self.root), 'discover', '--audit-dir', str(self.root/'audit'), '--output', str(self.output)]):
            self.assertEqual(r.main(), 0)
        self.assertEqual(json.loads(self.output.read_text())['family'], 'android15-6.6')
        self.assertEqual(workflow.route(self.data, 'refs/heads/main'), 'main')
        for ref in ('feature/bakasu-android15-6.6', 'automation/android12-5.10-ready-1-1'):
            with self.assertRaises(ValueError): workflow.route(self.data, ref)


if __name__ == '__main__': unittest.main()
