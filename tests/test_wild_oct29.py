"""Offline checks for the retained consumers changed by the October 29 audit."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest import mock

import yaml
from tests import _disk_scratch
import importlib.util
ROOT = Path(__file__).resolve().parents[1]
def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / '.github/scripts' / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value
from tools import bakasu_contract


def action(name):
    return yaml.safe_load((ROOT / '.github/actions' / name / 'action.yml').read_text())


def shell(script, directory, **env):
    return subprocess.run(['bash', '-euc', script], cwd=directory,
                          env=dict(os.environ, **env), capture_output=True, text=True)


class WildOctober29Tests(unittest.TestCase):
    pass

    pass

    pass

    pass

    pass

    def test_idmap_residual_rejection_preserves_input(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as d:
            p=Path(d)/'susfs.c'
            original='i_uid_into_mnt(i_user_ns(inode), inode);\ni_user_ns(other);\n'
            p.write_text(original)
            result=subprocess.run(['python3',str(ROOT/'.github/scripts/susfs_idmap_compat.py'),str(p)],capture_output=True)
            self.assertNotEqual(result.returncode,0)
            self.assertEqual(p.read_text(),original)
            p.write_text(original.splitlines()[0])
            result=subprocess.run(['python3',str(ROOT/'.github/scripts/susfs_idmap_compat.py'),str(p)],capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(p.read_text(),'i_uid_into_mnt(&init_user_ns, inode);')

    def test_smaps_roundtrip_and_drift(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as d:
            p=Path(d)/'task_mmu.c'
            original='\t\tif (vma->vm_end > last_vma_end)\n\t\t\tsmap_gather_stats(vma, &mss, last_vma_end);\n'
            p.write_text(original)
            command=['python3',str(ROOT/'.github/scripts/susfs_fake_66_smaps.py'),str(p)]
            for mode in ('apply','apply','revert'):
                result=subprocess.run(command+[mode],capture_output=True)
                self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(p.read_text(),original)
            p.write_text('source drift')
            self.assertNotEqual(subprocess.run(command+['apply'],capture_output=True).returncode,0)
            self.assertEqual(p.read_text(),'source drift')

    def test_612_old_rollup_guards_all_three_calls(self):
        m=module('apply_susfs_compat')
        old=('static int show_smaps_rollup(\n\tvma_start = vma->vm_start;\n\tdo {\n'
             '\t\tsmap_gather_stats(vma, &mss, 0);\n'
             '\t\tsmap_gather_stats(vma, &mss, last_vma_end);\n'
             '\t\tsmap_gather_stats(vma, &mss, last_vma_end);\n'
             '\nstatic const struct seq_operations proc_pid_smaps_op')
        result=m.guard_old_rollup(old)
        self.assertEqual(result.count('if (!vma->vm_file || !(SUSFS_IS_INODE_SUS_MAP(file_inode(vma->vm_file))))'),3)
        with self.assertRaisesRegex(ValueError,'gather calls'):
            m.guard_old_rollup(old.replace('\t\tsmap_gather_stats(vma, &mss, 0);\n',''))

    pass

    def test_612_actual_application_checks_before_mutation(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as d:
            tree=Path(d);(tree/'fs/proc').mkdir(parents=True)
            # This is an explicitly synthetic minimal current-shape patch.
            source='#include <linux/dma-buf.h>\nint before;\nint end;\n'
            (tree/'fs/exec.c').write_text(source)
            (tree/'fs/proc/task_mmu.c').write_text('current source shape\n')
            patch=tree/'fixture.patch'
            patch.write_text('diff --git a/fs/exec.c b/fs/exec.c\n--- a/fs/exec.c\n+++ b/fs/exec.c\n@@ -1,3 +1,3 @@\n #include <linux/dma-buf.h>\n-int before;\n+int after;\n int end;\n')
            command=['python3',str(ROOT/'.github/scripts/apply_susfs_compat.py'),str(tree),str(patch)]
            result=subprocess.run(command,capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr)
            after=(tree/'fs/exec.c').read_bytes()
            result=subprocess.run(command,capture_output=True)
            self.assertNotEqual(result.returncode,0)
            self.assertEqual((tree/'fs/exec.c').read_bytes(),after)

    def test_612_application_inside_enclosing_repository_changes_the_tree(self):
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as d:
            outer=Path(d)
            subprocess.run(['git','init','-q',str(outer)],check=True,capture_output=True)
            tree=outer/'kernel';(tree/'fs/proc').mkdir(parents=True)
            (tree/'fs/exec.c').write_text('#include <linux/dma-buf.h>\nint before;\nint end;\n')
            (tree/'fs/proc/task_mmu.c').write_text('current source shape\n')
            patch=outer/'fixture.patch'
            patch.write_text('diff --git a/fs/exec.c b/fs/exec.c\n--- a/fs/exec.c\n+++ b/fs/exec.c\n@@ -1,3 +1,3 @@\n #include <linux/dma-buf.h>\n-int before;\n+int after;\n int end;\n')
            command=['python3',str(ROOT/'.github/scripts/apply_susfs_compat.py'),str(tree),str(patch)]
            result=subprocess.run(command,capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual((tree/'fs/exec.c').read_text(),'#include <linux/dma-buf.h>\nint after;\nint end;\n')
            self.assertNotEqual(subprocess.run(command,capture_output=True).returncode,0)

    pass
