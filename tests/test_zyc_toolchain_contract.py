#!/usr/bin/env python3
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
        self.assertEqual(toolchain, {
            "name": "clang-r510928",
            "selection": "manifest-prebuilt",
            "source_repository_commit": "62dc563017359bca29c4a08f5f27d8ecae763462",
            "toolchain_tree": "59e32846f81c481717f686f631936c12b3ce3445",
            "llvm_commit": "477610d4d0d988e69dbc3fae4fe86bff3f07f2b5",
            "clang_sha256": "dc739fc44bb889146bd47732912cad457200af7de7c2fb5a7509b7a9974d6d67",
            "clang_binary_sha256": "76a620d8177fb973af7470a54d3b57f328e8dc1693d6017dab0d1496435fe271",
            "lld_sha256": "27fdf99341929eab1f615a3172169b8dadd117b76a05b0abfa0a21873d1626a0",
            "clang_version": "Android (11368308, +pgo, +bolt, +lto, +mlgo, based on r510928) clang version 18.0.0 (https://android.googlesource.com/toolchain/llvm-project 477610d4d0d988e69dbc3fae4fe86bff3f07f2b5)",
            "lld_version": "LLD 18.0.0 (compatible with GNU linkers)"
        })
        stem = json.loads(CONFIG.read_text())["build_identity"]["artifact_stem"]
        self.assertEqual(stem, "gki-a15-" + json.loads(CONFIG.read_text())["kernel_version"])
        self.assertEqual(json.loads(CONFIG.read_text())["build_profile"]["lto_mode"], "full")

    def test_default_build_verifies_then_continues_to_canonical_packaging(self):
        text = BUILD.read_text()
        self.assertIn("verify_official_toolchain()", text)
        self.assertEqual(text.count("verify_official_toolchain\n"), 1)
        self.assertNotIn("GKI_ZYC_EXPERIMENT", text)
        self.assertNotIn(".spike.json", text)
        self.assertLess(text.index("verify_official_toolchain\n"), text.index("tools/bazel build"))
        self.assertLess(text.index("tools/bazel build"), text.index("PACKAGE_SHA256="))

    def test_sandbox_uses_manifest_prebuilt_without_external_overlay(self):
        text = SANDBOX.read_text()
        self.assertNotIn('ZYC_TOOLCHAIN', text)
        self.assertNotIn('/review/zyc-toolchain', text)
        self.assertIn('disk "$KERNEL_CACHE"', text)
        build = BUILD.read_text()
        self.assertIn('TOOLCHAIN_CLANG_BINARY_SHA256', build)
        self.assertIn('HEAD:clang-r510928', build)
        self.assertIn('status --porcelain --untracked-files=all', build)



if __name__ == "__main__":
    unittest.main()
