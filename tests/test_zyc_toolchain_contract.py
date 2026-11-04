#!/usr/bin/env python3
import gzip
import json
import pathlib
import os
import re
import subprocess
import tempfile
import unittest


try:
    from tests import _disk_scratch
except ModuleNotFoundError:
    import _disk_scratch

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONFIG = ROOT / ".github/config/android15-6.6.json"
BUILD = ROOT / "build-gki-6.6.sh"
SANDBOX = ROOT / "tools/run-gki-6.6-sandbox.sh"
WORKFLOW = ROOT / ".forgejo/workflows/build-gki-6.6.yml"


class OfficialToolchainContractTests(unittest.TestCase):
    def run_tool_resolver(self, source, cache, tool):
        text = source.read_text()
        match = re.search(
            r"^resolve_official_tool\(\) \{\n.*?^\}", text, re.MULTILINE | re.DOTALL
        )
        self.assertIsNotNone(match, "sandbox is missing resolve_official_tool")
        script = "set -euo pipefail\nfail() { printf 'ERROR: %s\\n' \"$*\" >&2; exit 1; }\n"
        script += match.group(0)
        script += f"\nresolve_official_tool {str(cache)!r} {str(tool)!r}\n"
        return subprocess.run(
            ["bash", "-c", script], text=True, capture_output=True, check=False
        )

    def test_tool_resolver_accepts_authentic_in_tree_links_only(self):
        scratch = pathlib.Path(os.environ.get("TMPDIR", pathlib.Path.home() / ".cache/codex-work/test-zyc-toolchain-contract"))
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as temporary:
            root = pathlib.Path(temporary)
            cache = root / "extracted"
            bin_dir = cache / "bin"
            bin_dir.mkdir(parents=True)
            (bin_dir / "clang-18").write_text("clang")
            (bin_dir / "lld").write_text("lld")
            (bin_dir / "clang").symlink_to("clang-18")
            (bin_dir / "ld.lld").symlink_to("lld")

            for name, target in (("clang", "clang-18"), ("ld.lld", "lld")):
                result = self.run_tool_resolver(BUILD, cache, bin_dir / name)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(pathlib.Path(result.stdout.strip()), bin_dir / target)

            outside = root / "outside"
            outside.write_text("outside")
            (bin_dir / "clang").unlink()
            (bin_dir / "clang").symlink_to(outside)
            result = self.run_tool_resolver(BUILD, cache, bin_dir / "clang")
            self.assertNotEqual(result.returncode, 0)

            cache_link = root / "cache-link"
            cache_link.symlink_to(cache, target_is_directory=True)
            result = self.run_tool_resolver(
                BUILD, cache_link, cache_link / "bin/ld.lld"
            )
            self.assertNotEqual(result.returncode, 0)

    def test_build_body_tool_resolver_accepts_exact_links_and_rejects_unsafe_links(self):
        scratch = pathlib.Path(os.environ.get("TMPDIR", pathlib.Path.home() / ".cache/codex-work/test-zyc-toolchain-contract"))
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as temporary:
            root = pathlib.Path(temporary)
            toolchain = root / "extracted"
            bin_dir = toolchain / "bin"
            bin_dir.mkdir(parents=True)
            (bin_dir / "clang-18").write_text("clang")
            (bin_dir / "lld").write_text("lld")
            (bin_dir / "clang").symlink_to("clang-18")
            (bin_dir / "ld.lld").symlink_to("lld")

            for name, target in (("clang", "clang-18"), ("ld.lld", "lld")):
                result = self.run_tool_resolver(BUILD, toolchain, bin_dir / name)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(pathlib.Path(result.stdout.strip()), bin_dir / target)

            # Google ships an executable wrapper plus a separate clang-18.
            (bin_dir / "clang").unlink()
            (bin_dir / "clang").write_text("compiler wrapper")
            result = self.run_tool_resolver(BUILD, toolchain, bin_dir / "clang")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(pathlib.Path(result.stdout.strip()), bin_dir / "clang")

            outside = root / "outside"
            outside.write_text("outside")
            (bin_dir / "clang").unlink()
            (bin_dir / "clang").symlink_to(outside)
            result = self.run_tool_resolver(BUILD, toolchain, bin_dir / "clang")
            self.assertNotEqual(result.returncode, 0)

            toolchain_link = root / "toolchain-link"
            toolchain_link.symlink_to(toolchain, target_is_directory=True)
            result = self.run_tool_resolver(
                BUILD, toolchain_link, toolchain_link / "bin/ld.lld"
            )
            self.assertNotEqual(result.returncode, 0)

    def test_exact_official_identity_is_the_default(self):
        toolchain = json.loads(CONFIG.read_text())["official_toolchain"]
        self.assertEqual(toolchain, {'name': 'zyc-clang-18.0.0git-20240124', 'selection': 'frozen-overlay-at-common-clang-r510928-path', 'source_repository_commit': 'c6c5bc40dbcf6ecd98a0dc530aa774035e37b40b', 'llvm_commit': '3dea0aa8f4607888d0c32cd7a691d8090b1b73c7', 'asset_sha256': 'e81dce66254ec21b8d7fbbaea7d323a056f6ddee2790d629a22a819acad93e63', 'clang_sha256': 'b5503efa7d5a738eb95af3a60bfd59b580eb1a5324d721f8e064c40d11783697', 'lld_sha256': '744f3e46fe02a0ff882d9a69f1b20d67ee2d217df38070f018dd7b7c9d23d0b2', 'clang_version': 'ZyC clang version 18.0.0git (https://github.com/llvm/llvm-project 3dea0aa8f4607888d0c32cd7a691d8090b1b73c7)', 'lld_version': 'LLD 18.0.0 (compatible with GNU linkers)'})
        stem = json.loads(CONFIG.read_text())["build_identity"]["artifact_stem"]
        self.assertEqual(stem, "gki-a15-" + json.loads(CONFIG.read_text())["kernel_version"])
        self.assertEqual(json.loads(CONFIG.read_text())["build_profile"]["lto_mode"], "full")

    def test_default_build_verifies_then_continues_to_canonical_packaging(self):
        text = BUILD.read_text()
        self.assertIn("prepare_frozen_zyc_toolchain()", text)
        self.assertEqual(text.count("prepare_frozen_zyc_toolchain\n"), 1)
        self.assertNotIn("GKI_ZYC_EXPERIMENT", text)
        self.assertNotIn(".spike.json", text)
        self.assertLess(text.index("prepare_frozen_zyc_toolchain\n"), text.index("tools/bazel --batch build"))
        self.assertLess(text.index("tools/bazel --batch build"), text.index("PACKAGE_SHA256="))

    def test_sandbox_mounts_only_verified_pinned_overlay(self):
        text = SANDBOX.read_text()
        self.assertIn('zyc18_toolchain.py" verify-cache "$ZYC_TOOLCHAIN_CACHE"', text)
        self.assertIn('--ro-bind "$ZYC_TOOLCHAIN_CACHE" /review/zyc-toolchain', text)
        self.assertIn('disk "$ZYC_TOOLCHAIN_CACHE"', text)
        build = BUILD.read_text()
        self.assertIn('zyc18_toolchain.py" overlay "$ZYC_TOOLCHAIN_ROOT" "$toolchain_root"', build)
        self.assertNotIn('TOOLCHAIN_CLANG_BINARY_SHA256', build)

    pass



