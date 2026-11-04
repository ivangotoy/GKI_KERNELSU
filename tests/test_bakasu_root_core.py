"""Bounded BOTH-family root core checks; no kernel compilation or Git writes."""
import ast
import copy
import gzip
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _disk_scratch

from tools import bakasu_contract as contract, bakasu_source as source
from tools import gki_6_6_contract, susfs_read_context as read
from tools.susfs_patch_contract import isolated_apply

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests/fixtures/bakasu-9097b1a1'
PATCH = json.loads((ROOT / 'tests/fixtures/susfs-82f08351-android12.patch.json').read_text()).encode('utf-8')
BASE_DATA = json.loads(gzip.decompress((ROOT / 'tests/fixtures/android12-run663-read.json.gz').read_bytes()))['base']
BASE = BASE_DATA['text'].encode()
SUSFS = '82f08351fadb8b19dd6591bd14634d02ad832145'


def fixture_bytes(path):
    if path.suffix == '.c' and path.name == 'ksud_integration.c':
        return json.loads(path.with_suffix('.c.json').read_text()).encode('utf-8')
    return path.read_bytes()


def copy_fixture(destination):
    shutil.copytree(FIXTURE, destination)
    encoded = destination / 'kernel/runtime/ksud_integration.c.json'
    encoded.with_suffix('').write_bytes(json.loads(encoded.read_text()).encode('utf-8'))
    encoded.unlink()
    return destination


def selected_fixture(destination, selected):
    if selected is None:
        return copy_fixture(destination)
    for name in source.validate_closure(selected):
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = source.source_file(selected, name)
        mode = selected.get('modes', {}).get(name)
        if mode == '120000':
            path.symlink_to(raw)
        else:
            path.write_text(raw)
            if mode is not None:
                path.chmod(int(mode, 8) & 0o777)
    return destination


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'tools' / filename)
    result = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "path", [str(ROOT / "tools"), *sys.path]):
        spec.loader.exec_module(result)
    return result


