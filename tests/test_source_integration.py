"""Real upstream super.c/patch regressions plus the production entry boundary."""
import gzip
import hashlib
import json
import os
import pathlib
import tempfile
import unittest
import subprocess
import re
from unittest import mock

from tests import _disk_scratch
from tools import susfs_source_context as context
from tools import refresh_source_contract as source
from tools.susfs_patch_contract import isolated_apply

ROOT = pathlib.Path(__file__).resolve().parents[1]
SHA = 'f9c4a0c9816a3a323ca80e22a4389256a095fe52a11fd2218838984305b91206'
SNAPSHOT = ROOT / 'tests/fixtures/android15-susfs-source-context.json.gz'
CURRENT_SHA = '2a5ad715dfa84bcfb1b2c5e44ddb911273b5d54f5440518b04c7e1439e894e0c'


def adapter_fixture(root, legacy=False, current=False):
    from tests.bakasu_source_fixture import prepare_source
    prepare_source(root)
    path = os.environ.get('GKI_SOURCE_CONTEXT_INPUT', SNAPSHOT)
    data = json.loads(gzip.decompress(pathlib.Path(path).read_bytes()))
    raw = data['legacy_patch' if legacy else 'current_patch' if current else 'patch'].encode()
    original = data['super'].encode()
    patch = root / 'susfs4ksu' / context.PATCH_PATH
    patch.parent.mkdir(parents=True)
    patch.write_bytes(raw)
    common = root / 'kernel/common'
    (common / 'fs').mkdir(parents=True)
    (common / 'fs/super.c').write_bytes(original)
    subprocess.run(['python3', str(ROOT / 'tools/susfs_source_context.py'), str(patch), str(common),
                    context.digest(raw), str(root / 'susfs-source-context.patch'),
                    '--evidence', str(root / 'susfs-source-context.json')], check=True, capture_output=True)
    return raw, original, json.loads((root / 'susfs-source-context.json').read_text())


class SourceContextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Exact immutable source snapshot; the workflow gate separately runs
        # the complete production stack on actual Git checkouts.
        path = os.environ.get('GKI_SOURCE_CONTEXT_INPUT', SNAPSHOT)
        global DATA, PATCH, SUPER
        DATA = json.loads(gzip.decompress(pathlib.Path(path).read_bytes()))
        PATCH, SUPER = DATA['patch'].encode(), DATA['super'].encode()

    def apply_super(self, raw, before, *, succeeds):
        start = b'diff --git a/fs/super.c b/fs/super.c\n'
        patch = start + raw.split(start)[1].split(b'diff --git ')[0]
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'fs/super.c'
            path.parent.mkdir()
            path.write_bytes(before)
            result = isolated_apply(directory, patch)
            self.assertEqual(result.returncode == 0, succeeds, result.stderr.decode())
            if succeeds:
                after = path.read_bytes()
                self.assertIn(b'#include <linux/susfs_def.h>', after)
                self.assertIn(b'ida_alloc_range(&unnamed_dev_ida, DEFAULT_KSU_MNT_MINOR_DEV', after)
                self.assertEqual(after.count(b'#include <trace/hooks/fs.h>'), before.count(b'#include <trace/hooks/fs.h>'))
                isolated_apply(directory, patch, '--reverse').check_returncode()
                self.assertEqual(path.read_bytes(), before)

    def test_exact_selected_source_red_then_green(self):
        self.assertEqual(context.digest(SUPER), '322c2d20804463d45a49147a9ef5ff7994bd1f4d1bda0b3936f9f665af3a536f')
        self.assertEqual(context.digest(PATCH), SHA)
        self.apply_super(PATCH, SUPER, succeeds=False)
        adapted = context.adapt(PATCH, SUPER, SHA)
        self.apply_super(adapted, SUPER, succeeds=True)
        self.assertEqual(context.digest(adapted), 'f4860f821babfbe9d409d5d0cdf31a9c243bcf340d2faa821972f04025193fb9')
        # Every upstream addition/deletion is retained, across the whole patch.
        delta = lambda raw: [line for line in raw.splitlines() if line.startswith((b'+', b'-'))]
        self.assertEqual(delta(adapted), delta(PATCH))

    def test_legacy_preimage_applies_unchanged(self):
        legacy = SUPER.replace(b'\n#include <trace/hooks/fs.h>\n', b'')
        self.assertEqual(context.adapt(PATCH, legacy, SHA), PATCH)
        self.apply_super(PATCH, legacy, succeeds=True)
        old_patch = DATA['legacy_patch'].encode()
        self.assertEqual(context.adapt(old_patch, SUPER, context.LEGACY_SHA256), old_patch)

    def test_harmless_blank_line_advance(self):
        advanced = SUPER.replace(b'#include <trace/hooks/fs.h>\n\n', b'#include <trace/hooks/fs.h>\n\n\n')
        self.apply_super(context.adapt(PATCH, advanced, SHA), advanced, succeeds=True)

    def test_regenerated_index_coordinates_and_separator_metadata(self):
        start = b'diff --git a/fs/super.c b/fs/super.c\n'
        before, section = PATCH.split(start)
        section = re.sub(rb'^index [^\n]+', b'index 111111111111..222222222222 100644', section)
        section = section.replace(b'@@ -37,9 +37,17 @@', b'@@ -38,9 +38,17 @@ regenerated label')
        section = section.replace(b'@@ -1272,6 +1280,22 @@ int get_anon_bdev(dev_t *p)',
                                  b'@@ -1273,6 +1281,22 @@ regenerated label')
        changed = before + start + section
        advanced = b'\n' + SUPER
        adapted = context.adapt(changed, advanced, context.digest(changed))
        self.apply_super(adapted, advanced, succeeds=True)
        delta = lambda raw: [line for line in raw.splitlines() if line.startswith((b'+', b'-'))]
        self.assertEqual(delta(changed), delta(adapted))
        # Optional blank separator after a file diff is not a context line.
        changed = changed.replace(section, section.rstrip(b'\n') + b'\n')
        self.apply_super(context.adapt(changed, advanced, context.digest(changed)), advanced, succeeds=True)

    def test_semantic_and_ambiguous_source_rejected(self):
        for changed in (
            SUPER.replace(b'enum freeze_holder who);', b'enum freeze_holder *who);'),
            SUPER.replace(b'\tint dev;\n', b'\tunsigned int dev;\n'),
            SUPER.replace(b'#include <trace/hooks/fs.h>', b'#include <trace/hooks/fs.h>\n#define thaw_super_locked replacement'),
            SUPER.replace(b'#include <trace/hooks/fs.h>', b'#include <trace/hooks/fs.h>\n#include <trace/hooks/fs.h>'),
            SUPER + SUPER,
            SUPER + b"".join(line[1:] for line in context.SECOND.splitlines(keepends=True)
                              if line.startswith(b" ")),
            SUPER + b'\nextern bool susfs_is_current_ksu_domain(void);\n',
        ):
            with self.subTest(sha=context.digest(changed)), self.assertRaises(context.ContextError):
                context.adapt(PATCH, changed, SHA)

    def test_patch_tamper_malformed_duplicate_and_semantic_change_rejected(self):
        with self.assertRaisesRegex(context.ContextError, 'SHA-256'):
            context.adapt(PATCH + b'tampered\n', SUPER, SHA)
        for changed in (PATCH.replace(context.HEADER, b''), PATCH + context.HEADER,
                        PATCH.replace(b'+extern bool susfs_is_current_ksu_domain(void);', b'+extern int changed(void);'),
                        PATCH.replace(b'+\t\t\t*p = MKDEV(0, dev);', b'+\t\t\t*p = MKDEV(1, dev);'),
                        PATCH.replace(b'@@ -37,9 +37,17 @@', b'@@ malformed @@'),
                        PATCH.replace(b'@@ -37,9 +37,17 @@', b'@@ -37,8 +37,17 @@'),
                        PATCH.replace(b' #include <linux/lockdep.h>', b' #include <linux/changed.h>')):
            with self.subTest(sha=context.digest(changed)), self.assertRaises(context.ContextError):
                context.adapt(changed, SUPER, context.digest(changed))