class ZyCOverlayTests(unittest.TestCase):
    def test_overlay_preserves_kleaf_and_python_and_rejects_escape(self):
        from unittest import mock
        from tools import zyc18_toolchain as zyc
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)/'payload'; (root/'bin').mkdir(parents=True); (root/'lib').mkdir()
            expected = dict(zyc.EXPECTED)
            for name, key in (('clang-18', 'clang'), ('lld', 'lld')):
                path = root/'bin'/name
                path.write_text('#!/bin/sh\necho ' + repr(expected[key + '_version']) + '\n')
                path.chmod(0o755); expected[key + '_sha256'] = zyc.digest(path)
            (root/'bin/clang').symlink_to('clang-18'); (root/'bin/ld.lld').symlink_to('lld')
            destination = pathlib.Path(directory)/'clang-r510928'; (destination/'bin').mkdir(parents=True)
            (destination/'BUILD.bazel').write_text('manifest Kleaf metadata\n')
            (destination/'bin/python3').write_text('manifest Python support\n')
            # Existing compiler is a wrapper; it must be replaced, not followed.
            (destination/'bin/clang').write_text('old wrapper\n')
            with mock.patch.object(zyc, 'EXPECTED', expected):
                zyc.overlay(root, destination)
                self.assertEqual((destination/'BUILD.bazel').read_text(), 'manifest Kleaf metadata\n')
                self.assertEqual((destination/'bin/python3').read_text(), 'manifest Python support\n')
                self.assertTrue((destination/'bin/clang').is_symlink())
                self.assertEqual(zyc.digest(destination/'bin/clang'), expected['clang_sha256'])
                outside = pathlib.Path(directory)/'outside'; outside.write_text('outside')
                (root/'bin/clang').unlink(); (root/'bin/clang').symlink_to(outside)
                with self.assertRaisesRegex(ValueError, 'escapes payload'): zyc.overlay(root, destination)
                self.assertEqual((destination/'bin/python3').read_text(), 'manifest Python support\n')


