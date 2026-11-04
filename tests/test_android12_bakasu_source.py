"""Real retained Baka blobs; lifecycle transport/calibration remain synthetic."""
import copy
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import _disk_scratch
from tests import test_android12_run834_integration as old
from tools import bakasu_source as b, bakasu_contract as contract
from tools import android12_bakasu_source as supported, selinux_hide_compat as hide

CAPTURE = Path(__file__).parent / 'fixtures/bakasu-516d3e87-source.json.gz'


def source():
    return json.loads(gzip.decompress(CAPTURE.read_bytes()))


def capture():
    d = old.data()
    s = source()
    d['source'] = s
    d['baka_commit'] = s['identity']['commit']
    d['dependencies'] = {n: s['files'][n] for n in d['dependencies']}
    d['baka'] = {n: s['files'][n] for n in d['baka']}
    plan = d['plan']
    selection = plan['root_selection']
    selection['source'] = s
    selection['identity'] = contract.identity(source=s)
    selection['component']['new'] = s['identity']['commit']
    after = b.transform(*(s['files'][n] for n in b.SOURCE_PATHS[:2]), source=s)
    selection['transformation'] = {n: dict(before_sha256=s['hashes'][n],
        after_sha256=hashlib.sha256(text.encode()).hexdigest()) for n, text in zip(b.SOURCE_PATHS[:2], after)}
    selection['transformation']['upstream_source_sha256'] = dict(s['hashes'])
    selection['transformation']['upstream_source_modes'] = dict(s['modes'])
    plan['kernelsu'] = selection['identity']
    plan['bakasu_source'] = selection['transformation']
    plan['components']['KERNELSU_COMMIT'] = selection['component']
    plan['susfs_patches'] = contract.patches(selection['identity'])
    return d


