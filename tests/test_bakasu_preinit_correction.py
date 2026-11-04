"""Correction regressions using captured d5e9e025 objects and real exec source."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
from tests import _disk_scratch
from tests import test_bakasu_current as captured
current_data = captured.current_data
from tools import selinux_hide_compat as hide, susfs_read_context as read


def image(root):
    return {str(p.relative_to(root)): (p.lstat().st_mode, os.readlink(p) if p.is_symlink() else p.read_bytes())
            for p in root.rglob('*') if p.is_symlink() or p.is_file()}


def function(text, signature):
    start = text.index(signature)
    first = text.index('{', start)
    depth = 1
    end = first + 1
    while depth:
        depth += (text[end] == '{') - (text[end] == '}')
        end += 1
    return text[start:end]


def run_exec_harness(root, consumer, producer):
    harness = (Path(__file__).parent / 'fixtures/bakasu-d5e9e025/exec-failure-harness.c').read_text()
    harness = harness.replace('/* ACTUAL_PRODUCER */', function(producer, 'int ksu_preinit_handle_post_execveat('))
    harness = harness.replace('/* ACTUAL_CONSUMER */', function(consumer, 'static int do_execveat_common('))
    path = root / 'exec-harness.c'; path.write_text(harness)
    subprocess.run(['/usr/bin/cc', '-std=gnu11', '-O0', str(path), '-o', str(root/'exec-harness')], check=True, capture_output=True)
    return subprocess.run([str(root/'exec-harness')], capture_output=True, text=True)


class CorrectionTests(unittest.TestCase):
    def fixture(self, root):
        return captured.CurrentIntegrationTests().fixture(root)

    def test_every_executable_input_mutation_rejected_before_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, commits, git, _ = self.fixture(root)
            for name, mode in current_data()['dependency_modes'].items():
                path = root / 'kernel/BakaSU' / name
                raw = os.readlink(path) if path.is_symlink() else path.read_bytes()
                if mode == '120000':
                    path.unlink(); path.symlink_to('../../wrong-uapi')
                else:
                    path.write_bytes(raw + b'/* mutation */')
                before = image(root)
                with self.subTest(name=name), mock.patch.object(read.subprocess, 'check_output', side_effect=git):
                    with self.assertRaisesRegex(hide.CompatibilityError, 'native init dependency'):
                        read.integrate(root, *commits, source=source, family='android15')
                    self.assertEqual(image(root), before)
                if mode == '120000':
                    path.unlink(); path.symlink_to(raw)
                else:
                    path.write_bytes(raw)

    def test_git_modes_and_local_link_semantics_rejected_before_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, commits, git, _ = self.fixture(root)
            for name, mode in current_data()['dependency_modes'].items():
                def bad_mode(command, **kwargs):
                    raw = git(command, **kwargs)
                    if command[3] == 'ls-tree' and command[-1] == name:
                        return raw.replace(mode.encode(), b'100755' if mode == '100644' else b'100644', 1)
                    return raw
                before = image(root)
                with self.subTest(git_mode=name), mock.patch.object(read.subprocess, 'check_output', side_effect=bad_mode):
                    with self.assertRaisesRegex(hide.CompatibilityError, 'native init dependency'):
                        read.integrate(root, *commits, source=source, family='android15')
                self.assertEqual(image(root), before)
            for name in ('kernel/include/uapi', 'kernel/preinit/runner/runner.c'):
                path = root / 'kernel/BakaSU' / name
                if path.is_symlink():
                    raw = os.readlink(path); path.unlink(); path.write_text(raw)
                else:
                    raw = path.read_bytes(); target = path.with_name('unbound.c')
                    target.write_bytes(raw); path.unlink(); path.symlink_to(target.name)
                before = image(root)
                with self.subTest(local_kind=name), mock.patch.object(read.subprocess, 'check_output', side_effect=git):
                    with self.assertRaisesRegex(hide.CompatibilityError, 'native init dependency'):
                        read.integrate(root, *commits, source=source, family='android15')
                self.assertEqual(image(root), before)

    def integrated(self, root):
        source, commits, git, _ = self.fixture(root)
        with mock.patch.object(read.subprocess, 'check_output', side_effect=git):
            read.integrate(root, *commits, source=source, family='android15')
        return root / 'kernel/BakaSU'

    def test_all_exec_failure_routes_reach_recovery_after_free_before_putname(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); baka = self.integrated(root)
            text = (root / 'kernel/common/fs/exec.c').read_text()
            body = text.split('static int do_execveat_common(', 1)[1].split('\nint kernel_execve(', 1)[0]
            recovery = body.index('if (unlikely(is_ksu_preinit_session))')
            self.assertLess(body.index('out_free:\n\tfree_bprm(bprm);'), recovery)
            self.assertLess(body.index('out_ret:'), recovery)
            self.assertLess(recovery, body.index('putname(filename);'))
            self.assertEqual(body.count('free_bprm(bprm);'), 1)
            self.assertIn('if (preinit_fd >= 0)', body)
            self.assertIn('is_ksu_preinit_session = false;\n\t\t\tgoto orig_flow;', body)
            producer = (baka / 'kernel/preinit/preinit.c').read_text()
            self.assertIn('if (*retval && *preinit_fd >= 0)', producer)

    def test_missing_or_incomplete_target_uapi_fails_explicitly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); baka = self.integrated(root)
            mk = baka / 'kernel/tools/code_generation/preinit_runner/preinit_runner.mk'
            for partial in (False, True):
                out = root / ('partial' if partial else 'missing'); out.mkdir()
                if partial:
                    h = out / 'usr/include/linux/unistd.h'; h.parent.mkdir(parents=True); h.write_text('')
                wrapper = root / 'probe.mk'
                wrapper.write_text(f'objtree := {out}\nsrctree := {root}/absent-target-source\nKSU_SRC := {baka}/kernel\nCC := /usr/bin/cc\ninclude {mk}\nprobe:; @echo unexpected-success\n')
                result = subprocess.run(['make', '-s', '-f', str(wrapper), 'probe'], capture_output=True, text=True)
                with self.subTest(partial=partial):
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('required target UAPI', result.stderr)
                    self.assertNotIn('preinit disabled', result.stderr)

    def test_actual_exec_body_fault_injection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); baka = self.integrated(root)
            result = run_exec_harness(root, (root/'kernel/common/fs/exec.c').read_text(),
                                      (baka/'kernel/preinit/preinit.c').read_text())
            self.assertEqual(result.returncode, 0, result.stderr)