class ZyCCompilerLifecycleTests(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        from tests.nomount_fixture import producer_modules
        from tools import refresh_android15_6_6_components as refresh
        self.historical_inputs = json.loads((ROOT/'reproducibility/android15-6.6-zyc18-inputs.json').read_bytes())
        # Run833 inputs and report are one immutable historical fixture.
        historical_record = gzip.decompress(
            (ROOT/'tests/fixtures/android15-run833-refresh-report.json.gz').read_bytes())
        self.historical_record = historical_record
        self.assertEqual(refresh.reviewed_nomount(json.loads(historical_record)), self.historical_inputs['nomount'])
        workspace = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory(dir=_disk_scratch.ROOT)))
        report = workspace/'reproducibility/android15-6.6-component-refresh.json'
        report.parent.mkdir(parents=True); report.write_bytes(historical_record)
        # Own the authentic compiler-only pair/record across nested invocations;
        # an enclosing A12 refresh may legitimately advance the shared contract.
        pair = self.historical_inputs['nomount']
        contract = workspace/'.github/config/nomount.json'
        contract.parent.mkdir(parents=True); contract.write_text(json.dumps(pair))
        asset = workspace/pair['module_asset_path']; asset.parent.mkdir(parents=True)
        from tests.nomount_fixture import module_asset, bind_module_cache
        asset.write_bytes(module_asset(pair).read_bytes())
        bind_module_cache(self, workspace)
        for module in producer_modules(refresh):
            self.enterContext(mock.patch.object(module, 'NOMOUNT_CONTRACT', contract))

    def historical_profile(self):
        import copy
        profile = copy.deepcopy(self.historical_inputs['profile'])
        profile['candidate_calibration'] = json.loads(CONFIG.read_text())['candidate_calibration']
        return profile

    def test_lifecycle_owns_pending_state_with_run835_frozen_profile(self):
        from unittest import mock
        from tools import refresh_android15_6_6_components as refresh
        profile = self.historical_profile()
        # Authentic run835 result SHA256:
        # bc277f919063e7d0b170b17c00ede66ee43a1bed0327f69ff09c0617baebc870
        # Preserve its real candidate binding when modeling the enclosing state.
        profile['candidate_calibration'] = {
            'status': 'frozen',
            'expected_compiled_config_sha256': '680f553a5357ba544a2f81a9b6442bb758a32ca4943459c1a1b2c5fd45b46a43',
            'observed_normal_image_sha256': '9af4110d9421f29cd9f06b9539ba449bd606f1511fa5807771342855ac6d2e5e',
            'source': 'forgejo-refresh-run-835-commit-46983006f9a8b7022416776fdf0b425a9ee16d9b',
            'build_epoch': 1791174000,
        }
        self.assertEqual(refresh.calibration_state(profile), 'frozen')
        read_text = pathlib.Path.read_text
        def enclosing_frozen(path, *args, **kwargs):
            return json.dumps(profile) if path == CONFIG else read_text(path, *args, **kwargs)
        with mock.patch.object(pathlib.Path, 'read_text', enclosing_frozen):
            self.test_delivered_sources_pending_apply_freeze_and_correlated_handoff()

    def test_delivered_sources_pending_apply_freeze_and_correlated_handoff(self):
        import copy
        from tests.bakasu_producer_fixture import Android15Fixture
        from tests.test_bakasu_current import current_source
        from tools import refresh_android15_6_6_components as refresh, bakasu_baseline, bakasu_workflow
        fixture = type('Fixture', (Android15Fixture, unittest.TestCase), {})()
        fixture.setUp(); self.addCleanup(fixture.doCleanups)
        profile = self.historical_profile()
        # This lifecycle owns a pending start, including in post-freeze validation.
        profile['candidate_calibration'] = refresh.pending_calibration()
        fixture.data = copy.deepcopy(profile); fixture.cfg.write_text(json.dumps(profile))
        manifest = (ROOT/'tests/fixtures/android15-run833-resolved-manifest.xml').read_bytes()
        self.assertEqual(refresh.sha256_bytes(manifest), profile['resolved_manifest']['sha256'])
        manifest_path = fixture.root/profile['resolved_manifest']['path']
        manifest_path.parent.mkdir(parents=True, exist_ok=True); manifest_path.write_bytes(manifest)
        fixture.plan_path.write_bytes(self.historical_record)
        fixture.root_source = current_source()
        fixture.new_head = profile['selected_head_commit']; fixture.new_component = profile['dependencies']['anykernel3']
        before = copy.deepcopy(profile); before.pop('candidate_calibration')
        plan = fixture.discover()
        self.assertNotIn('source_transition', plan)
        refresh.require_compiler_only_inputs(plan, profile, fixture.root)
        self.assertTrue(refresh.apply_plan(fixture.cfg, fixture.plan_path, plan, compiler_only=True))
        pending = json.loads(fixture.cfg.read_text())
        self.assertEqual(refresh.calibration_state(pending), 'pending')
        unchanged = copy.deepcopy(pending); unchanged.pop('candidate_calibration'); self.assertEqual(before, unchanged)
        with self.assertRaisesRegex(ValueError, 'ordinary build rejects pending'):
            bakasu_baseline.validate_record(fixture.root, 'android15-6.6', allow_pending=False)
        result = fixture.calibration(pending)  # Explicit synthetic compiled evidence.
        digest = refresh.sha256_bytes(fixture.plan_path.read_bytes())
        approval = fixture.plan_path.with_name('android15-6.6-component-refresh-approval.json')
        refresh.freeze_calibration(fixture.cfg, result, fixture.plan_path, approval, 'a'*40, '123', '1', 'fixture', digest)
        frozen = json.loads(fixture.cfg.read_text())
        self.assertEqual(refresh.calibration_state(frozen), 'frozen')
        bakasu_workflow.bound_plan(fixture.root, frozen, plan['base_repository_commit'], digest, True)
        bakasu_baseline.validate_record(fixture.root, 'android15-6.6', allow_pending=False)
        self.assertEqual(frozen['official_toolchain'], profile['official_toolchain'])
        self.assertEqual(frozen['build_identity']['artifact_stem'] + '.zip', 'gki-a15-6.6.144.zip')
        for name in plan['components']:
            bad = copy.deepcopy(plan); bad['components'][name]['new'] = 'f'*40
            with self.subTest(component=name), self.assertRaisesRegex(refresh.RefreshError, 'compiler-only'):
                refresh.require_compiler_only_inputs(bad, profile, fixture.root)
        bad = copy.deepcopy(plan)
        bad['nomount']['old']['commit'] = bad['nomount']['new']['commit'] = 'f'*40
        with self.assertRaisesRegex(refresh.RefreshError, 'compiler-only'):
            refresh.require_compiler_only_inputs(bad, profile, fixture.root)
        bad = copy.deepcopy(plan); bad['source_transition'] = {}
        with self.assertRaisesRegex(refresh.RefreshError, 'compiler-only'):
            refresh.require_compiler_only_inputs(bad, profile, fixture.root)