class BakaRootCoreTests(unittest.TestCase):
    def scratch(self):
        directory = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    def caller(self):
        root = self.scratch()
        path = root / 'fs/read_write.c'
        path.parent.mkdir(); path.write_bytes(BASE)
        self.assertEqual(hashlib.sha256(BASE).hexdigest(), BASE_DATA['sha256'])
        self.assertEqual(hashlib.sha256(PATCH).hexdigest(), '279a4b6e38dc47b418ebb02d3cf2a2efdfd0c1e39eef60012aaff4fa47df3d4b')
        for options in (('--check',), ()):
            result = isolated_apply(root, PATCH, '--include=fs/read_write.c', *options)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
        return path.read_bytes()

    def runtime(self):
        return tuple(fixture_bytes(FIXTURE / ('kernel/runtime/' + name))
                     for name in ('ksud_integration.c', 'ksud.h'))

    def test_exact_patch_actual_int_abi_two_site_delta_and_idempotence(self):
        before = self.caller()
        definition, header = self.runtime()
        after = read.adapt(before, definition, header)
        self.assertNotIn(read.NAME, header)
        self.assertIn(read.SIGNATURE + b'\n{', definition)
        self.assertTrue(read.SIGNATURE.startswith(b'int '))
        self.assertEqual(after.replace(read.DECL, read.OLD_DECL).replace(read.CALL, read.OLD_CALL), before)
        self.assertEqual(read.adapt(after, definition, header), after)

    def test_read_rejects_drift_partial_duplicate_and_changed_scope(self):
        before = self.caller(); definition, header = self.runtime()
        for bad in (before + read.OLD_DECL, before.replace(read.OLD_DECL, read.DECL),
                    before.replace(read.OLD_CALL, read.CALL),
                    before.replace(b'static_branch_unlikely', b'static_branch_likely'),
                    b'#ifdef OTHER\n' + before + b'#endif\n'):
            with self.assertRaises(ValueError): read.adapt(bad, definition, header)
        for d, h in ((definition + b'\n', header), (definition, header + b'\n'),
                     (definition.replace(read.SIGNATURE, read.SIGNATURE.replace(b'int ', b'void ', 1)), header),
                     (definition, header + read.SIGNATURE + b';\n')):
            with self.assertRaises(ValueError): read.adapt(before, d, h)

    def test_read_provenance_reapplication_and_immutable_inputs(self):
        root = self.scratch(); before = self.caller(); definition, header = self.runtime()
        items = {
            ('susfs4ksu', read.PATCH): (SUSFS, PATCH),
            ('kernel/common', 'fs/read_write.c'): (BASE_DATA['commit'], BASE),
            ('kernel/BakaSU', 'kernel/runtime/ksud_integration.c'): (source.COMMIT, definition),
            ('kernel/BakaSU', 'kernel/runtime/ksud.h'): (source.COMMIT, header),
        }
        for (repo, name), (_, raw) in items.items():
            path = root / repo / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(raw)
        integrated = root / 'kernel/common/fs/read_write.c'; integrated.write_bytes(before)
        actual = subprocess.check_output
        def git(command, **kwargs):
            if command[0] != 'git': return actual(command, **kwargs)
            repo = str(Path(command[2]).relative_to(root))
            if command[3:] == ['rev-parse', 'HEAD']:
                return next(commit.encode() for (r, _), (commit, _) in items.items() if r == repo)
            self.assertEqual(command[3], 'show')
            commit, name = command[4].split(':', 1)
            expected_commit, raw = items[(repo, name)]
            self.assertEqual(commit, expected_commit)
            return raw
        pins = (SUSFS, BASE_DATA['commit'], source.COMMIT)
        with mock.patch.object(read.subprocess, 'check_output', side_effect=git):
            evidence = read.integrate(root, *pins)
            self.assertEqual(evidence['patch_sha256'], hashlib.sha256(PATCH).hexdigest())
            self.assertEqual(evidence['definition_sha256'], hashlib.sha256(definition).hexdigest())
            self.assertEqual(read.integrate(root, *pins), evidence)
            self.assertEqual(read.verify(root, *pins), evidence)
            evidence_path = root / read.EVIDENCE
            saved = evidence_path.read_bytes(); evidence_path.write_text('{}')
            with self.assertRaises(ValueError): read.verify(root, *pins)
            evidence_path.write_bytes(saved)
            for repo, name in (('susfs4ksu', read.PATCH), ('kernel/BakaSU', 'kernel/runtime/ksud.h')):
                path = root / repo / name; saved = path.read_bytes(); path.write_bytes(saved + b'\n')
                with self.assertRaises(ValueError): read.verify(root, *pins)
                path.write_bytes(saved)
            integrated.write_bytes(integrated.read_bytes() + b'\n')
            with self.assertRaises(ValueError): read.verify(root, *pins)

    def test_source_verification_preserves_selinux_and_rejects_tampering(self):
        root = self.scratch() / 'BakaSU'; copy_fixture(root)
        evidence = source.apply(root)
        self.assertEqual(evidence, source.verify(root))
        for relative in ('kernel/Kbuild', *source.IMMUTABLE):
            path = root / relative; saved = path.read_bytes(); path.write_bytes(saved + b'\n')
            with self.assertRaises(ValueError): source.verify(root)
            path.write_bytes(saved)

    def test_selected_fixture_reproduces_complete_source_proof(self):
        selected = contract.selected_source(ROOT, 'android12')
        checkout = selected_fixture(self.scratch()/'BakaSU', selected)
        if selected is None:
            self.assertEqual(source.apply(checkout), source.verify(checkout))
        else:
            self.assertEqual(source.candidate(checkout, selected['identity'], selected['hashes'],
                modes=selected.get('modes')), selected)

    def test_native_profile_and_every_retained_field_are_strict(self):
        profile = contract.workspace_profile(ROOT, 'android15')
        gki_6_6_contract.validate_target(profile)
        self.assertIn(contract.calibration_state(profile), ('pending', 'frozen'))
        for key in profile:
            bad = copy.deepcopy(profile); bad.pop(key)
            with self.assertRaises((ValueError, gki_6_6_contract.ContractError)):
                gki_6_6_contract.validate_target(bad)
        for key in profile['dependencies']:
            bad = copy.deepcopy(profile); bad['dependencies'][key] = '0' * 40
            with self.assertRaises(ValueError): contract.validate_profile(bad)
        bad = copy.deepcopy(profile); bad['dependencies']['kernelsu_next'] = source.COMMIT
        with self.assertRaises(ValueError): contract.validate_profile(bad)
        for key in ('CONFIG_CFS_BANDWIDTH', 'CONFIG_CGROUP_PIDS'):
            self.assertIn(key, (ROOT / 'build-gki-6.6.sh').read_text())

    def test_nonroot_profile_matches_canonical_main(self):
        old = json.loads((ROOT / 'tests/fixtures/bakasu-migration-nonroot.json').read_text())['profile']
        for key in ('kernelsu_identity', 'kernelsu_official_sync', 'candidate_calibration'):
            old.pop(key)
        for key in ('kernelsu_next', 'kernelsu_base'): old['dependencies'].pop(key)
        record = json.loads(contract.RECORD.read_text())
        self.assertEqual(old, record['retained_nonroot_profile'])

    def test_phase_evidence_is_native_ordered_and_rejects_mutation(self):
        path = self.scratch() / 'phases.json'; profile = contract.workspace_profile(ROOT, 'android15')
        with self.assertRaises(ValueError): contract.record_phase(path, 'post_compile', profile)
        for phase in ('pre_build', 'post_compile', 'pre_package'): contract.record_phase(path, phase, profile)
        phases = json.loads(path.read_text()); contract.validate_phases(phases, profile)
        phases['identity']['version'] += 1
        with self.assertRaises(ValueError): contract.validate_phases(phases, profile)

    def test_both_real_builder_integration_blocks(self):
        for filename in ('build-gki-5.10.sh', 'build-gki-6.6.sh'):
            root = self.scratch(); common = root / 'kernel/common'; (common / 'drivers').mkdir(parents=True)
            (common / 'drivers/Makefile').write_text(''); (common / 'drivers/Kconfig').write_text('menu "Drivers"\nendmenu\n')
            family = 'android12' if filename == 'build-gki-5.10.sh' else 'android15'
            selected = contract.selected_source(ROOT, family)
            identity = contract.identity(source=selected)
            script = (ROOT / filename).read_text()
            if filename == 'build-gki-5.10.sh':
                block = script[script.index('setup_kernelsu() {'):script.index('\nsetup_susfs()')]+ '\nsetup_kernelsu\n'
            else:
                selected_fixture(root / 'kernel/BakaSU', selected)
                block = script[script.index('# Exact Wild BakaSU integration;'):script.index('# BakaSU consumes')]
            env = dict(os.environ, WORKSPACE=str(ROOT), REPO_ROOT=str(ROOT), BUILD_DIR=str(root), BUILD_ROOT=str(root),
                       KERNEL_DIR=str(root / 'kernel'), COMMON_DIR=str(common), EXPECTED_KERNELSU_VERSION=str(identity['version']),
                       BAKASU_REPOSITORY=identity['repository'], KERNELSU_COMMIT=identity['commit'],
                       BAKA_FIXTURE=str(selected_fixture(root / "fixture", selected)))
            helpers = '''stage() { :; }
die() { echo "$*" >&2; exit 1; }
clone_exact_repository() { cp -R "$BAKA_FIXTURE" "$2"; }
set_config() { printf '%s=%s\\n' "$1" "$2" >> "$BUILD_DIR/config"; }
'''
            run = subprocess.run(['bash', '-eu', '-c', helpers + block], env=env, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual((common / 'drivers/kernelsu').resolve(), root / 'kernel/BakaSU/kernel')
            self.assertEqual(source.verify(root / 'kernel/BakaSU', source=selected),
                             contract.load_source_evidence(root, source=selected))
            self.assertEqual((root / 'config').read_text(), 'CONFIG_KSU=y\nCONFIG_KSU_MULTI_MANAGER_SUPPORT=n\nCONFIG_KSU_TOOLKIT_SUPPORT=y\n')

    def test_builders_have_no_active_next_or_adapter_dependencies(self):
        for name in ('build-gki-5.10.sh', 'build-gki-6.6.sh'):
            text = (ROOT / name).read_text()
            for forbidden in ('pershoot/KernelSU', 'selinux_hide_compat.py', 'susfs_patch_contract.py',
                              'kernelsu_official_freshness.py', 'kernelsu_kbuild_context.py'):
                self.assertNotIn(forbidden, text)
            self.assertIn('tools/resource_guard.py', text)
            workspace, family = (('WORKSPACE', 'android12') if name == 'build-gki-5.10.sh'
                                 else ('REPO_ROOT', 'android15'))
            self.assertIn(f'tools/refresh_source_contract.py" --workspace "${workspace}" --family {family} finish', text)
            subprocess.run(['bash', '-n', str(ROOT / name)], check=True)
            for snippet in re.findall(r"<<'PY'\n(.*?)\nPY", text, re.S): ast.parse(snippet)
        self.assertIn('tools/bazel --batch build', (ROOT / 'build-gki-6.6.sh').read_text())

    def test_cache_baka_identity_and_retained_nomount_susfs_proofs(self):
        audit = module('baka_cache', 'cache-correctness-audit.py')
        identity = contract.identity()
        compiled = {
            "config_sha256": "a" * 64,
            "selected_symbols": {"CONFIG_NOMOUNT": "y", "CONFIG_KSU": "y", "CONFIG_KSU_SUSFS": "y",
                                 "CONFIG_KSU_SUSFS_OPEN_REDIRECT": "y", "CONFIG_BBG": "y",
                                 "CONFIG_DEFAULT_TCP_CONG": '"bbr3"',
                                 "CONFIG_KSU_MULTI_MANAGER_SUPPORT": "n", "CONFIG_KSU_TOOLKIT_SUPPORT": "y"},
            "compiler_identity": {"evidence": "embedded linux_banner", "producer": "Android",
                                  "android_revision": "r510928", "clang_version": "18.0.0",
                                  "llvm_commit": "b" * 40, "lld_version": None,
                                  "banner": "6.6.142-android15-Wild (Android based on r510928) clang version 18.0.0 toolchain/llvm-project " + "b" * 40},
            "feature_audit": {"evidence_level": "compiled config symbol state",
                              "symbols": {"CONFIG_PSTORE": "y", "CONFIG_PSTORE_RAM": "y", "CONFIG_ZRAM": "y"},
                              "pstore": {"compiled_state": "configured-built-in", "runtime_state": "not-tested",
                                         "requires_reserved_memory_validation": True, "runtime_claim_from_config": False}},
            "nomount_identity": json.loads((ROOT / '.github/config/nomount.json').read_text()),
            "susfs_patches": copy.deepcopy(contract.SUSFS_PATCHES),
            "kernelsu_identity": {"source": identity, "compiled_full_version": identity['full_version']},
            "wild_full_contract": {"status": "satisfied",
                                   "required_builtin_symbols": ["CONFIG_NOMOUNT", "CONFIG_KSU", "CONFIG_KSU_SUSFS_OPEN_REDIRECT"],
                                   "required_disabled_symbols": [],
                                   "observed": {"CONFIG_NOMOUNT": "y", "CONFIG_KSU": "y", "CONFIG_KSU_SUSFS_OPEN_REDIRECT": "y"},
                                   "observed_disabled": {}},
        }
        audit._validate_compiled(compiled)
        for path, value in ((('kernelsu_identity', 'compiled_full_version'), 'v3.4.1'),
                            (('selected_symbols', 'CONFIG_KSU_MULTI_MANAGER_SUPPORT'), 'y'),
                            (('susfs_patches', 'open_redirect'), 'n'),
                            (('selected_symbols', 'CONFIG_NOMOUNT'), 'n'),
                            (('nomount_identity', 'commit'), '0' * 40)):
            bad = copy.deepcopy(compiled); bad[path[0]][path[1]] = value
            with self.assertRaises((ValueError, audit.AuditError)): audit._validate_compiled(bad)
        provenance = dict(repository_commit='a' * 40, source_commit='b' * 40,
                          image_sha256='c' * 64, kernel_release='5.10.269-android12-Wild',
                          dependencies=dict(bakasu=source.COMMIT, susfs=SUSFS, baseband_guard='d' * 40,
                                            nomount=compiled['nomount_identity']['commit'],
                                            susfs_patches_sha256=audit.susfs_patch_contract.identity_digest(contract.SUSFS_PATCHES)),
                          selected_linker=dict(version='LLD 17.0.0'))
        audit._validate_provenance(provenance)
        snapshot = dict(schema_version=2, policy=audit.POLICY, compiled_config=compiled,
                        provenance=provenance, package=dict(sha256='f' * 64, size=1,
                            entries={'Image': dict(sha256='c' * 64, size=1, mode=0o644)}))
        audit.compare_snapshots(snapshot, copy.deepcopy(snapshot))
        bad = copy.deepcopy(provenance); bad['dependencies']['bakasu'] = 'e' * 40
        mutated = copy.deepcopy(snapshot); mutated['provenance'] = bad
        with self.assertRaisesRegex(audit.AuditError, 'root/SUSFS identity mismatch'):
            audit.compare_snapshots(snapshot, mutated)
        bad = copy.deepcopy(provenance); bad['dependencies']['kernelsu_next'] = source.COMMIT
        with self.assertRaises(audit.AuditError): audit._validate_provenance(bad)

    def test_android12_archive_provenance_native_identity(self):
        from tools import gki_archive_provenance as archive
        root = self.scratch(); image = root / 'Image'; image.write_bytes(b'synthetic payload')
        selected = contract.selected_source(ROOT, 'android12')
        identity = contract.identity(source=selected)
        if selected is not None and 'modes' in selected:
            from tests.test_android12_refresh842_pair import data
            from tests.test_android12_run834_integration import fixture
            from tools import susfs_statfs_context as statfs
            # A selected archive owns the complete staged native source, not
            # just the historical seven-file transformation/SELinux fragment.
            captured = data(); captured['source'] = selected
            captured['baka_commit'] = selected['identity']['commit']
            _, commits, git = fixture(root, captured)
            checkout = root/'kernel/BakaSU'
            with mock.patch.object(subprocess, 'check_output', side_effect=git):
                statfs.integrate(root, *commits[:2])
                read.integrate(root, *commits, source=selected, family='android12')
        else:
            checkout = selected_fixture(root / 'kernel/BakaSU', selected)
            (root / 'bakasu-source.json').write_text(json.dumps(
                source.apply(checkout, source=selected)))
        if selected is not None and 'modes' not in selected:
            from tests.test_selinux_hide_compat import CandidateSelinuxTests
            from tools.selinux_hide_compat import adapt_android12
            # Retained SUSFS postimage fragments exercise the real ABI adapter;
            # these are synthetic archive inputs, not a compiled kernel.
            producer, consumer = adapt_android12(CandidateSelinuxTests().consumer(), source=selected)
            (checkout / 'kernel/feature/selinux_hide.c').write_text(producer)
            consumer_path = root / 'kernel/common/security/selinux/selinuxfs.c'
            consumer_path.parent.mkdir(parents=True)
            consumer_path.write_text(consumer)
        phases = root / 'bakasu-pin-integrity.json'; profile = contract.workspace_profile(ROOT, 'android12')
        for phase in ('pre_build', 'post_compile', 'pre_package'): contract.record_phase(phases, phase, profile)
        result = archive.provenance('android12', ROOT, image, root, phases)
        self.assertEqual(result['identity']['kernelsu_identity'], identity)
        self.assertEqual(result['susfs_patches'], contract.patches(identity))
        self.assertEqual(result['bakasu_source'], source.verify(checkout, source=selected, family='android12'))
        self.assertNotIn('official_kernel_freshness', result)
        from tools import refresh_android12_components as refresh
        version = refresh.selected_source_identity((ROOT / 'build-gki-5.10.sh').read_text())['kernel_version']
        self.assertEqual(result['filename'], f'gki-a12-{version}.zip')

    def test_runtime_template_uses_baka_without_claiming_runtime_evidence(self):
        from tests.bakasu_producer_fixture import historical_workspace
        runtime = module('baka_runtime', 'runtime-kernelsu-susfs-validation.py')
        root = self.scratch()
        # Historical provenance owns its workspace even after a newer selection.
        historical_workspace(root)
        self.enterContext(mock.patch.object(runtime, '__file__', str(root / 'tools/runtime.py')))
        compiled = root / 'compiled.json'
        provenance = root / 'provenance.json'
        compiled.write_text(json.dumps({'config_sha256': 'a' * 64, 'selected_symbols': {'CONFIG_KSU': 'y', 'CONFIG_KSU_SUSFS': 'y'}}))
        for family in ('android12', 'android15'):
            payload = {'root_pin_integrity': {'identity': contract.identity()}}
            if family == 'android15':
                payload.update(normal_image_sha256='b'*64,
                    build_identity={'kernel_release': '6.6.144-android15-Wild'},
                    dependencies={'kernelsu_version': 35224, 'kernelsu_tag': source.TAG, 'susfs_version': 'v2.2.0'})
            else:
                payload.update(payloads={'Image': {'sha256': 'b'*64}},
                    embedded_versions={'Image': '5.10.269-android12-Wild'},
                    component_identities={'BakaSU': {'identity': contract.identity()}, 'SUSFS': {'version': 'v2.2.0'}})
            provenance.write_text(json.dumps(payload))
            result = runtime.build_template(compiled, provenance)
            self.assertEqual(result['status'], 'not-collected')
            self.assertFalse(result['evidence_policy']['runtime_behavior_proven'])
            self.assertEqual(result['kernelsu']['expected_version'], 35224)
            payload['root_pin_integrity']['identity']['version'] += 1
            provenance.write_text(json.dumps(payload))
            with self.assertRaises(runtime.ValidationError):
                runtime.build_template(compiled, provenance)

    def test_main_nonroot_constants_match_canonical_main(self):
        old = '\n'.join('readonly '+k+'=\"'+v+'\"' for k,v in json.loads((ROOT / 'tests/fixtures/bakasu-migration-nonroot.json').read_text())['constants'].items())
        current = (ROOT / 'build-gki-5.10.sh').read_text()
        constants = lambda text: dict(re.findall(r'^readonly ([A-Z_0-9]+)="([^"\n]*)"$', text, re.M))
        before, after = constants(old), constants(current)
        from tools import refresh_android12_components as refresh
        plan = json.loads((ROOT / 'reproducibility/latest-component-refresh.json').read_text())
        if plan.get('schema_version') == 3:
            # This constants oracle also reads the preserved pre-refresh report.
            # Its exact previous host is history, never current build approval.
            historical_host = plan.get('host_contract') == refresh.PREVIOUS_HOST_CONTRACT
            if historical_host:
                with self.assertRaisesRegex(refresh.RefreshError, 'recorded host contract differs'):
                    refresh.validate_plan(plan, current, expected_component_pins='new', workspace=ROOT)
            refresh.validate_plan(plan, current, expected_component_pins='new', workspace=ROOT,
                                  historical_host=historical_host)
            source_review = plan
            transition = source_review.get('source_transition')
            if transition is None and 'GKI_TEST_SOURCE_REVIEW_FILE' in os.environ:
                # A scratch rebound has no candidate commit. Its controller
                # retains the exact original review, independently hash-bound.
                source_review = refresh.load_bound_plan(
                    Path(os.environ['GKI_TEST_SOURCE_REVIEW_FILE']),
                    os.environ['GKI_TEST_SOURCE_REVIEW_SHA256'])
                transition = source_review['source_transition']
            base = source_review['base_repository_commit']
            self.assertRegex(base, r'^[0-9a-f]{40}$')
            fixture = json.loads((ROOT / 'tests/fixtures/android12-source-base-constants.json').read_text())
            self.assertEqual(fixture['repository_commit'], base)
            expected = '\n'.join('readonly '+k+'=\"'+v+'\"' for k,v in fixture['constants'].items()) + '\n' + '\n'.join(k+'=\"'+v+'\"' for k,v in fixture['plain_assignments'].items())
            if transition is not None:
                self.assertEqual(refresh.selected_source_identity(expected)['selected_head_commit'],
                                 transition['old_head'])
                self.assertEqual(refresh.source_timestamp_identity(expected), {
                    key: transition['old_' + key]
                    for key in refresh.source_timestamp_identity(expected)})
                self.assertEqual(refresh.resolved_manifest_identity(expected)['sha256'],
                                 transition['manifest_transition']['old_sha256'])
                expected = refresh.retarget_build_contract(expected, transition)
                refresh.validate_source_transition(transition, current, applied=True,
                                                   nomount_pair=source_review['nomount_transition']['old'],
                                                   historical_host=historical_host)
            # Without a transition the immutable base must already own this
            # source. Never derive the oracle from the current build itself.
            refresh.assert_resolved_manifest_exact(expected, ROOT)
            self.assertEqual(refresh.selected_source_identity(expected), plan['selected_source'])
            self.assertEqual(refresh.resolved_manifest_identity(expected), plan['resolved_manifest'])
            self.assertEqual(refresh.source_timestamp_identity(current), refresh.source_timestamp_identity(expected))
            current_derived = refresh.source_derived_contract(current)
            expected_derived = refresh.source_derived_contract(expected)
            for key in ('source_short', 'output_name', 'artifact_stem', 'build_dir',
                        'cleanup_allowlist', 'kernel_release'):
                self.assertEqual(current_derived[key], expected_derived[key], key)
            before = constants(expected)
            for name in refresh.COMPONENTS:
                if 'KERNELSU' not in name:
                    before[name] = plan['components'][name]['new']
        for name in ('HOST_CLANG_SHA256', 'HOST_CLANGXX_SHA256', 'HOST_LLD_SHA256', 'HOST_CLANG_VERSION', 'HOST_LLD_VERSION'):
            before[name] = refresh.CURRENT_HOST_CONTRACT[name.lower()]
        root_fields = {'EXPECTED_KERNELSU_VERSION', 'CONFIG_HASH_CALIBRATION_SOURCE',
                       'EXPECTED_NORMAL_IMAGE_SHA256', 'EXPECTED_NORMALIZED_CONFIG_SHA256'}
        for name, value in before.items():
            if 'KERNELSU' not in name and name not in root_fields:
                self.assertEqual(after.get(name), value, name)


    def test_compiled_identity_requires_exact_baka_and_manager_config(self):
        tool = module('compiled_baka', 'compiled-config-inventory.py')
        image = self.scratch() / 'Image'; image.write_bytes(contract.identity()['full_version'].encode() + b'\0')
        values = {'CONFIG_KSU_MULTI_MANAGER_SUPPORT': 'n', 'CONFIG_KSU_TOOLKIT_SUPPORT': 'y'}
        target = {'kernelsu_identity': contract.identity()}
        result = tool.verify_bakasu_identity(image, values, target)
        self.assertEqual(result['source']['version'], 35224)
        for symbol in values:
            bad = dict(values); bad[symbol] = 'y' if bad[symbol] == 'n' else 'n'
            with self.assertRaises(SystemExit): tool.verify_bakasu_identity(image, bad, target)
        image.write_bytes(b'v3.4.1\0')
        with self.assertRaises(SystemExit): tool.verify_bakasu_identity(image, values, target)


class BakaCandidateProducerTests(unittest.TestCase):
    """Synthetic Git transport around exact retained candidate source bytes."""

    def setUp(self):
        from tests.bakasu_source_fixture import candidate_source
        from tools import refresh_android12_components, refresh_android15_6_6_components
        self.modules = (refresh_android12_components, refresh_android15_6_6_components)
        self.directory = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.source = candidate_source()
        self.selected = self.source['identity']
        self.old = source.COMMIT
        self.new = self.selected['commit']
        self.queries = []
        self.git_overrides = {}
        self.write_pins(self.old, 'b' * 40)
        for producer in self.modules:
            self.enterContext(mock.patch.object(producer, 'ls_remote', side_effect=self.remote))
            self.enterContext(mock.patch.object(producer, 'fetch_audit_repository', side_effect=self.fetch))
            self.enterContext(mock.patch.object(producer, 'git_text', side_effect=self.git_text))
            self.enterContext(mock.patch.object(producer.refresh_source_contract, 'blob', side_effect=self.blob))
        self.enterContext(mock.patch.object(self.modules[0], 'run_network', side_effect=self.fetch_tags))
        original_run = self.modules[1].run
        self.enterContext(mock.patch.object(self.modules[1], 'run', side_effect=lambda argv, **kw:
            self.fetch_tags(argv, **kw) if argv[0] == 'git' else original_run(argv, **kw)))

    def write_pins(self, a12, a15):
        (self.root / 'build-gki-5.10.sh').write_text(f'readonly KERNELSU_COMMIT="{a12}"\n')
        path = self.root / '.github/config/android15-6.6.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(dependencies=dict(bakasu=a15))))

    def remote(self, url, ref):
        self.assertEqual((url, ref), ('https://github.com/Baka-SU/BakaSU.git', 'refs/heads/main'))
        self.queries.append((url, ref))
        return self.new

    def fetch(self, repository, url, ref, old, new):
        self.assertEqual(new, self.new)
        self.assertEqual(ref, 'refs/heads/main')

    def fetch_tags(self, argv, **kwargs):
        self.assertEqual(argv[2:], ['fetch', '--force', '--no-tags',
            'https://github.com/Baka-SU/BakaSU.git', '+refs/tags/*:refs/tags/*'])
        return subprocess.CompletedProcess(argv, 0, b'', b'')

    def git_text(self, repository, *args):
        if args in self.git_overrides:
            return self.git_overrides[args]
        if args == ('rev-parse', '--is-shallow-repository'): return 'false'
        if args == ('rev-parse', 'refs/audit/live^{commit}'): return self.new
        if args == ('rev-list', '--count', self.new): return str(self.selected['commit_count'])
        if args == ('describe', '--tags', '--abbrev=0', self.new): return self.selected['tag']
        if args == ('rev-parse', 'refs/tags/' + self.selected['tag'] + '^{commit}'):
            return self.selected['tag_commit']
        if args[0] == 'rev-parse' and args[1].endswith('^{commit}'): return args[1][:-9]
        if args[0] == 'merge-base': return args[1]
        raise AssertionError(args)

    def blob(self, repository, commit, path):
        self.assertEqual(commit, self.new)
        raw = self.source['files'][path].encode()
        return raw, dict(commit=commit, path=path, mode='100644',
                         sha256=hashlib.sha256(raw).hexdigest())

    def test_both_families_discover_derive_and_reprove_exact_source(self):
        for producer, family, old in zip(self.modules,
                ('android12-5.10', 'android15-6.6'), (self.old, 'b' * 40)):
            with self.subTest(family=family):
                selected = producer.discover_root_source(self.root, self.root)
                self.assertEqual(selected['family'], family)
                self.assertEqual(selected['component']['old'], old)
                self.assertEqual(selected['component']['new'], self.new)
                self.assertEqual(selected['component']['relation'], 'forward')
                self.assertEqual(selected['identity']['version'], self.selected['commit_count'] + 30700)
                self.assertEqual(selected['source'], self.source)
                self.assertEqual(producer.reprove_root_source(self.root, self.root, selection=selected),
                                 selected['transformation'])
                for field in ('identity', 'source', 'transformation'):
                    bad = copy.deepcopy(selected)
                    bad[field] = {}
                    with self.assertRaisesRegex(producer.RefreshError, 'proof changed'):
                        producer.reprove_root_source(self.root, self.root, selection=bad)

    def test_applied_pin_and_sibling_family_cannot_substitute_for_selected_family(self):
        selected = [p.discover_root_source(self.root, self.root) for p in self.modules]
        self.write_pins(self.new, 'b' * 40)
        self.assertEqual(self.modules[0].reprove_root_source(
            self.root, self.root, selection=selected[0], applied=True), selected[0]['transformation'])
        for producer, selection in zip(self.modules, reversed(selected)):
            with self.assertRaisesRegex(producer.RefreshError, 'family/pin mismatch'):
                producer.reprove_root_source(self.root, self.root, selection=selection, applied=True)
        with self.assertRaisesRegex(self.modules[1].RefreshError, 'family/pin mismatch'):
            self.modules[1].reprove_root_source(self.root, self.root, selection=selected[1], applied=True)
        self.write_pins(self.new, self.new)
        for producer in self.modules:
            self.assertEqual(producer.discover_root_source(self.root, self.root)['component']['relation'], 'unchanged')

    def test_rewrite_shallow_count_tag_and_moved_ref_rejected(self):
        for producer, old in zip(self.modules, (self.old, 'b' * 40)):
            cases = [
                (('merge-base', old, self.new), 'c' * 40),
                (('rev-parse', '--is-shallow-repository'), 'true'),
                (('rev-list', '--count', self.new), '0'),
                (('rev-list', '--count', self.new), '4600\n4601'),
                (('describe', '--tags', '--abbrev=0', self.new), '--bad-tag'),
                (('merge-base', self.selected['tag_commit'], self.new), 'c' * 40),
                (('rev-parse', 'refs/audit/live^{commit}'), 'c' * 40),
            ]
            for command, value in cases:
                with self.subTest(producer=producer.__name__, command=command):
                    self.git_overrides = {command: value}
                    with self.assertRaises((ValueError, RuntimeError)):
                        producer.discover_root_source(self.root, self.root)
            self.git_overrides = {}
            with mock.patch.object(producer, 'ls_remote', side_effect=[self.new, 'c' * 40]):
                with self.assertRaisesRegex(RuntimeError, 'main moved'):
                    producer.discover_root_source(self.root, self.root)

    def test_source_hash_mode_and_abi_drift_rejected(self):
        for producer in self.modules:
            for kind in ('hash', 'mode', 'abi'):
                def corrupt(repository, commit, path):
                    raw, evidence = self.blob(repository, commit, path)
                    if kind == 'hash': evidence['sha256'] = '0' * 64
                    if kind == 'mode': evidence['mode'] = '120000'
                    if kind == 'abi' and path == 'kernel/runtime/ksud_integration.c':
                        self.assertIn(read.SIGNATURE, raw)
                        raw = raw.replace(read.SIGNATURE, read.SIGNATURE.replace(b'int ', b'void ', 1))
                        evidence['sha256'] = hashlib.sha256(raw).hexdigest()
                    return raw, evidence
                with self.subTest(producer=producer.__name__, kind=kind), \
                        mock.patch.object(producer.refresh_source_contract, 'blob', side_effect=corrupt):
                    with self.assertRaises((ValueError, RuntimeError)):
                        producer.discover_root_source(self.root, self.root)


if __name__ == '__main__': unittest.main()
