"""Run834 immutable upstream bytes; Git transport and calibration in fixtures are synthetic."""
import gzip
import hashlib
import json
import re
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import _disk_scratch
from tools import bakasu_source, selinux_hide_compat as hide, susfs_read_context as read
from tools.susfs_patch_contract import isolated_apply

ROOT = Path(__file__).resolve().parents[1]
CAPTURE = ROOT / 'tests/fixtures/android12-run834-source.json.gz'


def data():
    result = json.loads(gzip.decompress(CAPTURE.read_bytes()))
    result['source'] = result['plan']['root_selection']['source']
    return result


def fixture(root, d=None):
    if d is None:
        d = data()
    source = d['source']
    commits = (d['susfs_commit'], d['common_commit'], d['baka_commit'])
    objects = {'common': d['base'], 'BakaSU': {**source['files'], **d['dependencies'], **d['baka']},
               'susfs4ksu': {read.PATCH: d['patch'], **{'kernel_patches/' + k: v for k, v in d['susfs'].items()}}}
    for repo, files in objects.items():
        for name, raw in files.items():
            path = root / ('kernel/' + repo if repo != 'susfs4ksu' else repo) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if repo == 'BakaSU' and hide.A15_CURRENT_DEPENDENCY_MODES.get(name) == '120000':
                path.symlink_to(raw)
            else:
                path.write_text(raw)
    isolated_apply(root/'kernel/common', d['patch'].encode(),
                   *('--include=' + n for n in d['base'])).check_returncode()
    for name, text in d['susfs'].items():
        p = root/'kernel/common'/name; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text)
    record = bakasu_source.apply(root/'kernel/BakaSU', source=source)
    (root/'bakasu-source.json').write_text(json.dumps(record))
    original = subprocess.check_output
    def git(command, **kwargs):
        if command[0] != 'git': return original(command, **kwargs)
        repo = Path(command[2]).name
        commit = dict(zip(('susfs4ksu', 'common', 'BakaSU'), commits))[repo]
        if command[3:] == ['rev-parse', 'HEAD']: return commit.encode()
        if command[3] == 'show':
            revision, name = command[4].split(':', 1)
            if revision != commit: raise ValueError('wrong immutable revision')
            return objects[repo][name].encode()
        if command[3] == 'ls-tree':
            name = command[-1]; raw = objects[repo][name].encode()
            oid = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
            return f'{hide.A15_CURRENT_DEPENDENCY_MODES.get(name, "100644")} blob {oid}\t{name}\n'.encode()
        raise AssertionError(command)
    return source, commits, git