class ZyCIdentityConsumersTests(unittest.TestCase):
    def test_banner_and_selected_linker_survive_inventory_cache_and_promotion(self):
        import copy
        import importlib.util
        from tools.zyc18_toolchain import EXPECTED
        def load(name, filename):
            spec = importlib.util.spec_from_file_location(name, ROOT/'tools'/filename)
            module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); return module
        inventory = load('zyc_inventory', 'compiled-config-inventory.py')
        audit = load('zyc_audit', 'cache-correctness-audit.py')
        for linker in ('', ', LLD 18.0.0'):
            banner = 'Linux version 6.6.144-android15-Wild (builder@host) (' + EXPECTED['clang_version'] + linker + ') #1'
            identity = inventory.verify_expected_compiler_identity(inventory.parse_compiler_identity(banner), EXPECTED)
            self.assertEqual(identity['producer'], 'ZyC')
            self.assertEqual(identity['lld_version'], '18.0.0')
            self.assertEqual(audit._validate_compiler_identity(identity), identity)
            bad = copy.deepcopy(identity); bad['llvm_commit'] = 'f'*40
            with self.assertRaises((RuntimeError, ValueError)):
                inventory.verify_expected_compiler_identity(bad, EXPECTED)
        bad_banner = 'Linux version fixture (' + EXPECTED['clang_version'] + ', LLD 17.0.0)'
        with self.assertRaisesRegex(RuntimeError, 'compiler identity mismatch'):
            inventory.verify_expected_compiler_identity(inventory.parse_compiler_identity(bad_banner), EXPECTED)


if __name__ == "__main__":
    unittest.main()
