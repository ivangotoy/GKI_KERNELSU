"""Offline Git proofs, confined to the hcodex worker's disk test scratch."""
import copy
import hashlib
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock
from tests import _disk_scratch
from tools import droidspaces_semantic_freshness as tool

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / 'tests/fixtures/droidspaces-kernel-configuration.json').read_text())


class DroidspacesFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(prefix='droidspaces-test-')
        self.addCleanup(self.work.cleanup)
        self.root = pathlib.Path(self.work.name)
        self.repository = self.root / 'upstream.git'
        subprocess.run(['git', 'init', '--bare', str(self.repository)], check=True, capture_output=True)
        self.document = FIXTURE['nat6_document_92cee270']['text'].encode()
        self.pin = self.commit(self.document)
        self.bind(self.pin, self.document)
        self.git('update-ref', tool.REF, self.pin)

    def git(self, *args, raw=None):
        env = dict(os.environ, GIT_AUTHOR_NAME='fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                   GIT_COMMITTER_NAME='fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid')
        return subprocess.check_output(['git', f'--git-dir={self.repository}', *args], input=raw, env=env).decode().strip()

    def commit(self, document, parent=None, patch=None, mode='100644', patch_mode='100644', missing=False):
        files = {tool.gki.EXPECTED_DOCUMENT['path']: (mode, document),
                 tool.gki.EXPECTED_PATCH['path']: (patch_mode, FIXTURE['patch']['text'].encode() if patch is None else patch)}
        if missing:
            del files[tool.gki.EXPECTED_DOCUMENT['path']]
        tree = {}
        for path, (filemode, raw) in files.items():
            node = tree
            parts = path.split('/')
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = (filemode, self.git('hash-object', '-w', '--stdin', raw=raw))
        def write_tree(node):
            rows = []
            for name, value in sorted(node.items()):
                kind, filemode, oid = ('tree', '040000', write_tree(value)) if isinstance(value, dict) else ('blob', *value)
                rows.append(f'{filemode} {kind} {oid}\t{name}\n')
            return self.git('mktree', raw=''.join(rows).encode())
        return self.git('commit-tree', write_tree(tree), *(['-p', parent] if parent else []), raw=b'synthetic source fixture\n')

    def bind(self, pin, raw):
        self.contract = dict(source_commit=pin, document=dict(path=tool.gki.EXPECTED_DOCUMENT['path'],
            sha256=hashlib.sha256(raw).hexdigest()), kmi_patch=tool.gki.EXPECTED_PATCH,
            config_groups=tool.gki.document_projection(raw)['config_groups'])
        self.profile = self.root / '.github/config/android15-6.6.json'
        self.profile.parent.mkdir(parents=True, exist_ok=True)
        self.profile.write_text(json.dumps(dict(dependencies={'droidspaces': pin}, droidspaces_contract=self.contract)))

    def remote(self, live, *, race=False):
        self.git('update-ref', tool.REF, live)
        run = tool.git._run
        probes = 0
        def local(command, **kwargs):
            nonlocal probes
            if 'ls-remote' in command:
                probes += 1
                if race and probes == 2:
                    self.git('update-ref', tool.REF, self.pin)
            return run([self.repository.as_uri() if arg == tool.URL else arg for arg in command], **kwargs)
        with mock.patch.object(tool.git, '_run', side_effect=local):
            return tool.verify_remote(live, self.root)

    def test_unchanged_and_irrelevant_forward_preserve_exact_pin(self):
        for raw in (self.document, self.document.replace(b'# IPC mechanisms', b'# Legacy-only notes'),
                    self.document.replace(b'## Overview', b'\n## Overview')):
            live = self.commit(raw, self.pin)
            result = self.remote(live)
            self.assertEqual(result['source_commit'], self.pin)
            self.assertEqual(result['observed'], live)
        self.assertEqual(self.remote(self.pin)['expected'], self.pin)

    def test_actual_macvlan_transition_requires_refresh_source_binding(self):
        raw = FIXTURE['documents'][2]['text'].encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), '3772e585d13615165c9ab575bb1ce5e2718cc8c591802b6a93831004d2ed2329')
        live = self.commit(raw, self.pin)
        with self.assertRaisesRegex(tool.source.ContractError, f'expected={self.pin} observed={live}.*Kernel-Configuration.md'):
            self.remote(live)
        component = dict(old=self.pin, new=live, old_tree=self.git('rev-parse', f'{self.pin}^{{tree}}'),
                         new_tree=self.git('rev-parse', f'{live}^{{tree}}'))
        evidence = tool.source.droidspaces_evidence(self.repository, component)
        plan = dict(schema_version=2, components={'droidspaces': component}, droidspaces_source_contract=evidence)
        tool.source.validate_droidspaces_evidence(plan, self.contract, require=True)
        self.bind(live, raw)
        tool.source.validate_droidspaces_evidence(plan, self.contract, require=True, applied=True)
        self.assertIn('CONFIG_MACVLAN', self.contract['config_groups']['gki_optional_recommended'])
        self.assertNotIn('CONFIG_MACVLAN', self.contract['config_groups']['gki_required'])
        self.remote(self.commit(raw, live))

    def test_746a9e1e_transition_exact_source_reproof_and_freshness(self):
        old_raw = FIXTURE['documents'][2]['text'].encode()
        old = self.commit(old_raw, self.pin)
        self.bind(old, old_raw)
        raw = FIXTURE['current_document_746a9e1e']['text'].encode()
        live = self.commit(raw, old)
        self.assertEqual(self.remote(live)['source_commit'], old)
        component = dict(old=old, new=live, old_tree=self.git('rev-parse', f'{old}^{{tree}}'),
                         new_tree=self.git('rev-parse', f'{live}^{{tree}}'), url=tool.URL, ref=tool.REF)
        evidence = tool.source.droidspaces_evidence(self.repository, component)
        plan = dict(schema_version=2, components={'droidspaces': component}, droidspaces_source_contract=evidence)
        tool.source.validate_droidspaces_evidence(plan, self.contract, require=True)
        run = tool.git._run
        def local(command, **kwargs):
            return run([self.repository.as_uri() if arg == tool.URL else arg for arg in command], **kwargs)
        with mock.patch.object(tool.git, '_run', side_effect=local):
            tool.source.reprove_droidspaces(plan)
            for key, value in (('blob', 'f'*40), ('sha256', 'f'*64), ('mode', '100755')):
                bad = copy.deepcopy(plan)
                bad['droidspaces_source_contract']['new']['document'][key] = value
                with self.subTest(key=key), self.assertRaisesRegex(tool.source.ContractError, 'exact source proof'):
                    tool.source.reprove_droidspaces(bad)
            self.git('update-ref', tool.REF, old)
            with self.assertRaisesRegex(tool.source.ContractError, 'live ref moved'):
                tool.source.reprove_droidspaces(plan)
        self.bind(live, raw)
        tool.source.validate_droidspaces_evidence(plan, self.contract, require=True, applied=True)
        for changes in ({'patch': b'changed patch'}, {'patch_mode': '100755'}, {'mode': '100755'},
                        {'mode': '120000'}, {'missing': True}):
            with self.subTest(changes=changes), self.assertRaises(tool.source.ContractError):
                self.remote(self.commit(raw, live, **changes))
        following = self.commit(raw + b'\n', live)
        self.assertEqual(self.remote(following)['source_commit'], live)
        with self.assertRaisesRegex(tool.source.ContractError, 'live ref changed'):
            self.remote(following, race=True)
        with self.assertRaisesRegex(tool.source.ContractError, 'not a forward advance'):
            self.remote(old)

    def test_8b625e11_transition_exact_source_reproof_and_freshness(self):
        self.document_transition('current_document_0aa20da5', 'current_document_8b625e11')

    def test_6659b5b5_transition_exact_source_reproof_and_freshness(self):
        self.document_transition('current_document_4344dc5f', 'current_document_6659b5b5')

    def document_transition(self, old_key, new_key):
        # Exact upstream bytes in an explicitly synthetic Git transport fixture.
        old_raw = FIXTURE[old_key]['text'].encode()
        old = self.commit(old_raw, self.pin)
        self.bind(old, old_raw)
        raw = FIXTURE[new_key]['text'].encode()
        live = self.commit(raw, old)
        self.assertEqual(self.remote(live)['source_commit'], old)
        component = dict(old=old, new=live, old_tree=self.git('rev-parse', f'{old}^{{tree}}'),
                         new_tree=self.git('rev-parse', f'{live}^{{tree}}'), url=tool.URL, ref=tool.REF)
        evidence = tool.source.droidspaces_evidence(self.repository, component)
        plan = dict(schema_version=2, components={'droidspaces': component}, droidspaces_source_contract=evidence)
        tool.source.validate_droidspaces_evidence(plan, self.contract, require=True)
        run = tool.git._run
        def local(command, **kwargs):
            return run([self.repository.as_uri() if arg == tool.URL else arg for arg in command], **kwargs)
        with mock.patch.object(tool.git, '_run', side_effect=local):
            tool.source.reprove_droidspaces(plan)
            for key, value in (('blob', 'f'*40), ('sha256', 'f'*64), ('mode', '100755')):
                bad = copy.deepcopy(plan)
                bad['droidspaces_source_contract']['new']['document'][key] = value
                with self.subTest(key=key), self.assertRaisesRegex(tool.source.ContractError, 'exact source proof'):
                    tool.source.reprove_droidspaces(bad)
            self.git('update-ref', tool.REF, old)
            with self.assertRaisesRegex(tool.source.ContractError, 'live ref moved'):
                tool.source.reprove_droidspaces(plan)
        self.bind(live, raw)
        tool.source.validate_droidspaces_evidence(plan, self.contract, require=True, applied=True)
        for changes in ({'patch': b'changed patch'}, {'patch_mode': '100755'}, {'mode': '100755'},
                        {'mode': '120000'}, {'missing': True}):
            with self.subTest(changes=changes), self.assertRaises(tool.source.ContractError):
                self.remote(self.commit(raw, live, **changes))
        following = self.commit(raw + b'\n', live)
        self.assertEqual(self.remote(following)['source_commit'], live)
        with self.assertRaisesRegex(tool.source.ContractError, 'live ref changed'):
            self.remote(following, race=True)
        with self.assertRaisesRegex(tool.source.ContractError, 'not a forward advance'):
            self.remote(old)

    def test_6659b5b5_apply_postapply_freeze_and_handoff(self):
        from tests.bakasu_producer_fixture import Android15Fixture
        from tools import refresh_android15_6_6_components as refresh
        from tools import bakasu_workflow, bakasu_baseline
        # Exact document bytes; other producer inputs and compiled evidence are fixtures.
        old_raw = FIXTURE['current_document_4344dc5f']['text'].encode()
        old = self.commit(old_raw, self.pin)
        self.bind(old, old_raw)
        raw = FIXTURE['current_document_6659b5b5']['text'].encode()
        live = self.commit(raw, old)
        component = dict(old=old, new=live, old_tree=self.git('rev-parse', f'{old}^{{tree}}'),
                         new_tree=self.git('rev-parse', f'{live}^{{tree}}'), url=tool.URL, ref=tool.REF)
        evidence = tool.source.droidspaces_evidence(self.repository, component)
        original_blob, reprove, run = tool.source.blob, tool.source.reprove_droidspaces, tool.git._run
        self.git('update-ref', tool.REF, live)
        class Harness(Android15Fixture, unittest.TestCase):
            pass
        harness = Harness()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        harness.data['dependencies']['droidspaces'] = old
        harness.data['droidspaces_contract'].update(copy.deepcopy(self.contract))
        harness.cfg.write_text(json.dumps(harness.data))
        plan = harness.discover()
        plan['components']['droidspaces'].update(component, relation='forward',
            changed_paths=['M\t' + tool.gki.EXPECTED_DOCUMENT['path']],
            forward_commit_count=1, reverse_commit_count=0)
        plan['droidspaces_source_contract'] = evidence
        def local(command, **kwargs):
            return run([self.repository.as_uri() if arg == tool.URL else arg for arg in command], **kwargs)
        fixture_blob = tool.source.blob
        def scoped_blob(repository, commit, path):
            return original_blob(self.repository, commit, path) if path.startswith('Documentation/') else fixture_blob(repository, commit, path)
        with mock.patch.object(tool.source, 'blob', scoped_blob), \
                mock.patch.object(tool.source, 'reprove_droidspaces', reprove), \
                mock.patch.object(tool.git, '_run', side_effect=local):
            refresh.validate_plan(plan, harness.data)
            self.assertTrue(refresh.apply_plan(harness.cfg, harness.plan_path, plan))
            pending = json.loads(harness.cfg.read_text())
            self.assertEqual(pending['droidspaces_contract']['document']['sha256'],
                             FIXTURE['current_document_6659b5b5']['sha256'])
            self.assertEqual(pending['droidspaces_contract']['config_groups'],
                             harness.data['droidspaces_contract']['config_groups'])
            self.assertEqual(pending['official_toolchain'], harness.data['official_toolchain'])
            refresh.validate_plan(plan, pending, applied=True)
            bakasu_baseline.validate_record(harness.root, 'android15-6.6', allow_pending=True)
            result = harness.calibration(pending)
            digest = refresh.sha256_bytes(harness.plan_path.read_bytes())
            approval = harness.plan_path.with_name('android15-6.6-component-refresh-approval.json')
            refresh.freeze_calibration(harness.cfg, result, harness.plan_path, approval,
                                       'a'*40, '123', '1', 'fixture', digest)
            frozen = json.loads(harness.cfg.read_text())
            refresh.validate_plan(plan, frozen, applied=True)
            bakasu_workflow.bound_plan(harness.root, frozen, plan['base_repository_commit'], digest, True)
            bakasu_baseline.validate_record(harness.root, 'android15-6.6', allow_pending=False)

    def test_mutations_modes_missing_and_malformed_guide_reject_consumed_path(self):
        for changes, path in [({'patch': b'mutated'}, tool.gki.EXPECTED_PATCH['path']),
                              ({'patch_mode': '100755'}, tool.gki.EXPECTED_PATCH['path']),
                              ({'mode': '100755'}, tool.gki.EXPECTED_DOCUMENT['path']),
                              ({'mode': '120000'}, tool.gki.EXPECTED_DOCUMENT['path']),
                              ({'missing': True}, tool.gki.EXPECTED_DOCUMENT['path']),
                              ({'document': b'bad guide'}, tool.gki.EXPECTED_DOCUMENT['path'])]:
            with self.subTest(changes=changes):
                args = dict(document=self.document, parent=self.pin, **{k:v for k,v in changes.items() if k != 'document'})
                args['document'] = changes.get('document', self.document)
                live = self.commit(**args)
                with self.assertRaisesRegex(tool.source.ContractError, path):
                    self.remote(live)

    def test_rewrite_bound_race_transport_and_bad_ref(self):
        unrelated = self.commit(self.document + b'\n')
        with self.assertRaisesRegex(tool.source.ContractError, 'rewrite'):
            self.remote(unrelated)
        live = self.commit(self.document, self.pin)
        with mock.patch.object(tool.git, 'MAX_FORWARD_COMMITS', 0), self.assertRaises(tool.source.ContractError):
            self.remote(live)
        with self.assertRaisesRegex(tool.source.ContractError, 'live ref changed'):
            self.remote(live, race=True)
        with mock.patch.object(tool.git, '_run', side_effect=tool.git.SemanticFreshnessError('transport')), \
                self.assertRaisesRegex(tool.source.ContractError, 'transport'):
            tool.verify_remote(live, self.root)
        with mock.patch.object(tool.git, '_run', return_value=subprocess.CompletedProcess([], 0, b'malformed\n')), \
                self.assertRaisesRegex(tool.source.ContractError, 'malformed'):
            tool.verify_remote(live, self.root)
        for value in ('HEAD', '', 'a'*39):
            with self.assertRaisesRegex(tool.source.ContractError, 'malformed'):
                tool.verify_remote(value, self.root)

    def test_real_three_phase_shell_path_with_git_consumed_input_proof(self):
        source = (ROOT / 'build-gki-6.6.sh').read_text()
        functions = source[source.index('component_freshness_failure() {'):source.index('\nclone_exact() {')]
        script = "set -Eeuo pipefail\n" + functions + r"""
ls_remote_with_retry() {
  if [[ "$1" == https://github.com/ravindu644/Droidspaces-OSS.git ]]; then
    printf '%s\t%s\n' "$LIVE" "$2"
  else
    printf '%s\t%s\n' "$PIN" "$2"
  fi
}
python3() {
  if [[ "$1" == */droidspaces_semantic_freshness.py ]]; then
    shift
    command python3 -c 'import os; from tools import droidspaces_semantic_freshness as tool; tool.URL = os.environ["LOCAL_URL"]; tool.main()' "$@"
  elif [[ "$1" == */nomount_refresh.py ]]; then
    [[ "$#" == 5 && "$2" == --contract && "$3" == "$REPO_ROOT/.github/config/nomount.json" &&
       "$4" == --live && "$5" == "$NOMOUNT_COMMIT" ]]
  fi
}
verify_selected_lts_head() { :; }
verify_component_freshness "$PHASE"
printf 'phase passed: %s\n' "$PHASE"
"""
        env = dict(os.environ, RELEASE_MODE='rolling', PYTHONPATH=str(ROOT), REPO_ROOT=str(self.root), BUILD_ROOT=str(self.root),
                   LOCAL_URL=self.repository.as_uri(), PIN=self.pin,
                   NOMOUNT_CONTRACT=str(self.root / '.github/config/nomount.json'))
        for key in ('BAKASU_COMMIT', 'KSUN_COMMIT', 'KSUN_BASE_COMMIT', 'KSUN_TAG_OBJECT', 'SUSFS_COMMIT',
                    'KERNEL_PATCHES_COMMIT', 'ANYKERNEL_COMMIT', 'BBG_COMMIT', 'DROIDSPACES_COMMIT', 'NOMOUNT_COMMIT'):
            env[key] = self.pin
        env.update(KSUN_OFFICIAL_REPOSITORY='official', KSUN_TAG='v1', NOMOUNT_REPOSITORY='nomount', NOMOUNT_SOURCE_REF='refs/heads/main')
        for raw, success in ((self.document.replace(b'# IPC mechanisms', b'# Legacy note'), True),
                             (FIXTURE['documents'][2]['text'].encode(), False)):
            live = self.commit(raw, self.pin)
            self.git('update-ref', tool.REF, live)
            for phase in ('pre_build', 'post_compile', 'pre_package'):
                result = subprocess.run(['bash', '-c', script], env=dict(env, LIVE=live, PHASE=phase),
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode == 0, success, result.stderr)
                if success:
                    self.assertIn('phase passed: ' + phase, result.stdout)
                else:
                    self.assertIn(f'expected={self.pin} observed={live}', result.stderr)
                    self.assertIn('Documentation/Kernel-Configuration.md', result.stderr)
                    self.assertIn(f'phase={phase} component=droidspaces reason=drift', result.stderr)

    def test_profile_binding_rejects_stale_or_missing_evidence(self):
        original = json.loads(self.profile.read_text())
        for key, value in [('source_commit', 'f'*40), ('document', dict(path=tool.gki.EXPECTED_DOCUMENT['path'], sha256='f'*64)),
                           ('config_groups', tool.gki.EXPECTED_GROUPS), ('kmi_patch', {})]:
            changed = copy.deepcopy(original)
            changed['droidspaces_contract'][key] = value
            self.profile.write_text(json.dumps(changed))
            with self.subTest(key=key), self.assertRaises(tool.source.ContractError):
                self.remote(self.pin)


if __name__ == '__main__':
    unittest.main()