class CurrentSourceContextTests(unittest.TestCase):
    apply_super = SourceContextTests.apply_super

    def setUp(self):
        data = json.loads(gzip.decompress(SNAPSHOT.read_bytes()))
        self.raw, self.original = data['current_patch'].encode(), data['super'].encode()
        self.assertEqual(context.digest(self.raw), CURRENT_SHA)
        self.assertEqual(context.digest(self.original), '322c2d20804463d45a49147a9ef5ff7994bd1f4d1bda0b3936f9f665af3a536f')

    def test_exact_current_upstream_three_hunks(self):
        old = json.loads(gzip.decompress(SNAPSHOT.read_bytes()))['patch'].encode()
        section = lambda raw: raw.split(b'diff --git a/fs/super.c b/fs/super.c\n')[1].split(b'diff --git ')[0]
        self.assertEqual(len(context.hunks(section(self.raw))), 3)
        # Relocation retains every added/deleted code line, in the same order.
        delta = lambda raw: [line for line in raw.splitlines() if line.startswith((b'+', b'-'))]
        self.assertEqual(delta(section(old)), delta(section(self.raw)))
        adapted = context.adapt(self.raw, self.original, CURRENT_SHA)
        self.apply_super(adapted, self.original, succeeds=True)
        self.assertEqual(delta(adapted), delta(self.raw))
        self.assertEqual(adapted.split(b'diff --git a/fs/super.c')[0], self.raw.split(b'diff --git a/fs/super.c')[0])
        self.assertEqual(adapted.split(b'diff --git a/kernel/kallsyms.c')[1], self.raw.split(b'diff --git a/kernel/kallsyms.c')[1])
        record = context.evidence(self.raw, self.original, adapted, CURRENT_SHA)
        self.assertEqual(context.validate_evidence(record, self.raw, self.original, adapted, CURRENT_SHA), record)

    def test_current_preimages_and_trace_boundary_rejected(self):
        anchor = b'\nstatic DEFINE_IDA(unnamed_dev_ida);\n\n/**\n * get_anon_bdev - Allocate a block device for filesystems which don\'t have one.\n * @p: Pointer to a dev_t.\n'
        self.assertEqual(self.original.count(anchor), 1)
        for changed in (
            self.original.replace(b'static DEFINE_IDA(unnamed_dev_ida);', b'static DEFINE_IDA(changed);'),
            self.original + anchor,
            self.original.replace(b'\tint dev;\n', b'\tunsigned int dev;\n'),
            self.original.replace(b'#include <trace/hooks/fs.h>', b'#include <trace/hooks/fs.h>\n#define changed 1'),
            self.original.replace(b'#include <trace/hooks/fs.h>', b'#include <trace/hooks/fs.h>\n#include <trace/hooks/fs.h>'),
            self.original + b'\nextern bool susfs_is_current_ksu_domain(void);\n',
        ):
            with self.subTest(sha=context.digest(changed)), self.assertRaises(context.ContextError):
                context.adapt(self.raw, changed, CURRENT_SHA)

    def test_current_semantic_malformed_extra_and_reordered_hunks_rejected(self):
        start = b'diff --git a/fs/super.c b/fs/super.c\n'
        section = self.raw.split(start)[1].split(b'diff --git ')[0]
        parsed = [b''.join(hunk) for hunk in context.hunks(section)]
        for changed in (
            self.raw.replace(b'+extern bool susfs_is_current_ksu_domain(void);', b'+extern int changed(void);'),
            self.raw.replace(b'+#ifdef CONFIG_KSU_SUSFS_SUS_MOUNT', b'+#if 1'),
            self.raw.replace(b'+\t\t\t*p = MKDEV(0, dev);', b'+\t\t\t*p = MKDEV(1, dev);'),
            self.raw.replace(parsed[1], b''),
            self.raw.replace(parsed[1], parsed[1] * 2),
            self.raw.replace(parsed[1] + parsed[2], parsed[2] + parsed[1]),
            self.raw.replace(b'@@ -37,6 +37,9 @@', b'@@ -37,5 +37,9 @@'),
            self.raw.replace(b'@@ -37,6 +37,9 @@', b'@@ malformed @@'),
        ):
            with self.subTest(sha=context.digest(changed)), self.assertRaises(context.ContextError):
                context.adapt(changed, self.original, context.digest(changed))
        with self.assertRaisesRegex(context.ContextError, 'SHA-256'):
            context.adapt(self.raw + b'tamper', self.original, CURRENT_SHA)


