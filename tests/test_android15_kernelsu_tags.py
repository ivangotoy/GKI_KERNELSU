#!/usr/bin/env python3
import os
import pathlib
import shlex
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class KernelSUTagTest(unittest.TestCase):
    def test_lightweight_and_annotated_objects_and_commits(self):
        for annotated in (False, True):
            with self.subTest(annotated=annotated), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                upstream = root / 'upstream'
                def git(*args):
                    return subprocess.check_output(['git', '-C', str(upstream), '-c', 'user.name=Fixture',
                                                    '-c', 'user.email=fixture@example.invalid', *args], text=True).strip()
                subprocess.run(['git', 'init', '-q', str(upstream)], check=True)
                git('commit', '--allow-empty', '-qm', 'base')
                base = git('rev-parse', 'HEAD')
                git('tag', *(['-a', '-m', 'annotated identity'] if annotated else []), 'v3.3.0')
                tag_object = git('rev-parse', 'refs/tags/v3.3.0')
                git('commit', '--allow-empty', '-qm', 'integration')
                head = git('rev-parse', 'HEAD')
                self.assertEqual(tag_object == base, not annotated)
                build = (ROOT / 'build-gki-6.6.sh').read_text()
                functions = build[build.index('clone_kernelsu_exact() {'):build.index('\n}', build.index('derive_kernelsu_official_sync() {'))+2]
                header = 'set -Eeuo pipefail\n'
                values = dict(KSUN_COMMIT=head, KSUN_BASE_COMMIT=base, KSUN_TAG_COMMIT=base,
                              KSUN_TAG_OBJECT=tag_object, KSUN_TAG='v3.3.0', KSUN_OFFICIAL_REPOSITORY=upstream,
                              KSUN_OFFICIAL_BRANCH='dev', KSUN_OFFICIAL_SYNC_COMMIT=base, KSUN_VERSION_OFFSET=100, KSUN_VERSION=101)
                for key, value in values.items(): header += key + '=' + shlex.quote(str(value)) + '\n'
                # Redirect the fixed source URL into this tiny local Git fixture only.
                env = dict(os.environ, GIT_CONFIG_COUNT='1',
                           GIT_CONFIG_KEY_0=f'url.{upstream}.insteadOf',
                           GIT_CONFIG_VALUE_0='https://github.com/pershoot/KernelSU-Next.git')
                dest = shlex.quote(str(root / 'checkout'))
                script = root / 'probe.sh'
                script.write_text(header + functions + f'\nclone_kernelsu_exact {dest}\nderive_kernelsu_official_sync {dest}\n')
                result = subprocess.run(['bash', str(script)], env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                for variable in ('KSUN_TAG_OBJECT', 'KSUN_TAG_COMMIT'):
                    script.write_text(header + functions + f'\n{variable}={"f"*40}\nderive_kernelsu_official_sync {dest}\n')
                    result = subprocess.run(['bash', str(script)], env=env, capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('version/tag identity mismatch', result.stderr)


if __name__ == '__main__':
    unittest.main()
