import os
#!/usr/bin/env python3
import json
import pathlib
import re
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
CONFIG = ROOT / ".github/config/android15-6.6.json"
BUILD = ROOT / "build-gki-6.6.sh"
SANDBOX = ROOT / "tools/run-gki-6.6-sandbox.sh"


class ZyCToolchainContractTests(unittest.TestCase):
    def run_tool_resolver(self, source, cache, tool):
        text = source.read_text()
        match = re.search(
            r"^resolve_zyc_tool\(\) \{\n.*?^\}", text, re.MULTILINE | re.DOTALL
        )
        self.assertIsNotNone(match, "sandbox is missing resolve_zyc_tool")
        script = "set -euo pipefail\nfail() { printf 'ERROR: %s\\n' \"$*\" >&2; exit 1; }\n"
        script += match.group(0)
        script += f"\nresolve_zyc_tool {str(cache)!r} {str(tool)!r}\n"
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
                result = self.run_tool_resolver(SANDBOX, cache, bin_dir / name)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(pathlib.Path(result.stdout.strip()), bin_dir / target)

            outside = root / "outside"
            outside.write_text("outside")
            (bin_dir / "clang").unlink()
            (bin_dir / "clang").symlink_to(outside)
            result = self.run_tool_resolver(SANDBOX, cache, bin_dir / "clang")
            self.assertNotEqual(result.returncode, 0)

            cache_link = root / "cache-link"
            cache_link.symlink_to(cache, target_is_directory=True)
            result = self.run_tool_resolver(
                SANDBOX, cache_link, cache_link / "bin/ld.lld"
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

    def test_exact_frozen_zyc_identity_is_the_default(self):
        toolchain = json.loads(CONFIG.read_text())["official_toolchain"]
        self.assertEqual(toolchain, {
            "name": "zyc-clang-18.0.0git-20240124",
            "selection": "frozen-overlay-at-common-clang-r510928-path",
            "source_repository_commit": "c6c5bc40dbcf6ecd98a0dc530aa774035e37b40b",
            "llvm_commit": "3dea0aa8f4607888d0c32cd7a691d8090b1b73c7",
            "asset_sha256": "e81dce66254ec21b8d7fbbaea7d323a056f6ddee2790d629a22a819acad93e63",
            "clang_sha256": "b5503efa7d5a738eb95af3a60bfd59b580eb1a5324d721f8e064c40d11783697",
            "lld_sha256": "744f3e46fe02a0ff882d9a69f1b20d67ee2d217df38070f018dd7b7c9d23d0b2",
            "clang_version": "ZyC clang version 18.0.0git (https://github.com/llvm/llvm-project 3dea0aa8f4607888d0c32cd7a691d8090b1b73c7)",
            "lld_version": "LLD 18.0.0 (compatible with GNU linkers)",
        })
        stem = json.loads(CONFIG.read_text())["build_identity"]["artifact_stem"]
        self.assertEqual(stem, "gki-a15-" + json.loads(CONFIG.read_text())["kernel_version"])
        self.assertEqual(json.loads(CONFIG.read_text())["build_profile"]["lto_mode"], "full")

    def test_default_build_overlays_then_continues_to_canonical_packaging(self):
        text = BUILD.read_text()
        self.assertIn("prepare_frozen_zyc_toolchain()", text)
        self.assertEqual(text.count("prepare_frozen_zyc_toolchain\n"), 1)
        self.assertNotIn("GKI_ZYC_EXPERIMENT", text)
        self.assertNotIn(".spike.json", text)
        self.assertLess(text.index("prepare_frozen_zyc_toolchain\n"), text.index("tools/bazel build"))
        self.assertLess(text.index("tools/bazel build"), text.index("PACKAGE_SHA256="))

    def test_sandbox_binds_only_exact_verified_disk_backed_cache(self):
        text = SANDBOX.read_text()
        self.assertIn("GKI_TOOLCHAIN_CACHE_DIR", text)
        self.assertIn(
            '--ro-bind "$ZYC_TOOLCHAIN_CACHE" '
            "/review/zyc-toolchain",
            text,
        )
        self.assertIn('disk "$ZYC_TOOLCHAIN_CACHE"', text)
        self.assertIn('! -L "$ZYC_TOOLCHAIN_CACHE"', text)
        for digest in (
            "b5503efa7d5a738eb95af3a60bfd59b580eb1a5324d721f8e064c40d11783697",
            "744f3e46fe02a0ff882d9a69f1b20d67ee2d217df38070f018dd7b7c9d23d0b2",
        ):
            self.assertIn(digest, text)
        self.assertIn('"$ZYC_TOOLCHAIN_CACHE/bin/clang" --version', text)
        self.assertIn('"$ZYC_TOOLCHAIN_CACHE/bin/ld.lld" --version', text)
        self.assertNotIn('"$ZYC_LLD_TARGET" --version', text)

if __name__ == "__main__":
    unittest.main()
