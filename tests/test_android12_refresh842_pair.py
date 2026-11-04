"""Retained production refresh842 selection; no live transport or build claims."""
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import subprocess
import os
import re
import sys
import hashlib
import zipfile

from tests import _disk_scratch
from tests import test_android12_bakasu_source as baka
from tests import test_android12_run834_integration as prior
from tools import bakasu_source, selinux_hide_compat as hide
from tools import bakasu_contract, android12_bakasu_source as supported

CAPTURE = Path(__file__).parent/'fixtures/android12-refresh842-pair.json.gz'


def data():
    actual = json.loads(gzip.decompress(CAPTURE.read_bytes()))
    d = baka.capture()
    d.update({k: actual[k] for k in ('susfs_commit', 'common_commit', 'baka_commit', 'patch', 'susfs')})
    plan = actual['plan']
    # Refresh only the source proof/schema from the reviewed immutable fixture;
    # all actual selected component/source fields are retained together.
    plan['root_selection']['source'] = d['source']
    plan['root_selection']['transformation'] = d['plan']['root_selection']['transformation']
    plan['bakasu_source'] = plan['root_selection']['transformation']
    d['plan'] = plan
    from tests.nomount_fixture import module_asset
    import base64
    pair = plan['nomount']
    d['module_asset_base64'] = base64.b64encode(module_asset(pair).read_bytes()).decode()
    d['base'] = actual['base']
    # Own the actual plan's pre-apply inputs even when an outer validator has
    # already applied/frozen that plan. Exercise the current producer code.
    from tools import refresh_android12_components as refresh
    d['baseline'] = actual['baseline']
    current = (prior.ROOT/'build-gki-5.10.sh').read_text()
    for name, value in re.findall(r'^readonly ([A-Z0-9_]+)="([^"\n]*)"$', d['baseline']['build-gki-5.10.sh'], re.M):
        found = re.findall(r'^readonly ' + name + r'="([^"\n]*)"$', current, re.M)
        if len(found) == 1 and found[0] != value:
            current = refresh.replace_assignment(current, name, found[0], value)
    d['baseline']['build-gki-5.10.sh'] = current
    validator = d['baseline']['tests/validate-host-build.sh']
    d['baseline']['tests/validate-host-build.sh'] = refresh.replace_assignment(validator,
        'EXPECTED_BUILD_SCRIPT_SHA256', refresh.one_assignment(validator, 'EXPECTED_BUILD_SCRIPT_SHA256'),
        hashlib.sha256(current.encode()).hexdigest())
    return d


