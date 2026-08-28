#!/usr/bin/env python3
import importlib.util
import os
import pathlib
import shutil
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/selinux_hide_compat.py"
WORK = pathlib.Path(os.environ.get("TMPDIR", ROOT / "tests")) / f"selinux-hide-test-{os.getpid()}"

spec = importlib.util.spec_from_file_location("selinux_hide_compat", TOOL)
if spec is None or spec.loader is None:
    raise AssertionError("selinux_hide compatibility tool is not importable")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


class SelinuxHideCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        WORK.mkdir(parents=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(WORK, ignore_errors=True)

    def write(self, text):
        path = WORK / "selinux_hide.c"
        path.write_text(text)
        return path

    def test_pointer_form_uses_explicit_null_comparisons(self):
        path = self.write(
            "static void (*security_dump_masked_av_fn)(void) = NULL;\n"
            "static void (*context_struct_compute_av_fn)(void) = NULL;\n"
            "if (!security_dump_masked_av_fn) return;\n"
            "if (security_dump_masked_av_fn) call();\n"
            "if (context_struct_compute_av_fn) call();\n"
        )
        self.assertEqual(tool.rewrite(path), "pointer")
        text = path.read_text()
        self.assertIn("if (security_dump_masked_av_fn != NULL)", text)
        self.assertIn("if (context_struct_compute_av_fn != NULL)", text)
        self.assertIn("if (!security_dump_masked_av_fn)", text)

    def test_extern_function_form_uses_addresses(self):
        path = self.write(
            "extern void security_dump_masked_av_fn(void);\n"
            "extern void context_struct_compute_av_fn(void);\n"
            "if (security_dump_masked_av_fn != NULL) call();\n"
            "if (context_struct_compute_av_fn) call();\n"
        )
        self.assertEqual(tool.rewrite(path), "function")
        text = path.read_text()
        self.assertIn("if (&security_dump_masked_av_fn != NULL)", text)
        self.assertIn("if (&context_struct_compute_av_fn != NULL)", text)

    def test_rewrite_preserves_mode_and_ignores_comments_and_strings(self):
        path = self.write(
            "static void (*security_dump_masked_av_fn)(void) = NULL;\n"
            "static void (*context_struct_compute_av_fn)(void) = NULL;\n"
            "// if (security_dump_masked_av_fn) must stay documentation\n"
            "const char *sample = \"if (context_struct_compute_av_fn)\";\n"
            "if (security_dump_masked_av_fn) call();\n"
            "if (context_struct_compute_av_fn) call();\n"
        )
        path.chmod(0o640)
        tool.rewrite(path)
        text = path.read_text()
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        self.assertIn(
            "// if (security_dump_masked_av_fn) must stay documentation", text
        )
        self.assertIn(
            'const char *sample = "if (context_struct_compute_av_fn)";', text
        )

    def test_relative_symlink_is_rejected_without_touching_referent(self):
        target = self.write(
            "static void (*security_dump_masked_av_fn)(void) = NULL;\n"
            "static void (*context_struct_compute_av_fn)(void) = NULL;\n"
            "if (security_dump_masked_av_fn) call();\n"
            "if (context_struct_compute_av_fn) call();\n"
        )
        original = target.read_bytes()
        link = WORK / "relative-link.c"
        link.symlink_to(target.name)
        previous = os.getcwd()
        try:
            os.chdir(WORK)
            with self.assertRaisesRegex(tool.CompatibilityError, "non-symlink"):
                tool.rewrite(pathlib.Path(link.name))
        finally:
            os.chdir(previous)
        self.assertEqual(target.read_bytes(), original)
        self.assertTrue(link.is_symlink())

    def test_unknown_or_mixed_declarations_fail_closed(self):
        for text in (
            "if (security_dump_masked_av_fn) call();\n",
            "extern void security_dump_masked_av_fn(void);\n"
            "static void (*context_struct_compute_av_fn)(void) = NULL;\n",
        ):
            with self.subTest(text=text):
                path = self.write(text)
                with self.assertRaisesRegex(tool.CompatibilityError, "declaration"):
                    tool.rewrite(path)


if __name__ == "__main__":
    unittest.main()
