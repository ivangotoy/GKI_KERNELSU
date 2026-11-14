"""Execute the real packaging sections with current and future source fixtures."""
import copy
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
import zipfile

from tests import _disk_scratch
from tests.bakasu_source_fixture import prepare_selected
from tests.test_source_integration import adapter_fixture
from tools import bakasu_contract as official
from tools import gki_6_6_contract as android15
from tools import refresh_android12_components as android12
from tools import refresh_android15_6_6_components as refresh15

ROOT = pathlib.Path(__file__).resolve().parents[1]
REQUIRED = ('Image', 'anykernel.sh', 'META-INF/com/google/android/update-binary',
            'META-INF/com/google/android/updater-script', 'tools/ak3-core.sh', 'tools/busybox',
            'tools/magiskboot')


class PublicPackagingTests(unittest.TestCase):
    def test_real_current_and_future_packaging(self):
        for family, script_name, future_version in (
            ('android12', 'build-gki-5.10.sh', None),
            ('android15', 'build-gki-6.6.sh', None),
            ('android12', 'build-gki-5.10.sh', '5.10.999'),
            ('android15', 'build-gki-6.6.sh', '6.6.999'),
        ):
            with self.subTest(family=family, future=future_version), tempfile.TemporaryDirectory() as directory:
                scratch = pathlib.Path(directory)
                workspace = scratch / 'source-fixture'
                workspace.mkdir()
                (workspace / 'tools').mkdir()
                for tool in (ROOT / 'tools').glob('*.py'):
                    shutil.copyfile(tool, workspace / 'tools' / tool.name)
                # Git does not track an empty directory: a fresh clone has no
                # .github/patches/susfs while susfs-patches.json lists no patches.
                if (ROOT / '.github/patches/susfs').is_dir():
                    shutil.copytree(ROOT / '.github/patches/susfs', workspace / '.github/patches/susfs')
                shutil.copytree(ROOT / 'reproducibility', workspace / 'reproducibility')
                (workspace / '.github/config').mkdir(parents=True)
                for name in ('nomount.json', 'susfs-patches.json'):
                    shutil.copyfile(ROOT / '.github/config' / name, workspace / '.github/config' / name)
                script = (ROOT / script_name).read_text()
                if family == 'android12':
                    version = android12.one_assignment(script, 'SELECTED_KERNEL_VERSION')
                    if future_version:
                        script = script.replace(version, future_version)
                        version = future_version
                    (workspace / script_name).write_text(script)
                    filename = android12.source_derived_contract(script)['output_name']
                else:
                    profile = json.loads((ROOT / '.github/config/android15-6.6.json').read_text())
                    if future_version:
                        old_version = profile['kernel_version']
                        profile['kernel_version'] = future_version
                        profile['resolved_manifest']['path'] = profile['resolved_manifest']['path'].replace(old_version, future_version)
                        profile['sublevel'] = int(future_version.rsplit('.', 1)[1])
                        profile['build_identity'] = refresh15.derived_build_identity(profile)
                    report = json.loads((ROOT / 'reproducibility/android15-6.6-component-refresh.json').read_text())
                    report.pop('source_transition', None)
                    report['policy']['selected_source'] = 'pinned-live-lts-head-fail-if-branch-advances'
                    report['selected_source'] = refresh15.selected_source_identity(profile)
                    report['resolved_manifest'] = profile['resolved_manifest']
                    (workspace / 'reproducibility/android15-6.6-component-refresh.json').write_text(json.dumps(report))
                    android15.validate_target(profile, refresh_plan=report)
                    (workspace / '.github/config/android15-6.6.json').write_text(json.dumps(profile))
                    version = profile['kernel_version']
                    filename = profile['build_identity']['artifact_stem'] + '.zip'
                self.assertEqual(filename, f"gki-a{12 if family == 'android12' else 15}-{version}.zip")
                tree = scratch / 'AnyKernel3'
                for name in REQUIRED:
                    path = tree / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'synthetic packaging fixture\n')
                    path.chmod(0o644 if name == 'Image' else 0o755)
                image = scratch / 'Image'
                image.write_bytes((tree / 'Image').read_bytes())
                build = scratch / 'build'
                build.mkdir()
                if family == 'android15':
                    raw, original, adapter = adapter_fixture(build, current=True)
                    shutil.rmtree(build / 'kernel/BakaSU')
                prepare_selected(build, workspace, family)
                # Substitute only pinned Git blob reads and HEAD; validation remains real.
                bin_dir = scratch / 'bin'
                bin_dir.mkdir()
                git = bin_dir / 'git'
                git.write_text('#!/usr/bin/env python3\nimport os,sys,pathlib\na=sys.argv[1:]\n'
                    + 'if a[-2:] == ["rev-parse", "HEAD"]: print(' + repr(subprocess.check_output(
                        ['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()) + ')\n'
                    + 'elif len(a) == 4 and a[2] == "show" and a[3].endswith(":fs/super.c"): sys.stdout.buffer.write(pathlib.Path(' + repr(str(build / 'kernel/common/fs/super.c')) + ').read_bytes())\n'
                    + 'elif len(a) == 4 and a[2] == "show" and ":kernel_patches/" in a[3]: sys.stdout.buffer.write((pathlib.Path(a[1]) / a[3].split(":",1)[1]).read_bytes())\n'
                    + 'else: os.execv("/usr/bin/git", ["git"] + a)\n')
                git.chmod(0o755)
                output = workspace / filename
                env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ['PATH'],
                           REPO_ROOT=str(workspace), WORKSPACE=str(workspace), ANYKERNEL_DIR=str(tree),
                           NORMAL_IMAGE=str(image), BUILD_DIR=str(build), BUILD_ROOT=str(build), OUTPUT_NAME=filename,
                           OUTPUT_ZIP=str(output), PACKAGE_ZIP=str(output), SOURCE_DATE_EPOCH='1787585936')
                if family == 'android12':
                    functions = ''.join(
                        name + '() {\n' + script.split('\n' + name + '() {\n', 1)[1].split('\n}\n', 1)[0] + '\n}\n'
                        for name in ('claim_output', 'package_anykernel', 'verify_flash_archive', 'publish_flash_archive'))
                    command = ('CREATED_OUTPUTS=(); stage(){ :; }; require_file(){ test -f "$1"; }; '
                               'safe_remove_tree(){ rm -rf -- "$1"; }; die(){ echo "$*" >&2; exit 1; };\n'
                               + functions + 'package_anykernel\n'
                               'verify_flash_archive "$BUILD_DIR/$OUTPUT_NAME"\npublish_flash_archive\n')
                else:
                    command = script[script.index('python3 "$REPO_ROOT/tools/gki_archive_provenance.py"'):].split('\ncd "$REPO_ROOT"', 1)[0]
                result = subprocess.run(['bash', '-euo', 'pipefail', '-c', command], env=env,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                with zipfile.ZipFile(output) as archive:
                    self.assertIsNone(archive.testzip())
                    names = archive.namelist()
                    self.assertEqual(names.count('Image'), 1)
                    self.assertFalse(any(n.endswith(('.zip', '.ko')) or 'lkmloader' in n for n in names))
                    record = json.loads(archive.read('gki-provenance.json'))
                    self.assertEqual(record['filename'], filename)
                    self.assertEqual(record['family'], family)
                    self.assertEqual(record['payload']['sha256'], hashlib.sha256(archive.read('Image')).hexdigest())
                    if family == 'android15':
                        self.assertEqual(record['identity']['profile']['build_profile']['lto_mode'], 'full')
                    else:
                        self.assertEqual(record['identity']['build']['LTO_MODE'], 'full')


if __name__ == '__main__':
    unittest.main()
