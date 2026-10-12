"""run662: exact upstream Kbuild through Android 5.10 make, without compiling."""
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

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA = json.loads(gzip.decompress((ROOT / 'tests/fixtures/android12-run662-kbuild.json.gz').read_bytes()))
RUN701 = json.loads(gzip.decompress((ROOT / 'tests/fixtures/android12-run701-kbuild.json.gz').read_bytes()))
NEW_RAW = RUN701['KernelSU-Next/kernel/Kbuild']['text'].encode()
RAW = DATA['KernelSU-Next/kernel/Kbuild']['text'].encode()
GUARD = b'ifneq ($(filter scripts/Makefile.build %/Makefile.build,$(MAKEFILE_LIST)),)\n'
REQUIREMENT = RAW.split(b'\n\nkernelsu-objs :=', 1)[0] + b'\n'
FIXED = GUARD + REQUIREMENT + b'endif\n' + RAW[len(REQUIREMENT):]
# Exact 8e5145bd65852590cb180e09f2a6a1519a728ec5 Kbuild: the sole delta
# from the reviewed run701 source. Reuse that fixture's real Android callers.
LIVE_COMMIT = '8e5145bd65852590cb180e09f2a6a1519a728ec5'
LIVE_RAW = NEW_RAW.replace(b'kernelsu-objs += feature/kernel_umount.o\n',
                           b'kernelsu-objs += feature/kernel_umount.o\n'
                           b'kernelsu-objs += feature/module_blacklist.o\n')


def adapter():
    from tools import kernelsu_kbuild_context
    return kernelsu_kbuild_context


class KbuildContextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        for key, record in getattr(self, 'data', DATA).items():
            raw = record['text'].encode()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), record['sha256'])
            if key.startswith('common/'):
                path = self.root / key.removeprefix('common/')
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
        self.kbuild = self.root / 'drivers/kernelsu/Kbuild'
        self.kbuild.parent.mkdir(parents=True)
        (self.root / 'drivers/Makefile').write_text('obj-$(CONFIG_KSU) += kernelsu/\n')
        (self.root / 'parse.mk').write_text('.PHONY: probe\nprobe: ; @:\n')

    def make(self, raw, kind='clean', *args):
        self.kbuild.write_bytes(raw)
        command = ['make', '--no-print-directory', '-rR', '-f', 'scripts/Makefile.' + kind,
                   'srctree=.', 'objtree=.', 'obj=drivers' if kind == 'clean' else 'obj=drivers/kernelsu',
                   'SRCARCH=arm64', 'ARCH=arm64', 'CC=false', 'HOSTCC=false',
                   'clean=-f scripts/Makefile.clean obj', *args]
        if kind == 'build':
            # Real Makefile.build parses the real Kbuild; only this inert target runs.
            command += ['-f', 'parse.mk', 'probe']
        result = subprocess.run(command, cwd=self.root, capture_output=True, text=True, timeout=15)
        print('COMMAND:', ' '.join(command), '\nEXIT:', result.returncode,
              '\n' + result.stdout + result.stderr)
        return result

    def test_clean_without_config(self):
        # Before the production adapter exists, integration leaves these bytes alone.
        # This gives the RED the exact run662 make diagnostic, not an ImportError.
        raw = adapter().adapt(RAW) if importlib.util.find_spec('tools.kernelsu_kbuild_context') else RAW
        self.assertFalse((self.root / '.config').exists())
        result = self.make(raw)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / '.config').exists())

    def test_original_reproduces_run662(self):
        result = self.make(RAW)
        self.assertEqual(result.returncode, 2)
        self.assertIn('KernelSU requires either CONFIG_KPROBES=y or CONFIG_KSU_SUSFS=y', result.stderr)
        self.assertIn('scripts/Makefile.clean:71', result.stderr)

    def test_default_and_explicit_build_reject_invalid_config(self):
        raw = adapter().adapt(RAW)
        for config in ((), ('CONFIG_KPROBES=n', 'CONFIG_KSU_SUSFS=n'),
                       ('CONFIG_KPROBES=m', 'CONFIG_KSU_SUSFS=m')):
            result = self.make(raw, 'build', *config)
            self.assertEqual(result.returncode, 2)
            self.assertIn('KernelSU requires either', result.stderr)

    def test_configured_build_parsing(self):
        for config in ('CONFIG_KPROBES=y', 'CONFIG_KSU_SUSFS=y'):
            result = self.make(adapter().adapt(RAW), 'build', config)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_mixed_goals_do_not_disable_build_validation(self):
        # Android's mixed-build dispatch runs each goal in a separate make.
        # Also pass hostile mixed MAKECMDGOALS directly into the build traversal.
        raw = adapter().adapt(RAW)
        self.assertEqual(self.make(raw).returncode, 0)
        for goals in ('clean all', 'mrproper all', 'mrproper defconfig all', 'olddefconfig all'):
            result = self.make(raw, 'build', 'MAKECMDGOALS=' + goals)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('KernelSU requires either', result.stderr)

    def test_initial_config_context_and_default_compilation(self):
        self.kbuild.write_bytes(adapter().adapt(RAW))
        for goal in ('defconfig', 'olddefconfig', 'gki_defconfig', 'menuconfig'):
            # Config-independent inclusion must not require a generated config.
            result = subprocess.run(['make', '-rR', '-f', str(self.kbuild), '-f', 'parse.mk',
                                     'srctree=.', 'MAKECMDGOALS=' + goal, 'probe'],
                                    cwd=self.root, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.make(adapter().adapt(RAW), 'build', 'MAKECMDGOALS=').returncode, 2)

    def test_narrow_shape_idempotence_and_already_fixed_upstream(self):
        self.assertEqual(adapter().adapt(RAW), FIXED)
        self.assertEqual(adapter().adapt(FIXED), FIXED)
        self.assertEqual(adapter().adapt(adapter().adapt(RAW)), FIXED)
        self.assertEqual(self.make(adapter().adapt(FIXED)).returncode, 0)
        self.assertEqual(self.make(adapter().adapt(FIXED), 'build').returncode, 2)
        for raw in (RAW + REQUIREMENT, RAW.replace(b'CONFIG_KPROBES)),y)', b'CONFIG_KPROBES)),m)'),
                    b'ifdef CONFIG_KSU\n' + RAW + b'endif\n',
                    RAW.replace(REQUIREMENT, b''), FIXED + REQUIREMENT):
            with self.subTest(raw=raw[:100]), self.assertRaisesRegex(ValueError, 'shape'):
                adapter().adapt(raw)

    def test_production_a12_boundary(self):
        text = (ROOT / 'build-gki-5.10.sh').read_text()
        setup = text.split('setup_kernelsu() {', 1)[1].split('\nsetup_susfs()', 1)[0]
        self.assertIn('tools/kernelsu_kbuild_context.py" adapt', setup)
        finish = text.split('  if [[ "$SOURCE_ONLY" == 1 ]]; then')[-1]
        self.assertLess(finish.index('tools/kernelsu_kbuild_context.py" preflight'),
                        finish.index('tools/refresh_source_contract.py" finish'))
        self.assertNotIn('kernelsu_kbuild_context', (ROOT / 'build-gki-6.6.sh').read_text())

    def test_bound_provenance_repeat_and_tampering(self):
        module = adapter()
        commit = DATA['KernelSU-Next/kernel/Kbuild']['commit']
        repo = self.root / 'kernel/KernelSU-Next'
        path = repo / 'kernel/Kbuild'
        path.parent.mkdir(parents=True)
        versioned = RAW.replace(b'KSU_VERSION_FALLBACK := 1\n', b'KSU_VERSION_FALLBACK := 33275\n').replace(
            b'KSU_VERSION_TAG_FALLBACK := v0.0.1\n', b'KSU_VERSION_TAG_FALLBACK := v3.3.0\n')
        path.write_bytes(versioned)
        path.chmod(0o640)
        with mock.patch.object(module, 'upstream', return_value=RAW):
            record = module.integrate(self.root, commit, '33275', 'v3.3.0')
            self.assertEqual(record['upstream_sha256'], hashlib.sha256(RAW).hexdigest())
            self.assertEqual(record['integrated_sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
            self.assertEqual(module.integrate(self.root, commit, '33275', 'v3.3.0'), record)
            self.assertEqual(module.verify(self.root, commit, '33275', 'v3.3.0'), record)
            for key in record:
                altered = dict(record, **{key: 'tampered'})
                (self.root / module.EVIDENCE).write_text(json.dumps(altered))
                with self.subTest(key=key), self.assertRaises(ValueError):
                    module.verify(self.root, commit, '33275', 'v3.3.0')
            (self.root / module.EVIDENCE).write_text(json.dumps(record))
            path.write_bytes(path.read_bytes() + b'# tampered\n')
            with self.assertRaises(ValueError):
                module.verify(self.root, commit, '33275', 'v3.3.0')
            with self.assertRaises(ValueError):
                module.integrate(self.root, commit, '33275', 'v3.3.0')

    def test_source_only_probe_rejects_original_and_checks_real_make(self):
        module = adapter()
        with self.assertRaisesRegex(ValueError, 'clean'):
            module.preflight(RAW, self.root, self.root / 'red-probe')
        report = module.preflight(module.adapt(RAW), self.root, self.root / 'green-probe')
        self.assertFalse(report['compilation_performed'])
        self.assertGreaterEqual(len(report['checks']), 8)
        self.assertTrue(all(item['passed'] for item in report['checks']))
        self.assertFalse((self.root / 'green-probe/drivers/kernelsu/run662-clean-sentinel').exists())

    def test_generated_auto_conf_is_read_by_real_build_caller(self):
        config = self.root / 'include/config/auto.conf'
        config.parent.mkdir(parents=True)
        for value in ('y', 'n'):
            config.write_text('CONFIG_KSU=y\nCONFIG_KSU_SUSFS=' + value + '\n')
            result = self.make(adapter().adapt(RAW), 'build')
            self.assertEqual(result.returncode, 0 if value == 'y' else 2, result.stderr)

    def test_evidence_consumers_require_verified_adaptation(self):
        from tools import refresh_source_contract as source
        text = (ROOT / 'build-gki-5.10.sh').read_text()
        identities = text.split('assert_component_identities() {', 1)[1].split('\n}', 1)[0]
        self.assertIn('tools/kernelsu_kbuild_context.py" verify', identities)
        self.assertIn('PROV_KERNELSU_KBUILD_CONTEXT=', text)
        root = self.root
        manifest = root / 'manifest.xml'
        manifest.write_text('test manifest')
        inputs = dict(manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
                      projects=[dict(path='build', commit='b' * 40), dict(path='common', commit='c' * 40)])
        (root / 'source-inputs.json').write_text(json.dumps(inputs))
        for name in ('kernel/build', 'kernel/common', 'kernel/KernelSU-Next', 'susfs4ksu'):
            (root / name / '.git').mkdir(parents=True)
        (root / 'kernelsu-official-freshness.json').write_text(json.dumps(dict(pre_build=dict(
            identity=dict(version=33275, tag='v3.3.0')))))
        def git(command, **kwargs):
            if 'diff' in command:
                return b''
            directory = pathlib.Path(command[2]).name
            return {'build': 'b', 'common': 'c', 'KernelSU-Next': 'd', 'susfs4ksu': 'e'}[directory] * 40
        with mock.patch.object(source.subprocess, 'check_output', side_effect=git), \
                mock.patch('tools.susfs_statfs_context.verify', return_value={'validated': True}), \
                mock.patch('tools.susfs_read_context.verify', return_value={'validated': True}):
            with mock.patch.object(adapter(), 'verify', return_value={'validated': True}) as verify:
                source.finish(manifest, root)
                self.assertEqual(json.loads((root / 'source-integration.json').read_text())[
                    'kernelsu_kbuild_context'], {'validated': True})
                verify.assert_called_once_with(root, 'd' * 40, '33275', 'v3.3.0')
            with mock.patch.object(adapter(), 'verify', side_effect=ValueError('tampered')):
                with self.assertRaisesRegex(ValueError, 'tampered'):
                    source.finish(manifest, root)


class Run701ContextTests(unittest.TestCase):
    data = RUN701
    setUp = KbuildContextTests.setUp
    make = KbuildContextTests.make

    def test_exact_reviewed_source_and_unknown_absent_policy(self):
        self.assertEqual(hashlib.sha1(b'blob ' + str(len(NEW_RAW)).encode() + b'\0' + NEW_RAW).hexdigest(),
                         'ed039d117c398999ef4f93f1477d2684152e41ff')
        self.assertEqual(adapter().adapt(NEW_RAW), NEW_RAW)
        self.assertEqual(adapter().adapt(adapter().adapt(NEW_RAW)), NEW_RAW)
        for raw in (NEW_RAW + b'\n', NEW_RAW.replace(b'core/init.o', b'core/other.o'),
                    RAW.replace(REQUIREMENT, b''), NEW_RAW + REQUIREMENT,
                    NEW_RAW.replace(b'KSU_VERSION_FALLBACK := 1\n', b'KSU_VERSION_FALLBACK := 33312\n')):
            with self.subTest(raw=raw[:80]), self.assertRaises(ValueError):
                adapter().adapt(raw)

    def test_version_only_integration_and_evidence_tampering(self):
        module = adapter()
        commit = RUN701['KernelSU-Next/kernel/Kbuild']['commit']
        path = self.root / 'kernel/KernelSU-Next/kernel/Kbuild'
        path.parent.mkdir(parents=True)
        versioned = NEW_RAW.replace(b'KSU_VERSION_FALLBACK := 1\n', b'KSU_VERSION_FALLBACK := 33312\n').replace(
            b'KSU_VERSION_TAG_FALLBACK := v0.0.1\n', b'KSU_VERSION_TAG_FALLBACK := v3.4.0\n')
        path.write_bytes(versioned)
        path.chmod(0o640)
        with mock.patch.object(module, 'upstream', return_value=NEW_RAW):
            record = module.integrate(self.root, commit, '33312', 'v3.4.0')
            self.assertEqual(path.read_bytes(), versioned)
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
            self.assertEqual(record['mode'], 'upstream-requirement-absent')
            self.assertEqual(record['requirement_context'], 'not-applicable')
            self.assertEqual(record['commit'], commit)
            self.assertEqual(record['upstream_sha256'], hashlib.sha256(NEW_RAW).hexdigest())
            self.assertEqual(record['integrated_sha256'], hashlib.sha256(versioned).hexdigest())
            self.assertEqual(module.integrate(self.root, commit, '33312', 'v3.4.0'), record)
            self.assertEqual(module.verify(self.root, commit, '33312', 'v3.4.0'), record)
            for key in record:
                (self.root / module.EVIDENCE).write_text(json.dumps(dict(record, **{key: 'tampered'})))
                with self.subTest(key=key), self.assertRaises(ValueError):
                    module.verify(self.root, commit, '33312', 'v3.4.0')
            (self.root / module.EVIDENCE).write_text(json.dumps(record))
            for version, tag in (('33313', 'v3.4.0'), ('33312', 'v3.4.1'), ('x', 'v3.4.0')):
                with self.assertRaises(ValueError):
                    module.verify(self.root, commit, version, tag)
            path.write_bytes(versioned + b'# tampered\n')
            with self.assertRaises(ValueError):
                module.integrate(self.root, commit, '33312', 'v3.4.0')
            with self.assertRaises(ValueError):
                module.verify(self.root, commit, '33312', 'v3.4.0')
            path.unlink()
            path.symlink_to(self.kbuild)
            self.kbuild.write_bytes(versioned)
            with self.assertRaises(ValueError):
                module.integrate(self.root, commit, '33312', 'v3.4.0')

    def test_source_commit_validation_remains_mandatory(self):
        module = adapter()
        commit = RUN701['KernelSU-Next/kernel/Kbuild']['commit']
        with mock.patch.object(module.subprocess, 'check_output', return_value=b'0' * 40 + b'\n') as git:
            with self.assertRaisesRegex(ValueError, 'commit changed'):
                module.expected(self.root, commit, '33312', 'v3.4.0')
            self.assertEqual(git.call_count, 1)
        with self.assertRaisesRegex(ValueError, 'invalid.*commit'):
            module.upstream(self.root, 'HEAD')

    def test_source_finish_consumes_verified_absent_policy_evidence(self):
        from tools import refresh_source_contract as source
        module = adapter()
        commit = RUN701['KernelSU-Next/kernel/Kbuild']['commit']
        manifest = self.root / 'manifest.xml'
        manifest.write_text('test manifest')
        (self.root / 'source-inputs.json').write_text(json.dumps(dict(
            manifest_sha256=module.sha(manifest.read_bytes()),
            projects=[dict(path='build', commit='b' * 40), dict(path='common', commit='c' * 40)])))
        for name in ('kernel/build', 'kernel/common', 'kernel/KernelSU-Next', 'susfs4ksu'):
            (self.root / name / '.git').mkdir(parents=True)
        path = self.root / 'kernel/KernelSU-Next/kernel/Kbuild'
        path.parent.mkdir()
        path.write_bytes(module.substitute_version(NEW_RAW, '33312', 'v3.4.0'))
        (self.root / 'kernelsu-official-freshness.json').write_text(json.dumps(dict(
            pre_build=dict(identity=dict(version=33312, tag='v3.4.0')))))
        def git(command, **kwargs):
            if 'diff' in command:
                return b''
            return {'build': 'b' * 40, 'common': 'c' * 40, 'KernelSU-Next': commit,
                    'susfs4ksu': 'e' * 40}[pathlib.Path(command[2]).name]
        with mock.patch.object(module, 'upstream', return_value=NEW_RAW), \
                mock.patch.object(source.subprocess, 'check_output', side_effect=git), \
                mock.patch('tools.susfs_statfs_context.verify', return_value={'validated': True}), \
                mock.patch('tools.susfs_read_context.verify', return_value={'validated': True}):
            record = module.integrate(self.root, commit, '33312', 'v3.4.0')
            source.finish(manifest, self.root)
            self.assertEqual(json.loads((self.root / 'source-integration.json').read_text())[
                'kernelsu_kbuild_context'], record)
            path.write_bytes(path.read_bytes() + b'\n')
            with self.assertRaisesRegex(ValueError, 'integrated Kbuild changed'):
                source.finish(manifest, self.root)

    def test_real_make_preflight_both_shapes_and_tampered_input(self):
        module = adapter()
        for label, raw, absent in (('legacy', FIXED, False), ('run701', NEW_RAW, True)):
            report = module.preflight(raw, self.root, self.root / label)
            self.assertFalse(report['compilation_performed'])
            self.assertEqual(len(report['checks']), 11)
            for check in report['checks']:
                negative = check['name'] in ('build-no-config', 'default-build-no-config',
                                           'mixed-clean', 'mixed-mrproper', 'mixed-config')
                self.assertTrue(check['passed'])
                self.assertEqual(check['exit_code'], 2 if negative and not absent else 0)
        versioned = NEW_RAW.replace(b'KSU_VERSION_FALLBACK := 1\n', b'KSU_VERSION_FALLBACK := 33312\n').replace(
            b'KSU_VERSION_TAG_FALLBACK := v0.0.1\n', b'KSU_VERSION_TAG_FALLBACK := v3.4.0\n')
        module.preflight(versioned, self.root, self.root / 'versioned',
                         source=NEW_RAW, version='33312', tag='v3.4.0')
        with self.assertRaises(ValueError):
            module.preflight(versioned + b'\n', self.root, self.root / 'tampered',
                             source=NEW_RAW, version='33312', tag='v3.4.0')


class LiveContextTests(unittest.TestCase):
    data = RUN701
    raw = LIVE_RAW
    commit = LIVE_COMMIT
    blob = "06dd9962c74949854a8359ded7c9ccdc52564dd6"
    version = "33340"
    setUp = KbuildContextTests.setUp

    def test_exact_reviewed_live_source_and_unknown_shapes(self):
        module = adapter()
        self.assertEqual(hashlib.sha1(b'blob ' + str(len(self.raw)).encode() + b'\0' + self.raw).hexdigest(),
                         self.blob)
        self.assertEqual(module.classify(self.raw), 'upstream-requirement-absent')
        self.assertEqual(module.adapt(self.raw), self.raw)
        self.assertEqual(module.adapt(module.adapt(self.raw)), self.raw)
        for raw in (self.raw + b'\n', self.raw + REQUIREMENT,
                    self.raw.replace(b'feature/module_blacklist.o', b'feature/unknown.o'),
                    self.raw.replace(b'CONFIG_KPROBES)),y)', b'CONFIG_KPROBES)),m)'),
                    module.substitute_version(self.raw, self.version, 'v3.4.1')):
            with self.subTest(raw=raw[:100]), self.assertRaisesRegex(ValueError, 'shape'):
                module.adapt(raw)

    def test_live_version_only_integration_and_bound_evidence(self):
        module = adapter()
        path = self.root / 'kernel/KernelSU-Next/kernel/Kbuild'
        path.parent.mkdir(parents=True)
        versioned = module.substitute_version(self.raw, self.version, 'v3.4.1')
        path.write_bytes(versioned)
        path.chmod(0o640)
        with mock.patch.object(module, 'upstream', return_value=self.raw):
            record = module.integrate(self.root, self.commit, self.version, 'v3.4.1')
            self.assertEqual(path.read_bytes(), versioned)
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
            self.assertEqual(record['mode'], 'upstream-requirement-absent')
            self.assertEqual(record['requirement_context'], 'not-applicable')
            self.assertEqual(record['commit'], self.commit)
            self.assertEqual(record['version'], self.version)
            self.assertEqual(record['tag'], 'v3.4.1')
            self.assertEqual(record['upstream_sha256'], module.sha(self.raw))
            self.assertEqual(record['integrated_sha256'], module.sha(versioned))
            self.assertEqual(module.integrate(self.root, self.commit, self.version, 'v3.4.1'), record)
            self.assertEqual(module.verify(self.root, self.commit, self.version, 'v3.4.1'), record)
            for key in record:
                (self.root / module.EVIDENCE).write_text(json.dumps(dict(record, **{key: 'tampered'})))
                with self.subTest(key=key), self.assertRaises(ValueError):
                    module.verify(self.root, self.commit, self.version, 'v3.4.1')
            (self.root / module.EVIDENCE).write_text(json.dumps(record))
            for version, tag in (('33341', 'v3.4.1'), (self.version, 'v3.4.2')):
                with self.assertRaises(ValueError):
                    module.verify(self.root, self.commit, version, tag)
            path.write_bytes(versioned + b'# tampered\n')
            with self.assertRaises(ValueError):
                module.integrate(self.root, self.commit, self.version, 'v3.4.1')
            with self.assertRaises(ValueError):
                module.verify(self.root, self.commit, self.version, 'v3.4.1')

    def test_live_real_make_contexts_and_version_injection(self):
        module = adapter()
        versioned = module.substitute_version(self.raw, self.version, 'v3.4.1')
        scratch = self.root / 'live-probe'
        report = module.preflight(versioned, self.root, scratch,
                                  source=self.raw, version=self.version, tag='v3.4.1')
        self.assertFalse(report['compilation_performed'])
        self.assertEqual(len(report['checks']), 11)
        for check in report['checks']:
            self.assertTrue(check['passed'])
            self.assertEqual(check['exit_code'], 0)
        log = (scratch / 'build-no-config.log').read_text()
        self.assertIn('version fallback: ' + self.version, log)
        self.assertIn('tag fallback: v3.4.1', log)
        with self.assertRaisesRegex(ValueError, 'differs from verified source'):
            module.preflight(versioned + b'\n', self.root, self.root / 'tampered-probe',
                             source=self.raw, version=self.version, tag='v3.4.1')


class Integration6929ContextTests(LiveContextTests):
    fixture_bytes = (ROOT / 'tests/fixtures/android12-6929c163-kbuild.json').read_bytes()
    fixture = json.loads(fixture_bytes)
    raw = fixture['text'].encode()
    commit = '6929c16375c0bf71974bef3d79e48485a8d0d54a'
    blob = '43fc4b2c4e376be55935de08d0886103bfbab796'
    version = '33342'

    def test_immutable_fixture_and_only_reviewed_object_addition(self):
        self.assertEqual(hashlib.sha256(self.fixture_bytes).hexdigest(),
                         'efd3331a805d44244659185696d9321b55b414475608f02f1d43fe7a79ef0d28')
        self.assertEqual(self.fixture['commit'], self.commit)
        self.assertEqual(self.fixture['blob'], self.blob)
        self.assertEqual(self.fixture['path'], 'kernel/Kbuild')
        self.assertEqual(adapter().sha(self.raw), self.fixture['sha256'])
        self.assertEqual(self.fixture['sha256'],
                         '5de98a5add875dd02f62008bc68eee1c84dc57353a65cc8eb04d6950e3816e3b')
        addition = b'kernelsu-objs += feature/shell_su_adb_only.o\n'
        self.assertEqual(self.raw.count(addition), 1)
        self.assertEqual(self.raw.replace(addition, b''), LIVE_RAW)

    def test_malicious_mutations_head_and_symlink_rejected(self):
        module = adapter()
        for raw in (self.raw + b'$(error injected)\n',
                    self.raw.replace(b'feature/shell_su_adb_only.o', b'feature/unknown.o'),
                    self.raw.replace(b'CONFIG_KSU_DEBUG', b'CONFIG_KSU_UNKNOWN')):
            with self.subTest(raw=raw[:100]), self.assertRaisesRegex(ValueError, 'shape'):
                module.adapt(raw)
        with mock.patch.object(module.subprocess, 'check_output', return_value=b'0' * 40 + b'\n') as git:
            with self.assertRaisesRegex(ValueError, 'commit changed'):
                module.expected(self.root, self.commit, self.version, 'v3.4.1')
            self.assertEqual(git.call_count, 1)
        path = self.root / 'kernel/KernelSU-Next/kernel/Kbuild'
        path.parent.mkdir(parents=True)
        self.kbuild.write_bytes(module.substitute_version(self.raw, self.version, 'v3.4.1'))
        path.symlink_to(self.kbuild)
        with mock.patch.object(module, 'upstream', return_value=self.raw):
            for operation in (module.integrate, module.verify):
                with self.subTest(operation=operation.__name__), self.assertRaises(ValueError):
                    operation(self.root, self.commit, self.version, 'v3.4.1')


if __name__ == '__main__':
    unittest.main()
