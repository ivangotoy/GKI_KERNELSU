import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _disk_scratch

ROOT = Path(__file__).resolve().parents[1]
from tools import bakasu_source as bakasu
FIXTURE = ROOT / "tests/fixtures/bakasu-9097b1a1/kernel"
SUSFS_PATCH = ROOT / "tests/fixtures/susfs-2d11d711/50_add_susfs_in_gki-android15-6.6.patch.json"


def susfs_patch_bytes():
    raw = json.loads(SUSFS_PATCH.read_text()).encode("utf-8")
    assert hashlib.sha256(raw).hexdigest() == "e051760c99b856bfc95666ab80b3ca59649fe2c4a95220a1063c71a00fc24a45"
    return raw


class BakaSUSourceTests(unittest.TestCase):
    def test_rejects_changed_source_outside_replacement(self):
        original = (FIXTURE / "Kbuild").read_text()
        compat = (FIXTURE / "tools/susfs_compat.mk").read_text()
        with self.assertRaisesRegex(ValueError, "source bytes changed"):
            bakasu.transform(original.replace("kernelsu-objs := core/init.o", "kernelsu-objs := wrong.o"), compat)

    def test_apply_records_exact_transformation_and_rejects_without_writing(self):
        with tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"]) as directory:
            checkout = Path(directory)
            paths = ("kernel/Kbuild", "kernel/tools/susfs_compat.mk")
            for relative in paths:
                path = checkout / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                fixture = FIXTURE.parent / relative
                path.write_bytes(json.loads(fixture.with_suffix(".c.json").read_text()).encode("utf-8")
                                 if relative == "kernel/runtime/ksud_integration.c" else fixture.read_bytes())
            for relative in bakasu.IMMUTABLE:
                path = checkout / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                fixture = FIXTURE.parent / relative
                path.write_bytes(json.loads(fixture.with_suffix(".c.json").read_text()).encode("utf-8")
                                 if relative == "kernel/runtime/ksud_integration.c" else fixture.read_bytes())
            originals = tuple((checkout / relative).read_bytes() for relative in paths)
            evidence = bakasu.apply(checkout)
            transformed = tuple((checkout / relative).read_bytes() for relative in paths)
            for relative, before, after in zip(paths, originals, transformed):
                self.assertEqual(evidence[relative], {
                    "before_sha256": hashlib.sha256(before).hexdigest(),
                    "after_sha256": hashlib.sha256(after).hexdigest(),
                })
            with self.assertRaises(ValueError):
                bakasu.apply(checkout)
            self.assertEqual(tuple((checkout / relative).read_bytes() for relative in paths), transformed)

    def test_transform_preserves_checks_and_rejects_reapplication(self):
        original = (FIXTURE / "Kbuild").read_text()
        compat = (FIXTURE / "tools/susfs_compat.mk").read_text()
        kbuild, result = bakasu.transform(original, compat)
        self.assertEqual(result, compat[:compat.index("$(info -- $(REPO_NAME): susfs has NOT")])
        self.assertEqual(kbuild[kbuild.index("# call subst"):], original[original.index("# call subst"):])
        with self.assertRaises(ValueError):
            bakasu.transform(kbuild, result)

    def parse_kbuild(self, missing_hook=False):
        # Parse the real transformed Kbuild and its real inline/compat checks.
        # This does not compile a kernel or invoke Git.
        with tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"]) as directory:
            root = Path(directory)
            kernel = root / "BakaSU/kernel"
            (kernel / "tools").mkdir(parents=True)
            kbuild, compat = bakasu.transform((FIXTURE / "Kbuild").read_text(),
                                             (FIXTURE / "tools/susfs_compat.mk").read_text())
            (kernel / "Kbuild").write_text(kbuild)
            (kernel / "tools/susfs_compat.mk").write_text(compat)
            (kernel / "tools/inline_hook_check.mk").write_bytes((FIXTURE / "tools/inline_hook_check.mk").read_bytes())
            (kernel / "tools/kernel_compat.mk").write_bytes((FIXTURE / "tools/kernel_compat.mk").read_bytes())
            # Exercise upstream hook detection against the actual retained patch's
            # additions. This is a Make parser test, not kernel patch applicability
            # or a compilation test.
            hooks = {"fs/susfs.c": "", "include/linux/susfs.h": '#define SUSFS_VERSION "test"'}
            current = None
            for line in susfs_patch_bytes().decode().splitlines():
                if line.startswith("+++ b/"):
                    current = line.removeprefix("+++ b/")
                    hooks.setdefault(current, "")
                elif current and line.startswith("+") and not line.startswith("+++"):
                    hooks[current] += line[1:] + "\n"
            for name, text in hooks.items():
                path = root / "common" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("" if missing_hook and name == "fs/exec.c" else text)
            wrapper = root / "Makefile"
            wrapper.write_text(
                f"srctree := {root / 'common'}\n"
                "VERSION := 6\nPATCHLEVEL := 6\nCONFIG_KSU := y\n"
                "CONFIG_ARM64 := y\nCONFIG_KALLSYMS_ALL := y\nCONFIG_KSU_SUSFS := y\n"
                'CONFIG_KSU_FULL_NAME_FORMAT := "%TAG_NAME%-%COMMIT_SHA%"\n'
                f"include {kernel / 'Kbuild'}\n"
                'all:\n\t@echo ID=$(KSU_VERSION):$(KSU_VERSION_FULL) FLAGS=$(ccflags-y)\n'
            )
            return subprocess.run(["make", "--no-print-directory", "-f", str(wrapper)],
                                  capture_output=True, text=True, timeout=10)

    def test_real_make_identity_and_compat_detection(self):
        result = self.parse_kbuild()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ID=35224:v4.2.0-rc3-9097b1a1", result.stdout)
        self.assertIn("-DKSU_COMPAT_HAS_SUSFS_FEATURE_SELINUX_HIDE", result.stdout)

    def test_real_make_rejects_missing_inline_hook(self):
        result = self.parse_kbuild(missing_hook=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("You lost ksu_handle_execveat hook", result.stdout)


class CandidateSourceTests(unittest.TestCase):
    def test_exact_candidate_apply_verify_and_identity(self):
        from tests.bakasu_source_fixture import candidate_source, prepare_candidate
        from tools import bakasu_contract
        source = candidate_source()
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory) / 'BakaSU'
            prepare_candidate(checkout)
            evidence = bakasu.apply(checkout, source=source)
            self.assertEqual(bakasu.verify(checkout, source=source), evidence)
            self.assertIn('KSU_COMMIT_SHA := 896e8981', (checkout / 'kernel/Kbuild').read_text())
            self.assertEqual(bakasu_contract.identity(source=source)['commit'], source['identity']['commit'])
            path = checkout / 'kernel/runtime/ksud.h'
            path.write_text(path.read_text() + '\n')
            with self.assertRaises(ValueError): bakasu.verify(checkout, source=source)

    def test_wrong_hash_signature_and_lifetime_rejected(self):
        from tests.bakasu_source_fixture import candidate_source, prepare_candidate
        source = candidate_source()
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory) / 'BakaSU'
            prepare_candidate(checkout)
            for name, old, new in (
                ('kernel/runtime/ksud_integration.c', 'int ksu_handle_sys_read(', 'void ksu_handle_sys_read('),
                ('kernel/feature/selinux_hide.c', 'u32 *orig_sid_p, int *orig_rc_p)', 'u32 *orig_sid_p)'),
                ('kernel/feature/selinux_hide.c', 'if (!ksu_selinux_hide_running && backup_sepolicy)', 'if (backup_sepolicy)'),
                ('kernel/selinux/rules.c', 'backup_sepolicy = ksu_dup_sepolicy(old_pol);', 'backup_sepolicy = old_pol;'),
            ):
                path = checkout / name; original = path.read_bytes()
                path.write_bytes(original.replace(old.encode(), new.encode()))
                with self.assertRaises((ValueError, RuntimeError)):
                    bakasu.candidate(checkout, source['identity'], source['hashes'])
                hashes = dict(source['hashes'], **{name: hashlib.sha256(path.read_bytes()).hexdigest()})
                with self.assertRaises((ValueError, RuntimeError)):
                    bakasu.candidate(checkout, source['identity'], hashes)
                path.write_bytes(original)

    def test_forward_identity_and_safe_make_metadata(self):
        from tests.bakasu_source_fixture import candidate_source
        source = candidate_source()
        identity = dict(source['identity'], commit='a' * 40, commit_count=4700)
        forward = candidate_source(identity)
        result, _ = bakasu.transform(forward['files']['kernel/Kbuild'],
                                    forward['files']['kernel/tools/susfs_compat.mk'], source=forward)
        self.assertIn('KSU_COMMIT_SHA := aaaaaaaa', result)
        for bad in (dict(identity, tag='v1.2.3$(shell bad)'), dict(identity, commit_count=True),
                    dict(identity, commit='0' * 40), dict(identity, commit=bakasu.COMMIT)):
            with self.assertRaises(ValueError): candidate_source(bad)


if __name__ == "__main__":
    unittest.main()
