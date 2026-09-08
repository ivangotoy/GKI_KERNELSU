#!/usr/bin/env python3
"""Bounded cache binding fixtures; host entry is covered by ownership probes."""
import importlib.util
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools/resolve_android15_source_cache.py'
SPEC = importlib.util.spec_from_file_location('cache_binding', TOOL)
binding = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(binding)


class CacheBindingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)

    def cache(self, name, family='android15-6.6-lts', version=6, patchlevel=6):
        cache = self.root / name
        (cache / '.repo/manifests').mkdir(parents=True)
        (cache / 'common').mkdir()
        (cache / '.repo/manifests/default.xml').write_text(
            '<manifest><project name="kernel/common" path="common" revision="'
            + 'a' * 40 + f'" upstream="{family}" dest-branch="{family}"/></manifest>')
        (cache / 'common/Makefile').write_text(
            f'VERSION = {version}\nPATCHLEVEL = {patchlevel}\nSUBLEVEL = 142\n')
        return cache

    def test_absent_default_without_suitable_cache_fails(self):
        with self.assertRaisesRegex(ValueError, 'found 0'):
            binding.resolve(self.root)

    def test_unique_existing_same_family_with_absent_default(self):
        cache = self.cache('gki-kernel-cache-established/kernel')
        before = {str(p): p.read_bytes() for p in cache.rglob('*') if p.is_file()}
        self.assertEqual(binding.resolve(self.root), cache)
        self.assertEqual(before, {str(p): p.read_bytes() for p in cache.rglob('*') if p.is_file()})

    def test_new_generic_default_has_priority(self):
        self.cache('gki-kernel-cache-established/kernel')
        cache = self.cache('kernel-6.6')
        self.assertEqual(binding.resolve(self.root), cache)

    def test_wrong_family_is_not_selected(self):
        wrong = self.cache('gki-kernel-cache', 'android12-5.10', 5, 10)
        with self.assertRaisesRegex(ValueError, 'found 0'):
            binding.resolve(self.root)
        right = self.cache('gki-kernel-cache-established/kernel')
        self.assertEqual(binding.resolve(self.root), right)
        with self.assertRaisesRegex(ValueError, 'not Android15/6.6'):
            binding.resolve(self.root, str(wrong))

    def test_ambiguity_fails(self):
        self.cache('gki-kernel-cache-first/kernel')
        self.cache('gki-kernel-cache-second')
        with self.assertRaisesRegex(ValueError, 'found 2'):
            binding.resolve(self.root)

    def test_explicit_generic_override_has_priority_and_cli_support(self):
        self.cache('kernel-6.6')
        cache = self.cache('operator-selected')
        self.assertEqual(binding.resolve(self.root, str(cache)), cache)
        result = subprocess.run(['python3', str(TOOL), '--cache-root', str(self.root)],
                                env=dict(os.environ, GKI_KERNEL_CACHE_DIR=str(cache)),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(cache))

    def test_invalid_default_or_override_never_falls_back(self):
        self.cache('gki-kernel-cache-established/kernel')
        wrong = self.cache('kernel-6.6', 'android12-5.10', 5, 10)
        with self.assertRaises(ValueError):
            binding.resolve(self.root)
        for override in (str(wrong), str(self.root / 'missing'), 'relative/cache'):
            with self.subTest(override=override), self.assertRaises((ValueError, OSError)):
                binding.resolve(self.root, override)

    def test_manifest_and_kernel_must_agree(self):
        cache = self.cache('gki-kernel-cache-established/kernel', version=5, patchlevel=10)
        with self.assertRaisesRegex(ValueError, 'kernel is not 6.6'):
            binding.validate(cache)
        (cache / 'common/Makefile').write_text('VERSION = 6\nPATCHLEVEL = 6\n')
        manifest = cache / '.repo/manifests/default.xml'
        for text in ('<manifest/>', '<broken', manifest.read_text().replace(
                'dest-branch="android15-6.6-lts"', 'dest-branch="android12-5.10"')):
            manifest.write_text(text)
            with self.assertRaises((ValueError, binding.ET.ParseError)):
                binding.validate(cache)

    def test_symlinked_cache_parent_and_metadata_are_rejected(self):
        cache = self.cache('original/kernel')
        alias = self.root / 'gki-kernel-cache-alias'
        alias.symlink_to(cache.parent, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symlinks'):
            binding.resolve(self.root, str(alias / 'kernel'))
        with self.assertRaisesRegex(ValueError, 'found 0'):
            binding.resolve(self.root)
        manifest = cache / '.repo/manifests/default.xml'
        content = manifest.read_bytes()
        manifest.unlink()
        other = self.root / 'other.xml'
        other.write_bytes(content)
        manifest.symlink_to(other)
        with self.assertRaisesRegex(ValueError, 'symlinks'):
            binding.validate(cache)

    def test_ownership_write_permissions_and_disk_guards(self):
        cache = self.cache('gki-kernel-cache-established/kernel')
        with mock.patch.object(binding.os, 'getuid', return_value=os.getuid() + 1):
            with self.assertRaisesRegex(ValueError, 'owned'):
                binding.validate(cache)
        cache.chmod(0o777)
        with self.assertRaisesRegex(ValueError, 'writable'):
            binding.validate(cache)
        cache.chmod(0o700)
        for fs in ('tmpfs', 'ramfs', 'nfs', 'nfs4'):
            with self.subTest(fs=fs), mock.patch.object(binding.subprocess, 'check_output', return_value=fs):
                with self.assertRaisesRegex(ValueError, 'ext4 or xfs'):
                    binding.validate(cache)

    def test_discovery_does_not_recurse(self):
        self.cache('unrelated/gki-kernel-cache-hidden/kernel')
        self.cache('gki-kernel-cache-container/nested/kernel')
        with self.assertRaisesRegex(ValueError, 'found 0'):
            binding.resolve(self.root)



if __name__ == '__main__':
    unittest.main()
