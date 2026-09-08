#!/usr/bin/env python3
import os
import importlib.util
import pathlib
import shlex
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]


class SourceCacheTest(unittest.TestCase):
    def test_administrative_git_indirections_checked_before_sync(self):
        for admin in ('manifests.git', 'manifests/.git', 'repo/.git'):
            for pointer in ('commondir', 'gitfile', 'gitdir'):
                for escaped in (False, True):
                    with self.subTest(admin=admin, pointer=pointer, escaped=escaped), tempfile.TemporaryDirectory() as directory:
                        base = pathlib.Path(directory)
                        tree = base / 'source'
                        project = tree / 'common'
                        project.mkdir(parents=True)
                        subprocess.run(['git', 'init', '-q', str(project)], check=True)
                        (project / 'source.c').write_text('int pinned;\n')
                        def git(*args):
                            return subprocess.check_output(['git', '-C', str(project), *args])
                        git('add', '.')
                        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'pinned')
                        pinned = git('rev-parse', 'HEAD').decode().strip()
                        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                            'commit', '--allow-empty', '-qm', 'stale')
                        manifest = base / 'manifest.xml'
                        manifest.write_text(f'<manifest><project path="common" revision="{pinned}"/></manifest>')
                        target = base / 'external.git' if escaped else tree / '.repo/owned.git'
                        subprocess.run(['git', 'init', '--bare', '-q', str(target)], check=True)
                        (target / 'sentinel').write_bytes(b'untouched administrative target\n')
                        metadata = tree / '.repo' / admin
                        metadata.parent.mkdir(parents=True, exist_ok=True)
                        if pointer == 'gitfile':
                            metadata.write_text('gitdir: ' + os.path.relpath(target, metadata.parent) + '\n')
                        else:
                            subprocess.run(['git', 'init', '--bare', '-q', str(metadata)], check=True)
                            destination = target
                            if pointer == 'gitdir':
                                destination = target / 'worktree.gitfile'
                                destination.write_text('gitdir: ' + str(metadata) + '\n')
                            (metadata / pointer).write_text(os.path.relpath(destination, metadata) + '\n')
                        before = {p.relative_to(target): p.read_bytes() for p in target.rglob('*') if p.is_file()}
                        build = (ROOT / 'build-gki-6.6.sh').read_text()
                        function = build[build.index('verify_resolved_manifest() {'):build.index('\nextract_and_verify_config()')]
                        bootstrap = build[build.index('# Cache seeding may carry'):build.index(
                            '[[ "$(git -C "$COMMON_DIR" rev-parse HEAD)"')]
                        marker = base / 'sync-invoked'
                        header = 'set -Eeuo pipefail\njson_value() { echo 1; }\n'
                        for key, value in dict(REPO_ROOT=ROOT, PINNED_MANIFEST=manifest,
                                               KERNEL_DIR=tree, OUTPUT_MANIFEST=base / 'output.xml').items():
                            header += key + '=' + shlex.quote(str(value)) + '\n'
                        probe = header + function + '\ninstall_pinned_manifest() { :; }\n'
                        probe += 'timeout() { touch ' + shlex.quote(str(marker)) + '; return 1; }\n' + bootstrap
                        result = subprocess.run(['bash', '-c', probe], capture_output=True, text=True)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(marker.exists(), not escaped, result.stdout + result.stderr)
                        if escaped:
                            self.assertIn('escapes source root', result.stderr)
                        else:
                            self.assertIn('SYNC_REQUIRED', result.stdout)
                        self.assertEqual({p.relative_to(target): p.read_bytes() for p in target.rglob('*') if p.is_file()}, before)

    def test_replacement_objects_cannot_qualify_pinned_source(self):
        spec = importlib.util.spec_from_file_location('verifier', ROOT / 'tools/verify_manifest_source.py')
        verifier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(verifier)
        for kind in ('commit', 'tree'):
            for packed in (False, True):
                with self.subTest(kind=kind, packed=packed), tempfile.TemporaryDirectory() as directory:
                    base = pathlib.Path(directory)
                    tree = base / 'source'
                    project = tree / 'common'
                    project.mkdir(parents=True)
                    def git(*args):
                        return subprocess.check_output(['git', '-C', str(project), *args])
                    git('init', '-q')
                    source = project / 'source.c'
                    source.write_bytes(b'int pinned;\n')
                    git('add', '.')
                    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                        'commit', '-qm', 'pinned')
                    pinned = git('rev-parse', 'HEAD').decode().strip()
                    pinned_tree = git('rev-parse', 'HEAD^{tree}').decode().strip()
                    source.write_bytes(b'int replacement;\n')
                    git('add', '.')
                    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                        'commit', '-qm', 'replacement')
                    replacement = git('rev-parse', 'HEAD' if kind == 'commit' else 'HEAD^{tree}').decode().strip()
                    git('update-ref', 'HEAD', pinned)
                    git('replace', pinned if kind == 'commit' else pinned_tree, replacement)
                    git('tag', 'legitimate-pin', pinned)
                    if packed:
                        git('pack-refs', '--all', '--prune')
                    manifest = base / 'manifest.xml'
                    manifest.write_text(f'<manifest><project path="common" revision="{pinned}"/></manifest>')
                    before = {p.relative_to(tree): p.read_bytes() for p in tree.rglob('*') if p.is_file()}
                    self.assertEqual(git('rev-parse', 'HEAD').decode().strip(), pinned)
                    actual = git('--no-replace-objects', 'ls-tree', '-rz', pinned)
                    self.assertNotEqual(git('ls-tree', '-rz', pinned), actual)
                    with self.subTest(invariant='integrity reads use actual pinned objects'):
                        self.assertEqual(verifier.git(project, 'ls-tree', '-rz', pinned), actual)
                    for pinned_bytes in (False, True):
                        source.write_bytes(b'int pinned;\n' if pinned_bytes else b'int replacement;\n')
                        with self.subTest(pinned_bytes=pinned_bytes):
                            with self.subTest(invariant='reject cached replacement refs'):
                                with self.assertRaisesRegex(ValueError, 'replacement'):
                                    verifier.verify(manifest, tree, 1, safety_only=True)
                            build = (ROOT / 'build-gki-6.6.sh').read_text()
                            function = build[build.index('verify_resolved_manifest() {'):build.index('\nextract_and_verify_config()')]
                            bootstrap = build[build.index('# Cache seeding may carry'):build.index(
                                '[[ "$(git -C "$COMMON_DIR" rev-parse HEAD)"')]
                            marker = base / 'sync-invoked'
                            header = 'set -Eeuo pipefail\njson_value() { echo 1; }\n'
                            for key, value in dict(REPO_ROOT=ROOT, PINNED_MANIFEST=manifest,
                                                   KERNEL_DIR=tree, OUTPUT_MANIFEST=base / 'output.xml').items():
                                header += key + '=' + shlex.quote(str(value)) + '\n'
                            probe = header + function + '\ninstall_pinned_manifest() { :; }\n'
                            probe += 'timeout() { touch ' + shlex.quote(str(marker)) + '; return 1; }\n' + bootstrap
                            result = subprocess.run(['bash', '-c', probe], capture_output=True, text=True)
                            self.assertNotEqual(result.returncode, 0, result.stdout)
                            self.assertNotIn('SYNC_SKIPPED', result.stdout)
                            self.assertFalse(marker.exists())
                    source.write_bytes(b'int replacement;\n')
                    self.assertEqual({p.relative_to(tree): p.read_bytes() for p in tree.rglob('*') if p.is_file()}, before)

    def test_exact_source_bytes_and_nested_projects(self):
        for contamination in ('clean', 'clean-crlf', 'clean-gitfile', 'clean-repo-metadata', 'tracked', 'mode',
                              'untracked', 'ignored', 'nested-tracked', 'outside-git',
                              'outside-git-after-mismatch', 'outside-alternates', 'root-extra'):
            with self.subTest(contamination=contamination), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                tree = root / 'source'
                tree.mkdir()
                manifest = ET.Element('manifest')
                for relative in ('common', 'common/nested'):
                    project = tree / relative
                    project.mkdir(parents=True)
                    subprocess.run(['git', 'init', '-q', str(project)], check=True)
                    (project / 'source.c').write_text('int source;\n')
                    (project / '.gitignore').write_text('ignored.h\nnested/\n')
                    if contamination == 'clean-crlf':
                        (project / '.gitattributes').write_text('source.c text eol=crlf\n')
                        (project / 'source.c').write_bytes(b'int source;\r\n')
                    subprocess.run(['git', '-C', str(project), 'add', '.'], check=True)
                    subprocess.run(['git', '-C', str(project), '-c', 'user.name=Fixture', '-c',
                                    'user.email=fixture@example.invalid', 'commit', '-qm', 'source'], check=True)
                    revision = subprocess.check_output(['git', '-C', str(project), 'rev-parse', 'HEAD'], text=True).strip()
                    ET.SubElement(manifest, 'project', name=relative, path=relative, revision=revision)
                pinned = root / 'manifest.xml'
                ET.ElementTree(manifest).write(pinned)
                if contamination == 'tracked': (tree / 'common/source.c').write_text('int altered;\n')
                if contamination == 'mode': (tree / 'common/source.c').chmod(0o755)
                if contamination == 'nested-tracked': (tree / 'common/nested/source.c').write_text('int altered;\n')
                if contamination in ('untracked', 'ignored'):
                    (tree / 'common' / ('ignored.h' if contamination == 'ignored' else 'extra.h')).write_text('contamination\n')
                if contamination == 'root-extra': (tree / '.bazelrc').write_text('build --config=unexpected\n')
                if contamination.startswith('outside-git'):
                    (tree / 'common/nested/.git').rename(root / 'external.git')
                    (tree / 'common/nested/.git').symlink_to(root / 'external.git')
                    if contamination == 'outside-git-after-mismatch':
                        subprocess.run(['git', '-C', str(tree / 'common'), '-c', 'user.name=Fixture',
                                        '-c', 'user.email=fixture@example.invalid', 'commit', '--allow-empty',
                                        '-qm', 'stale head'], check=True)
                if contamination == 'outside-alternates':
                    (root / 'external-objects').mkdir()
                    (tree / 'common/.git/objects/info/alternates').write_text(str(root / 'external-objects') + '\n')
                if contamination in ('clean-gitfile', 'clean-repo-metadata'):
                    metadata = tree / '.repo/nested.git'
                    metadata.parent.mkdir()
                    (tree / 'common/nested/.git').rename(metadata)
                    if contamination == 'clean-gitfile':
                        (tree / 'common/nested/.git').write_text('gitdir: ../../.repo/nested.git\n')
                    else:
                        (tree / 'common/nested/.git').symlink_to('../../.repo/nested.git')
                build = (ROOT / 'build-gki-6.6.sh').read_text()
                function = build[build.index('verify_resolved_manifest() {'):build.index('\nextract_and_verify_config()')]
                header = 'set -Eeuo pipefail\njson_value() { echo 2; }\n'
                for key, value in dict(REPO_ROOT=ROOT, PINNED_MANIFEST=pinned, KERNEL_DIR=tree, OUTPUT_MANIFEST=root / 'output.xml').items():
                    header += key + '=' + shlex.quote(str(value)) + '\n'
                probe = root / 'probe.sh'
                probe.write_text(header + function + '\nverify_resolved_manifest\n')
                before = (tree / 'common/source.c').read_bytes()
                result = subprocess.run(['bash', str(probe)], capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, contamination.startswith('clean'), result.stderr)
                self.assertEqual((tree / 'common/source.c').read_bytes(), before)
                if contamination.startswith('outside-'):
                    bootstrap = build[build.index('# Cache seeding may carry'):build.index(
                        '[[ "$(git -C "$COMMON_DIR" rev-parse HEAD)"')]
                    sync_marker = root / 'sync-was-reached'
                    probe.write_text(header + function + '\ninstall_pinned_manifest() { :; }\n'
                                     'timeout() { touch ' + shlex.quote(str(sync_marker)) + '; return 1; }\n'
                                     + bootstrap)
                    result = subprocess.run(['bash', str(probe)], capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(sync_marker.exists(), 'unsafe metadata reached repo sync')


if __name__ == '__main__':
    unittest.main()