class Run834IntegrationTests(unittest.TestCase):
    def test_exact_selected_source_integrates_and_reproves(self):
        from tests.test_bakasu_preinit_correction import function
        from tools import susfs_current_pair as priority
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = fixture(root)
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                record = read.integrate(root, *commits, source=source)
                self.assertEqual(read.integrate(root, *commits, source=source), record)
                self.assertEqual(read.verify(root, *commits, source=source), record)
                bakasu_source.verify(root/'kernel/BakaSU', source=source, family='android12')
                worker = root/'kernel/common/fs/susfs.c'
                worker.write_text(worker.read_text() + priority.IDENTITY_MARKER)
                self.assertEqual(read.verify(root, *commits, source=source), record)
            consumer = (root/'kernel/common/fs/exec.c').read_text()
            producer = (root/'kernel/BakaSU/kernel/preinit/preinit.c').read_text()
            harness = (ROOT/'tests/fixtures/bakasu-d5e9e025/exec-failure-harness.c').read_text()
            # 5.10 uses the per-user process counter; model its limit failure at
            # the same injection point as the 6.6 ucounts primitive.
            harness = harness.replace('/* ACTUAL_PRODUCER */',
                'struct user { int processes; } user;\n'
                'static struct user *current_user(void) { return &user; }\n'
                'static int atomic_read(int *p) { return fault(1); }\n' +
                function(producer, 'int ksu_preinit_handle_post_execveat('))
            harness = harness.replace('/* ACTUAL_CONSUMER */', function(consumer, 'static int do_execveat_common('))
            probe = root/'exec-harness.c'; probe.write_text(harness)
            subprocess.run(['/usr/bin/cc', '-std=gnu11', '-O0', str(probe), '-o', str(root/'exec-harness')],
                           check=True, capture_output=True)
            result = subprocess.run([str(root/'exec-harness')], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            for name, call in (('kernel/manager/throne_tracker.c', 'susfs_parse_priority_app_strings();'),
                               ('kernel/supercall/dispatch.c', 'susfs_set_priority_uid_filter(arg);')):
                self.assertIn(call, (root/'kernel/BakaSU'/name).read_text())
            fs = (root/'kernel/common/security/selinux/selinuxfs.c').read_text()
            self.assertIn('ksu_susfs_check_context(buf, size, &canon, &len)', fs)
            self.assertIn('void *data = fake_status;', fs)

    def test_dependencies_and_consumers_fail_closed_without_writes(self):
        from tests.test_bakasu_preinit_correction import image
        for integrated in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory); source, commits, git = fixture(root)
                with mock.patch.object(subprocess, 'check_output', side_effect=git):
                    if integrated: read.integrate(root, *commits, source=source)
                    paths = [root/'kernel/common'/n for n in data()['base'] if n != 'fs/statfs.c']
                    paths += [root/'kernel/common'/n for n in data()['susfs']]
                    paths += [root/'kernel/BakaSU'/n for n in (*source['files'], *data()['dependencies'], *data()['baka'])]
                    paths += [root/'susfs4ksu'/read.PATCH]
                    for path in paths:
                        if path.is_symlink(): continue
                        before = path.read_bytes(); path.write_bytes(before + b'/* incompatible */')
                        state = image(root)
                        with self.subTest(integrated=integrated, path=str(path)), self.assertRaises((ValueError, hide.CompatibilityError)):
                            read.integrate(root, *commits, source=source)
                        self.assertEqual(image(root), state)
                        path.write_bytes(before)

    def test_mixed_pairs_reject(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = fixture(root)
            for bad in (('f'*40, commits[1]), (commits[0], 'f'*40)):
                with mock.patch.object(subprocess, 'check_output', side_effect=git), self.assertRaises((ValueError, hide.CompatibilityError)):
                    hide.integrate_android12(root, *bad, source)


class Run834LifecycleTests(unittest.TestCase):
    def test_exact_plan_pending_and_synthetic_freeze_with_sibling_preserved(self):
        import shutil
        from types import SimpleNamespace
        from tests.bakasu_producer_fixture import Android12Fixture, root_observation
        from tools import refresh_android12_components as refresh, bakasu_baseline, bakasu_contract
        d = self.capture() if hasattr(self, 'capture') else data()
        plan = d['plan']
        plan['host_contract'] = dict(refresh.CURRENT_HOST_CONTRACT)
        if 'source_transition' in plan:
            plan['source_transition']['target_boundary'].update(refresh.CURRENT_HOST_CONTRACT)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in d['baseline'].items():
                path = root/name; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)
            build_path = root/'build-gki-5.10.sh'
            build_text = build_path.read_text()
            for key, value in refresh.CURRENT_HOST_CONTRACT.items():
                build_text = refresh.replace_assignment(build_text, key.upper(),
                    refresh.one_assignment(build_text, key.upper()), value)
            derived = refresh._expected_source_derived_contract(build_text, refresh.one_assignment(build_text, 'SELECTED_HEAD_COMMIT'), nomount_pair=plan['nomount'])
            for key, name in [('output_name','OUTPUT_NAME'), ('cleanup_allowlist','CLEANUP_BUILD_DIR_ALLOWLIST'), ('kernel_release','EXPECTED_KERNEL_RELEASE')]:
                build_text = refresh.replace_assignment(build_text, name, refresh.one_assignment(build_text,name), derived[key])
            build_text = re.sub(r'^BUILD_DIR="[^"\n]+"', lambda _: 'BUILD_DIR="'+derived['build_dir']+'"', build_text, count=1, flags=re.M)
            build_path.write_text(build_text)
            asset = plan['nomount']['module_asset_path']
            target = root/asset; target.parent.mkdir(parents=True, exist_ok=True)
            asset_dir = None
            if 'module_asset_base64' in d:
                import base64
                asset_dir = root/'reviewed-assets'; asset_dir.mkdir()
                (asset_dir/Path(asset).name).write_bytes(base64.b64decode(d['module_asset_base64']))
            else:
                from tests.nomount_fixture import module_asset
                shutil.copyfile(module_asset(plan['nomount']), target)
            from tests.nomount_fixture import bind_module_cache
            bind_module_cache(self, root)
            sibling_names = [n for n in d['baseline'] if 'android15' in n]
            sibling = {n: (root/n).read_bytes() for n in sibling_names}
            build = root/'build-gki-5.10.sh'; validator = root/'tests/validate-host-build.sh'
            report = root/'reproducibility/latest-component-refresh.json'
            approval = root/'reproducibility/latest-component-refresh-approval.json'
            contracts = (root/'tests/test_android12_release_resolver.py',)
            with mock.patch.object(refresh, 'NOMOUNT_CONTRACT', root/'.github/config/nomount.json'), \
                    mock.patch.object(refresh.nomount_refresh, 'reprove_snapshot'), \
                    root_observation(refresh, selection=plan['root_selection']):
                self.assertTrue(refresh.apply_plan(build, validator, report, approval, plan,
                                                   source_contract_paths=contracts, asset_dir=asset_dir))
                self.assertEqual(json.loads(report.read_text()), plan)
                digest = refresh.sha256_bytes(report.read_bytes())
                self.assertTrue(refresh.calibration_is_pending(build.read_text()))
                bind_module_cache(self, root)
                bakasu_baseline.validate_record(root, 'android12-5.10', allow_pending=True)
                with self.assertRaisesRegex(ValueError, 'ordinary build rejects'):
                    bakasu_baseline.validate_record(root, 'android12-5.10', allow_pending=False)
                self.assertEqual(bakasu_contract.selected_source(root, 'android12'), d['source'])
                fixture = SimpleNamespace(root=root, build=build, plan_path=report)
                result = self.emit_calibration(fixture, plan) if hasattr(self, 'emit_calibration') else Android12Fixture.calibration(fixture, plan)
                refresh.freeze_calibration(build, validator, result,
                    'forgejo-refresh-run-123-commit-' + 'b'*40, plan_path=report, approval_path=approval,
                    approving_actor='fixture', repository_commit='b'*40, run_id='123', run_attempt='1',
                    expected_plan_sha256=digest)
                self.assertFalse(refresh.calibration_is_pending(build.read_text()))
                bakasu_baseline.validate_record(root, 'android12-5.10', allow_pending=False)
                self.assertEqual(bakasu_contract.selected_source(root, 'android12'), d['source'])
                if hasattr(self, 'check_provenance'):
                    self.check_provenance(fixture, plan)
            self.assertEqual({n: (root/n).read_bytes() for n in sibling_names}, sibling)


class Run834BbrContextTests(unittest.TestCase):
    def test_retained_bbr_reject_and_context_only_correction(self):
        from tools import android12_bbr_context as bbr
        d = data(); patch = d['bbr_patch'].encode(); base = d['bbr_base'].encode()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/bbr.RELATIVE; path.parent.mkdir(parents=True); path.write_bytes(base)
            self.assertNotEqual(isolated_apply(directory, patch, '--include=' + bbr.RELATIVE, '--check').returncode, 0)
            derived = bbr.adapt(patch, base)
            isolated_apply(directory, derived, '--include=' + bbr.RELATIVE).check_returncode()
            text = path.read_text()
            self.assertIn('static int tcp_min_rcvbuf = 4096;', text)
            self.assertIn('static struct pernet_operations plb_net_ops', text)
            self.assertEqual([n for n in patch.splitlines() if n.startswith((b'+', b'-'))],
                             [n for n in derived.splitlines() if n.startswith((b'+', b'-'))])
            for bad_patch, bad_base in ((patch + b'\n', base), (patch, base + b'\n'),
                                       (patch, base.replace(b'4096', b'2048'))):
                with self.assertRaises(ValueError): bbr.adapt(bad_patch, bad_base)