class PairTests(unittest.TestCase):
    def test_fixture_owns_base_after_actual_plan_apply_and_freeze(self):
        from tools import refresh_android12_components as refresh
        outer = self
        class Applied(prior.Run834LifecycleTests):
            capture = staticmethod(data)
            def check_provenance(self, fixture, plan):
                original_read = Path.read_text
                def applied_read(path, *args, **kwargs):
                    if path.is_relative_to(prior.ROOT):
                        owned = fixture.root/path.relative_to(prior.ROOT)
                        if owned.is_file():
                            return original_read(owned, *args, **kwargs)
                    return original_read(path, *args, **kwargs)
                with mock.patch.object(Path, 'read_text', applied_read):
                    after = data()
                old_pin = plan['components']['KERNELSU_COMMIT']['old']
                outer.assertEqual(refresh.one_assignment(after['baseline']['build-gki-5.10.sh'], 'KERNELSU_COMMIT'), old_pin)
                outer.assertEqual(json.loads(after['baseline']['.github/config/nomount.json']), plan['nomount_transition']['old'])
        applied = Applied()
        from tools import nomount_contract
        original_contract = nomount_contract.CONTRACT_PATH
        try:
            applied.test_exact_plan_pending_and_synthetic_freeze_with_sibling_preserved()
        finally:
            applied.doCleanups()
        self.assertEqual(nomount_contract.CONTRACT_PATH, original_contract)

    def test_actual_selected_native_pair(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = prior.fixture(root, data())
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                record = prior.read.integrate(root, *commits, source=source)
                self.assertEqual(prior.read.verify(root, *commits, source=source), record)
            fs = (root/'kernel/common/security/selinux/selinuxfs.c').read_text()
            hooks = (root/'kernel/common/security/selinux/hooks.c').read_text()
            worker = (root/'kernel/common/fs/susfs.c').read_text()
            self.assertIn('ksu_susfs_check_context(buf, size, &canon, &len)', fs)
            self.assertIn('SECURITY__COMPUTE_AV', fs)
            self.assertIn('PROCESS__DYNTRANSITION', hooks)
            self.assertIn('abort_creds(new);', hooks)
            self.assertIn('ksu_susfs_current_sid(value, size, &sid)', hooks)
            self.assertIn('O_RDONLY | O_NOATIME', worker)
            self.assertIn('#ifdef CONFIG_KSU_SUSFS_PRIORITY_UID_FILTER', worker)
            self.assertIn('static DECLARE_WORK(', worker)
            self.assertIn('config KSU_SUSFS_PRIORITY_UID_FILTER', (root/'kernel/BakaSU/kernel/Kconfig').read_text())

    def test_same_susfs_shape_at_new_identity_and_changed_bytes_reject(self):
        d = data(); d['susfs_commit'] = 'a'*40
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = prior.fixture(root, d)
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                prior.read.integrate(root, *commits, source=source)
                prior.read.verify(root, *commits, source=source)
            path = root/'susfs4ksu'/prior.read.PATCH
            path.write_text(path.read_text() + '\n')
            with mock.patch.object(subprocess, 'check_output', side_effect=git), self.assertRaises(ValueError):
                prior.read.verify(root, *commits, source=source)

    def test_executable_mode_mutations_reject_at_source_and_evidence_reader(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = prior.fixture(root, baka.capture())
            path = root/'kernel/BakaSU/kernel/selinux/selinux.h'
            path.chmod(0o755)
            with self.assertRaises(ValueError):
                bakasu_source.candidate(root/'kernel/BakaSU', source['identity'], source['hashes'], modes=source['modes'])
            with self.assertRaises(ValueError):
                bakasu_source.verify(root/'kernel/BakaSU', source=source)

    def test_all_regular_modes_and_proof_mode_mutations(self):
        import copy
        for integrated in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory); source, commits, git = prior.fixture(root, data())
                if integrated:
                    with mock.patch.object(subprocess, 'check_output', side_effect=git):
                        prior.read.integrate(root, *commits, source=source)
                else:
                    for n in bakasu_source.SOURCE_PATHS[:2]:
                        (root/'kernel/BakaSU'/n).write_text(source['files'][n])
                for name, mode in supported.MODES.items():
                    if mode == '120000': continue
                    path = root/'kernel/BakaSU'/name; original = path.stat().st_mode & 0o777
                    path.chmod(original | 0o111)
                    with self.subTest(integrated=integrated, name=name), self.assertRaisesRegex(ValueError, 'mode changed'):
                        if integrated:
                            bakasu_source.verify(root/'kernel/BakaSU', source=source, family='android12')
                        else:
                            bakasu_source.candidate(root/'kernel/BakaSU', source['identity'], source['hashes'], modes=source['modes'])
                    path.chmod(original)
                bad = copy.deepcopy(source); bad['modes']['kernel/selinux/selinux.h'] = '100755'
                with self.assertRaises(ValueError): bakasu_source.validate_closure(bad)
                bad = copy.deepcopy(source); del bad['modes']
                with self.assertRaises((ValueError, KeyError)): bakasu_source.validate_closure(bad)

    def test_git_modes_for_original_proof_and_priority_fail_before_writes(self):
        from tests.test_bakasu_preinit_correction import image
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source, commits, git = prior.fixture(root, data())
            before = image(root)
            for name in (*bakasu_source.SOURCE_PATHS, 'kernel/selinux/selinux.h'):
                def changed(command, **kwargs):
                    raw = git(command, **kwargs)
                    return raw.replace(b'100644 blob ', b'100755 blob ', 1) if command[3] == 'ls-tree' and command[-1] == name else raw
                with mock.patch.object(subprocess, 'check_output', side_effect=changed), self.assertRaises(hide.CompatibilityError):
                    hide.integrate_android12(root, *commits[:2], source)
                self.assertEqual(image(root), before)

    def test_source_producer_rejects_executable_git_mode(self):
        from tools import refresh_source_contract as producer
        source = baka.source(); identity = source['identity']
        def git(repository, *args):
            if args == ('rev-parse', '--is-shallow-repository'): return 'false'
            if args[0] == 'rev-parse':
                return identity['tag_commit'] if args[1].startswith('refs/tags/') else (
                    identity['commit'] if args[1].startswith('refs/audit/') else args[1].removesuffix('^{commit}'))
            if args[0] == 'merge-base': return args[1]
            if args[0] == 'rev-list': return str(identity['commit_count'])
            if args[0] == 'describe': return identity['tag']
            if args[0] == 'show': return source['files'][args[1].split(':', 1)[1]]
            if args[0] == 'ls-tree':
                n = args[-1]; raw = source['files'][n].encode()
                oid = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
                return f'{source["modes"][n]} blob {oid}\t{n}'
            raise AssertionError(args)
        def blob(repository, commit, name):
            return source['files'][name].encode(), dict(commit=commit, path=name,
                sha256=source['hashes'][name], mode='100755' if name == 'kernel/selinux/selinux.h' else '100644')
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(producer, 'blob', side_effect=blob):
            with self.assertRaisesRegex(producer.ContractError, 'Git mode changed'):
                producer.bakasu_snapshot(Path(directory)/'fixture.git', hide.A15_CURRENT, identity['commit'],
                    'android12-5.10', git, Path(directory))


class ActualLifecycleTests(prior.Run834LifecycleTests):
    capture = staticmethod(data)

    def emit_calibration(self, fixture, plan):
        from tools import susfs_statfs_context as statfs
        source_root = fixture.root/'actual-source'
        source, commits, git = prior.fixture(source_root, data())
        with mock.patch.object(subprocess, 'check_output', side_effect=git):
            statfs.integrate(source_root, *commits[:2])
            prior.read.integrate(source_root, *commits, source=source)
            evidence = bakasu_source.verify(source_root/'kernel/BakaSU', source=source, family='android12')
        self.assertEqual(evidence, plan['bakasu_source'])
        result = fixture.root/'SYNTHETIC-emitted-calibration.json'
        self.run_emitter(fixture, plan, 'write_calibration_result', result)
        from tools import refresh_android12_components as refresh
        text = fixture.build.read_text()
        bad = json.loads(result.read_text())
        bad['bakasu_source']['upstream_source_modes']['kernel/selinux/selinux.h'] = '100755'
        with self.assertRaisesRegex(refresh.RefreshError, 'source proof mismatch'):
            refresh.parse_calibration(json.dumps(bad).encode(), plan_bytes=fixture.plan_path.read_bytes(),
                repository_commit='b'*40, run_id='123', run_attempt='1',
                expected_kernel_release=refresh.one_assignment(text, 'EXPECTED_KERNEL_RELEASE'),
                expected_toolchain_name=refresh.one_assignment(text, 'TOOLCHAIN_NAME'),
                expected_toolchain_version=refresh.one_assignment(text, 'TOOLCHAIN_CLANG_VERSION'), build_text=text)
        return result

    def check_provenance(self, fixture, plan):
        output = fixture.root/'SYNTHETIC-emitted-provenance.json'
        self.run_emitter(fixture, plan, 'write_provenance_manifest', output)
        result = json.loads(output.read_text())
        self.assertEqual(result['dependencies']['bakasu_source'], plan['bakasu_source'])
        self.assertEqual(result['component_identities']['BakaSU']['source_transformation']['upstream_source_modes'], supported.MODES)
        from tools import gki_archive_provenance
        original = subprocess.check_output
        def repository_identity(command, **kwargs):
            if command == ['git', '-C', str(fixture.root), 'rev-parse', 'HEAD']:
                return 'b'*40 + '\n'  # Owned synthetic lifecycle repository identity.
            return original(command, **kwargs)
        with mock.patch.object(subprocess, 'check_output', side_effect=repository_identity):
            archived = gki_archive_provenance.provenance('android12', fixture.root,
                fixture.root/'SYNTHETIC-payload', fixture.root/'actual-source', fixture.root/'SYNTHETIC-phases.json')
        self.assertEqual(archived['bakasu_source'], plan['bakasu_source'])

    def run_emitter(self, fixture, plan, function, output):
        """Run the production Python emitter with explicitly synthetic payloads."""
        root = fixture.root; text = fixture.build.read_text()
        block = text.split(function + '() {', 1)[1]
        marker = "python3 <<'PY'\n" if function == 'write_calibration_result' else "python3 - \"$staged_manifest\" <<'PY'\n"
        prefix, program = block.split(marker, 1); program = program.split('\nPY\n', 1)[0]
        constants = dict(re.findall(r'^readonly ([A-Z0-9_]+)="([^"\n]*)"$', text, re.M))
        mapping = dict(re.findall(r'((?:CAL|PROV)_[A-Z0-9_]+)="\$([A-Za-z_][A-Za-z0-9_]*)"', prefix))
        env = dict(os.environ, PYTHONPATH=str(prior.ROOT/'tools'), BAKASU_WORKSPACE=str(root))
        env.update({k: constants[v] for k, v in mapping.items() if v in constants})
        payload = root/'SYNTHETIC-payload'; payload.write_bytes(b'SYNTHETIC-no-kernel-build')
        def record(name, value):
            path = root/name; path.write_text(json.dumps(value)); return str(path)
        source_root = root/'actual-source'
        phases = dict(schema_version=1, policy='frozen-immutable-pins', identity=plan['kernelsu'],
                      phases=['pre_build', 'post_compile', 'pre_package'])
        phase_path = record('SYNTHETIC-phases.json', phases)
        evidence = str(source_root/'bakasu-source.json')
        env.update(CAL_OUTPUT=str(output), CAL_PLAN=str(fixture.plan_path),
            CAL_EXPECTED_PLAN_SHA256=hashlib.sha256(fixture.plan_path.read_bytes()).hexdigest(),
            CAL_REPOSITORY_COMMIT='b'*40, CAL_RUN_ID='123', CAL_RUN_ATTEMPT='1',
            CAL_NORMAL_HASH='e'*64, CAL_CONFIG_HASH='f'*64, CAL_KERNELSU_FRESHNESS=phase_path,
            CAL_BAKASU_SOURCE=evidence, CAL_NOMOUNT_CONTRACT=str(root/'.github/config/nomount.json'))
        if function == 'write_provenance_manifest':
            for key in re.findall(r'file_record\(os.environ\["([A-Z0-9_]+)"\]\)', program):
                env[key] = str(payload)  # Synthetic payload/file-record fixtures, never upstream evidence.
            archive = root/'SYNTHETIC-image.zip'
            with zipfile.ZipFile(archive, 'w') as z: z.writestr('Image', payload.read_bytes())
            env.update(PROV_ARCHIVE=str(archive), PROV_KERNELSU_FRESHNESS=phase_path, PROV_BAKASU_SOURCE=evidence,
                PROV_BBG_TREE=plan['components']['BASEBAND_GUARD_COMMIT']['new_tree'], PROV_BBG_VERSION='synthetic',
                PROV_CLANG_VERSION=constants['TOOLCHAIN_CLANG_VERSION'], PROV_LLD_VERSION=constants['TOOLCHAIN_LLD_VERSION'],
                PROV_COMMON_SOURCE_COMMIT=plan['selected_source']['selected_head_commit'], PROV_COMMON_DERIVED_COMMIT='b'*40,
                PROV_COMPILED_CONFIG_INVENTORY=record('SYNTHETIC-inventory.json', dict(compiler_identity={}, feature_audit={}, kernelsu_identity=plan['kernelsu'], nomount_identity=plan['nomount'])),
                PROV_CCACHE_EVIDENCE=record('SYNTHETIC-ccache.json', {}),
                PROV_NOMOUNT_COMMIT=plan['nomount']['commit'], PROV_NOMOUNT_KERNEL_SOURCE_TREE=plan['nomount']['kernel_source_tree'],
                PROV_NOMOUNT_MODULE_ASSET_SHA256=plan['nomount']['module_asset_sha256'],
                PROV_NORMAL_RELEASE=constants['EXPECTED_KERNEL_RELEASE'],
                PROV_REFRESH_APPROVAL=str(root/'reproducibility/latest-component-refresh-approval.json'),
                PROV_REFRESH_PLAN=str(fixture.plan_path), PROV_REPOSITORY_COMMIT='b'*40,
                PROV_SOURCE_DATE_EPOCH=constants['FIXED_SOURCE_DATE_EPOCH'],
                PROV_SUSFS_READ_CONTEXT=str(source_root/'susfs-read-context.json'),
                PROV_SUSFS_STATFS_CONTEXT=str(source_root/'susfs-statfs-context.json'), PROV_SUSFS_VERSION='fixture',
                PROV_TOOLCHAIN_ARCHIVE_TRANSPORT_SHA256='0'*64)
        required = set(re.findall(r'os.environ\["([A-Z0-9_]+)"\]', program))
        self.assertFalse(required - set(env), required - set(env))
        result = subprocess.run([sys.executable, '-c', program, str(output)], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