class SourceBoundaryTests(unittest.TestCase):
    def test_generated_and_modified_source_rejects_fail(self):
        for modified in (False, True):
            with self.subTest(modified=modified), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                manifest = root / 'manifest.json'
                manifest.write_text(json.dumps({'projects': []}))
                (root / 'source.c').write_text('actual source\n')
                result = isolated_apply(root, b'--- a/source.c\n+++ b/source.c\n@@ -1 +1 @@\n-expected source\n+patched source\n', '--reject')
                self.assertNotEqual(result.returncode, 0)
                reject = root / 'source.c.rej'
                self.assertTrue(reject.is_file())
                if modified:
                    reject.write_bytes(reject.read_bytes() + b'modified reject\n')
                (root / 'source-inputs.json').write_text(json.dumps({
                    'projects': [], 'manifest_sha256': hashlib.sha256(manifest.read_bytes()).hexdigest()}))
                with self.assertRaisesRegex(source.ContractError, 'patch reject'):
                    source.finish(manifest, root)

    def test_source_only_shell_delegates_reject_validation(self):
        script = (ROOT / 'build-gki-6.6.sh').read_text()
        block = script.split('export KBUILD_BUILD_TIMESTAMP=', 1)[1].split('\n', 1)[1].split('\nprepare_run_signing_key', 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / 'mm').mkdir()
            (root / 'mm/rmap.c.rej').write_bytes(b'generated reject\n')
            result = subprocess.run(['bash', '-euc',
                'python3(){ echo finish-delegated; }\n' + block],
                env=dict(os.environ, SOURCE_ONLY='1', BUILD_ROOT=str(root),
                         REPO_ROOT=str(ROOT), PINNED_MANIFEST='fixture'),
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), 'finish-delegated')

    def test_exact_manifest_sources_for_both_families(self):
        from tools import refresh_android12_components as android12
        build = (ROOT / 'build-gki-5.10.sh').read_text()
        profile = json.loads((ROOT / '.github/config/android15-6.6.json').read_text())
        identities = [
            (android12.resolved_manifest_identity(build),
             android12.selected_source_identity(build)['selected_head_commit']),
            (profile['resolved_manifest'], profile['selected_head_commit']),
        ]
        for identity, commit in identities:
            with self.subTest(manifest=identity['path']):
                manifest = ROOT / identity['path']
                self.assertRegex(commit, r'^[0-9a-f]{40}$')
                self.assertEqual(hashlib.sha256(manifest.read_bytes()).hexdigest(), identity['sha256'])
                projects = source.source_projects(manifest)
                common = [p for p in projects if p['path'] == 'common']
                self.assertEqual(common, [dict(path='common', commit=commit,
                    url='https://android.googlesource.com/kernel/common')])

    pass