class SourceTests(unittest.TestCase):
    def test_real_source_apply_and_newer_identity_same_consumed_bytes(self):
        for commit in (source()['identity']['commit'], 'a' * 40):
            d = capture(); d['source']['identity']['commit'] = commit; d['baka_commit'] = commit
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                s, commits, git = old.fixture(root, d)
                with mock.patch.object(subprocess, 'check_output', side_effect=git):
                    record = old.read.integrate(root, *commits, source=s)
                    self.assertEqual(old.read.verify(root, *commits, source=s), record)
                    evidence = b.verify(root/'kernel/BakaSU', source=s, family='android12')
                    self.assertEqual(evidence['upstream_source_sha256'], supported.HASHES)
                for n in ('kernel/core/init.c', 'kernel/selinux/selinux.h',
                          'kernel/infra/file_wrapper.c', 'kernel/infra/btf_parser.c',
                          'kernel/infra/btf_parser.h', 'kernel/selinux/inode.c'):
                    self.assertEqual((root/'kernel/BakaSU'/n).read_text(), s['files'][n])

    def test_partial_mixed_unsupported_and_tampered_proofs_reject(self):
        s = source()
        self.assertEqual(s['hashes'], supported.HASHES)
        for name in s['files']:
            for rehash in (False, True):
                bad = copy.deepcopy(s)
                bad['files'][name] += '\n'
                if rehash:
                    bad['hashes'][name] = hashlib.sha256(bad['files'][name].encode()).hexdigest()
                with self.subTest(name=name, rehash=rehash), self.assertRaises(ValueError):
                    b.validate_closure(bad)
            bad = copy.deepcopy(s)
            del bad['files'][name]; del bad['hashes'][name]
            with self.assertRaises(ValueError): b.validate_closure(bad)
        for name in ('kernel/core/init.c', 'kernel/selinux/selinux.h', 'kernel/Kbuild'):
            bad = copy.deepcopy(s)
            bad['files'][name] = old.data()['source']['files'].get(name, old.data()['dependencies'].get(name, old.data()['baka'].get(name)))
            bad['hashes'][name] = hashlib.sha256(bad['files'][name].encode()).hexdigest()
            with self.assertRaises(ValueError): b.validate_closure(bad)
        selection = capture()['plan']['root_selection']
        contract.validate_selection(selection, 'android12')
        other_family = copy.deepcopy(selection); other_family['family'] = 'android15-6.6'
        contract.validate_selection(other_family, 'android15')
        bad = copy.deepcopy(selection); bad['identity']['commit_count'] += 1
        with self.assertRaises(ValueError): contract.validate_selection(bad, 'android12')

    def test_kbuild_counts_order_identity_and_compat_checks_remain(self):
        # Self-consistent proof hashes must not bypass structural checks.
        s = source(); name = 'kernel/Kbuild'; compat = s['files'][b.SOURCE_PATHS[1]]
        start = '$(shell cd $(KSU_SRC); [ -f ../.git/shallow ] && $(GIT_BIN) fetch --unshallow)\n'
        for old_text, new_text in ((start, start * 2),
                ('$(error You should use $(REPO_NAME) as a git submodule instead of copying code directly)', ''),
                ('# call subst to process placeholders\n', ''),
                ('KSU_LOCAL_VERSION := $(shell cd $(KSU_SRC); $(GIT_BIN) rev-list --count HEAD)', 'KSU_LOCAL_VERSION := 1')):
            bad = copy.deepcopy(s); bad['files'][name] = bad['files'][name].replace(old_text, new_text)
            bad['hashes'][name] = hashlib.sha256(bad['files'][name].encode()).hexdigest()
            with self.assertRaises(ValueError): b.transform(bad['files'][name], compat, source=bad)
        bad = copy.deepcopy(s)
        bad['files'][name] = '# call subst to process placeholders\n' + bad['files'][name].replace('# call subst to process placeholders\n', '')
        bad['hashes'][name] = hashlib.sha256(bad['files'][name].encode()).hexdigest()
        with self.assertRaisesRegex(ValueError, 'order changed'):
            b.transform(bad['files'][name], compat, source=bad)
        bad = copy.deepcopy(s); n = b.SOURCE_PATHS[1]; bad['files'][n] += '\n'
        bad['hashes'][n] = hashlib.sha256(bad['files'][n].encode()).hexdigest()
        with self.assertRaises(ValueError): b.transform(bad['files'][name], bad['files'][n], source=bad)

    def test_dependency_local_and_git_object_tamper_reject_before_writes(self):
        from tests.test_bakasu_preinit_correction import image
        for integrated in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory); s, commits, git = old.fixture(root, capture())
                with mock.patch.object(subprocess, 'check_output', side_effect=git):
                    if integrated: old.read.integrate(root, *commits, source=s)
                    for n in supported.HASHES:
                        path = root/'kernel/BakaSU'/n
                        if path.is_symlink(): continue
                        raw = path.read_bytes(); path.write_bytes(raw + b'/* tamper */')
                        before = image(root)
                        with self.subTest(integrated=integrated, name=n), self.assertRaises((ValueError, hide.CompatibilityError)):
                            hide.integrate_android12(root, *commits[:2], s, verify=integrated)
                        self.assertEqual(image(root), before); path.write_bytes(raw)
                before = image(root)
                def changed(command, **kwargs):
                    raw = git(command, **kwargs)
                    return raw + b'/* tamper */' if command[-1] == commits[2] + ':kernel/core/init.c' else raw
                with mock.patch.object(subprocess, 'check_output', side_effect=changed), self.assertRaises((ValueError, hide.CompatibilityError)):
                    hide.integrate_android12(root, *commits[:2], s, verify=integrated)
                self.assertEqual(image(root), before)
                link = root/'kernel/BakaSU/kernel/include/uapi'
                target = link.readlink(); link.unlink(); link.write_text(str(target))
                with self.assertRaises(ValueError): b.candidate(root/'kernel/BakaSU', s['identity'], s['hashes'])
                link.unlink(); link.symlink_to('unsupported')
                with self.assertRaises(ValueError): b.candidate(root/'kernel/BakaSU', s['identity'], s['hashes'])


class LifecycleTests(old.Run834LifecycleTests):
    capture = staticmethod(capture)