class AdapterEvidenceTests(unittest.TestCase):
    def test_producer_consumers_and_tampered_record(self):
        from tools import gki_archive_provenance as archive
        for legacy, current in ((False, False), (True, False), (False, True)):
            with self.subTest(legacy=legacy, current=current), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                from tests.bakasu_producer_fixture import historical_workspace
                workspace = historical_workspace(root)
                raw, original, record = adapter_fixture(root, legacy, current)
                self.assertEqual(record['mode'], 'unchanged' if legacy else 'adapted')
                adapted = (root / 'susfs-source-context.patch').read_bytes()
                self.assertEqual(context.validate_evidence(record, raw, original, adapted, context.digest(raw)), record)
                profile = json.loads((ROOT / '.github/config/android15-6.6.json').read_text())
                real_output = subprocess.check_output
                def git_objects(command, **kwargs):
                    if command == ['git', '-C', str(workspace), 'rev-parse', 'HEAD']:
                        return 'b' * 40 + '\n'
                    if command[-1].endswith(':' + context.PATCH_PATH):
                        return raw
                    if command[-1].endswith(':fs/super.c'):
                        return original
                    return real_output(command, **kwargs)
                image = root / 'Image'
                image.write_bytes(b'synthetic payload; no compilation')
                with mock.patch.object(context.subprocess, 'check_output', side_effect=git_objects):
                    phases = root / 'bakasu-pin-integrity.json'
                    data = json.loads(phases.read_text()); data['phases'] = ['pre_build', 'post_compile', 'pre_package']; phases.write_text(json.dumps(data))
                    result = archive.provenance('android15', workspace, image, root, phases)
                    self.assertEqual(result['susfs_source_context'], record)
                    for key in record:
                        bad = dict(record, **{key: 'tampered'})
                        (root / 'susfs-source-context.json').write_text(json.dumps(bad))
                        with self.subTest(key=key), self.assertRaises(context.ContextError):
                            archive.provenance('android15', workspace, image, root, phases)
                    (root / 'susfs-source-context.json').write_text(json.dumps(record))
                    (root / 'susfs-source-context.patch').write_bytes(adapted + b'tampered')
                    with self.assertRaises(context.ContextError):
                        context.load_evidence(root, profile['dependencies']['susfs'], profile['selected_head_commit'])
                    (root / 'susfs-source-context.patch').write_bytes(adapted)
                    (root / 'susfs4ksu' / context.PATCH_PATH).write_bytes(raw + b'tampered')
                    with self.assertRaisesRegex(context.ContextError, 'original dependency'):
                        context.load_evidence(root, profile['dependencies']['susfs'], profile['selected_head_commit'])

    def test_production_external_writer_consumes_validated_archive_record(self):
        # Execute the actual external writer with synthetic compiled observations.
        # Git input reads alone are substituted with the immutable source fixture.
        import sys
        import zipfile
        script = (ROOT / 'build-gki-6.6.sh').read_text()
        program = script.split('python3 - "$REPO_ROOT/tools" "$BUILD_ROOT" "$ANYKERNEL_DIR/gki-provenance.json" <<\'PY\'\n', 1)[1].split('\nPY', 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            from tests.bakasu_producer_fixture import historical_workspace
            workspace = historical_workspace(root)
            (workspace / 'tools').mkdir()
            raw, original, record = adapter_fixture(root)
            image = root / 'archive.json'
            from tools import bakasu_contract
            phases = dict(schema_version=1, policy='frozen-immutable-pins', identity=bakasu_contract.identity(),
                          phases=['pre_build', 'post_compile', 'pre_package'])
            freshness = root / 'freshness.json'
            freshness.write_text(json.dumps(phases))
            image.write_text(json.dumps(dict(susfs_source_context=record, root_pin_integrity=phases)))
            config = {key: {} for key in re.findall(r'compiled_inventory\["([^"\n]+)"\]', program)}
            config['susfs_compiled_identity'] = dict(version='fixture')
            config['nomount_identity'] = {}
            compiled = root / 'compiled.json'
            compiled.write_text(json.dumps(config))
            archive = root / 'fixture.zip'
            with zipfile.ZipFile(archive, 'w') as output:
                output.writestr('Image', b'synthetic payload')
            env = {key: '1' for key in re.findall(r'os.environ\["([^"\n]+)"\]', program)}
            env.update(OUTPUT_CONFIG=str(compiled), OUTPUT_ZIP=str(archive),
                       OUTPUT_PROVENANCE=str(root / 'external.json'), SUSFS_COMMIT='a' * 40,
                       SELECTED_HEAD_COMMIT='b' * 40, BAKASU_INTEGRITY_FILE=str(freshness))
            real_output = subprocess.check_output
            def git_objects(command, **kwargs):
                if command[-1].endswith(':' + context.PATCH_PATH): return raw
                if command[-1].endswith(':fs/super.c'): return original
                return real_output(command, **kwargs)
            # Module imports by the production heredoc must use the same real validator.
            with mock.patch.dict(sys.modules, susfs_source_context=context), \
                 mock.patch('tools.susfs_read_context.verify', return_value={'fixture': 'read-boundary'}) as read_verify, \
                 mock.patch.dict(sys.modules, susfs_read_context=__import__('tools.susfs_read_context', fromlist=['verify'])), \
                 mock.patch.object(sys, 'argv', ['-', str(workspace / 'tools'), str(root), str(image)]), \
                 mock.patch.dict(os.environ, env), \
                 mock.patch.object(context.subprocess, 'check_output', side_effect=git_objects):
                exec(compile(program, 'production-external-provenance', 'exec'), {})
            result = json.loads((root / 'external.json').read_text())
            self.assertEqual(result['dependencies']['susfs_source_context'], record)
            self.assertEqual(result['dependencies']['susfs_read_context'], {'fixture': 'read-boundary'})
            read_verify.assert_called_once()
            self.assertEqual((root / 'susfs4ksu' / context.PATCH_PATH).read_bytes(), raw)

    pass


class LegacySourceConfigTests(unittest.TestCase):
    def test_shared_required_source_edits_and_failures(self):
        script = (ROOT / 'build-gki-5.10.sh').read_text()
        body = lambda name: script.split(name + '() {\n', 1)[1].split('\n}\n', 1)[0]
        names = ('prepare_experimental_source_config', 'prepare_legacy_source_config')
        functions = '\n'.join(name + '() {\n' + body(name) + '\n}' for name in names)
        calls = '\n'.join(names)
        source_branch = body('main').split('  assert_no_rejects\n', 1)[1].split('    return', 1)[0]
        self.assertIn('    prepare_experimental_source_config\n    prepare_legacy_source_config\n', source_branch)
        self.assertTrue(body('prepare_experimental_toolchain').rstrip().endswith(names[0]))
        self.assertLess(body('prepare_legacy_build').index(names[1]), body('prepare_legacy_build').index('local clang_entry='))
        for fault in ('none', 'clang-setting', 'check-defconfig', 'missing-gki'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                common = pathlib.Path(directory)
                (common / 'build.config.common').write_text('CLANG_PREBUILT_BIN=prebuilts-master/clang/host/linux-x86/clang-r416183b/bin\n' if fault != 'clang-setting' else 'changed\n')
                if fault != 'missing-gki':
                    (common / 'build.config.gki').write_text('DEFCONFIG=gki_defconfig\nPOST_DEFCONFIG_CMDS="check_defconfig"\n\n' if fault != 'check-defconfig' else 'changed\n')
                program = 'set -Eeuo pipefail\nrequire_file(){ test -f "$1"; }\ndie(){ echo "$*" >&2; exit 1; }\n' + functions + '\n' + calls
                result = subprocess.run(['bash', '-c', program], env=dict(os.environ, COMMON_DIR=str(common), TOOLCHAIN_NAME='fixture-clang'), capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, fault == 'none', result.stderr)
                if fault == 'none':
                    self.assertIn('/fixture-clang/bin', (common / 'build.config.common').read_text())
                    self.assertEqual((common / 'build.config.gki').read_text(), 'DEFCONFIG=gki_defconfig\nPOST_DEFCONFIG_CMDS=""\n\n')


class NormalAdapterRetentionTests(unittest.TestCase):
    pass
