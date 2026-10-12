#!/usr/bin/env python3
import ast
import hashlib
import json
import re
import subprocess
import importlib.util
import os
import pathlib
import shutil
import unittest
from unittest import mock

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


class LinkageCompatibilityTests(unittest.TestCase):
    setUpClass = classmethod(SelinuxHideCompatibilityTests.setUpClass.__func__)
    tearDownClass = classmethod(SelinuxHideCompatibilityTests.tearDownClass.__func__)
    write = SelinuxHideCompatibilityTests.write
    FIXTURES = ROOT / "tests/fixtures/selinux-hide-linkage"


    def fixture(self, name):
        return (self.FIXTURES / (name + ".c")).read_text()

    def test_immutable_upstream_fixtures(self):
        provenance = json.loads((self.FIXTURES / "provenance.json").read_text())
        for name, record in provenance.items():
            data = (self.FIXTURES / (name + ".c")).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), record["sha256"])
            self.assertEqual(hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest(), record["git_blob"])
            self.assertIn(record["sha256"], tool.LINKAGE_FORMS)

    def patch(self, name):
        directory = WORK / "patch" / name
        path = directory / "kernel/feature/selinux_hide.c"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.fixture(name))
        result = subprocess.run(
            ["patch", "--batch", "--forward", "--no-backup-if-mismatch", "-d", str(directory), "-p1"],
            input=(ROOT / ".github/actions/kernelsu/patches/static.patch").read_text(),
            capture_output=True, text=True, timeout=10,
        )
        return result, path.read_text()

    def test_original_patch_rejection_and_exact_legacy_patch_equivalence(self):
        result, unchanged = self.patch("conditional")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Hunk #1 FAILED", result.stdout)
        self.assertEqual(unchanged, self.fixture("conditional"))
        result, expected = self.patch("legacy")
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.write(self.fixture("legacy"))
        self.assertEqual(tool.rewrite(path, linkage=True), "legacy")
        self.assertEqual(path.read_text(), expected)
        self.assertEqual(tool.rewrite(path, linkage=True), "legacy-patched")
        self.assertEqual(path.read_text(), expected)

    def test_conditional_is_unchanged_and_idempotent(self):
        original = self.fixture("conditional")
        path = self.write(original)
        path.chmod(0o640)
        for _ in range(2):
            self.assertEqual(tool.rewrite(path, linkage=True), "conditional")
            self.assertEqual(path.read_text(), original)
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_android12_production_linkage_invocation_preserves_reviewed_bytes(self):
        build = (ROOT / "build-gki-5.10.sh").read_text()
        setup = build.split("\nsetup_kernelsu() {\n", 1)[1].split("\n}\n", 1)[0]
        command = ('  python3 "$WORKSPACE/tools/selinux_hide_compat.py" --linkage \\\n'
                   '    "$KERNEL_DIR/KernelSU-Next/kernel/feature/selinux_hide.c"')
        self.assertEqual(setup.count(command), 1)
        self.assertNotIn("static.patch", setup)
        self.assertNotIn("$STATIC_PATCH", setup)
        kernel = WORK / "android12"
        path = kernel / "KernelSU-Next/kernel/feature/selinux_hide.c"
        path.parent.mkdir(parents=True)
        result, legacy = self.patch("legacy")
        self.assertEqual(result.returncode, 0, result.stderr)
        for name, expected in (("legacy", legacy.encode()),
                               ("conditional", (self.FIXTURES / "conditional.c").read_bytes()),
                               ("upstream-fixed", (self.FIXTURES / "upstream-fixed.c").read_bytes())):
            with self.subTest(name=name):
                path.write_bytes((self.FIXTURES / (name + ".c")).read_bytes())
                path.chmod(0o640)
                for _ in range(2):
                    result = subprocess.run(
                        ["bash", "-euc", command],
                        env=dict(os.environ, WORKSPACE=str(ROOT), KERNEL_DIR=str(kernel)),
                        capture_output=True, text=True, timeout=10,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(path.read_bytes(), expected)
                    self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_android12_production_provenance_linkage_identity(self):
        # Execute the production emitter's functions and exact component expression.
        # Only Git's pinned-blob read is supplied by immutable TEST ONLY fixtures.
        build = (ROOT / "build-gki-5.10.sh").read_text()
        emitter = build.split("python3 - \"$staged_manifest\" <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        tree = ast.parse(emitter)
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
        components = [value for node in ast.walk(tree) if isinstance(node, ast.Dict)
                      for key, value in zip(node.keys, node.values)
                      if isinstance(key, ast.Constant) and key.value == "component_identities"]
        self.assertEqual(len(components), 1)
        component = next(value for key, value in zip(components[0].keys, components[0].values)
                         if key.value == "KernelSU-Next")
        namespace = dict(os=os, pathlib=pathlib, hashlib=hashlib)
        exec(compile(ast.Module(body=functions, type_ignores=[]), "production-provenance", "exec"), namespace)
        expression = compile(ast.Expression(component), "production-component", "eval")
        kernel = WORK / "provenance"
        source = kernel / "KernelSU-Next/kernel/feature/selinux_hide.c"
        source.parent.mkdir(parents=True)
        # Run the actual environment bindings, so a missing/miswired shell input fails.
        bindings = "\n".join(line for line in build.splitlines()
                             if line.startswith(("  PROV_SELINUX_HIDE_HELPER=", "  PROV_KERNELSU_SOURCE=")))
        result = subprocess.run(["bash", "-euc", bindings + "\npython3 -c 'import os,json; print(json.dumps(dict(os.environ)))'"],
                                env=dict(os.environ, WORKSPACE=str(ROOT), KERNEL_DIR=str(kernel)),
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        env = json.loads(result.stdout)
        env.update({"PROV_KERNELSU_" + key: value for key, value in
                    dict(COMMIT="a" * 40, BASE_COMMIT="b" * 40, VERSION="1",
                         TAG="TEST ONLY", MANAGER_URL="TEST ONLY").items()})
        for name, behavior in (("legacy", "legacy-adapted"), ("conditional", "conditional-no-op"),
                               ("upstream-fixed", "upstream-fixed-no-op")):
            original = (self.FIXTURES / (name + ".c")).read_bytes()
            source.write_bytes(original)
            subprocess.run(["python3", str(TOOL), "--linkage", str(source)], check=True,
                           capture_output=True, timeout=10)
            integrated = source.read_bytes()
            with self.subTest(name=name), mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch("subprocess.check_output", return_value=original) as git:
                record = eval(expression, namespace)
                self.assertNotIn("local_static_patch", record)
                identity = record["selinux_hide_linkage"]
                self.assertEqual(identity, dict(
                    helper=dict(path="tools/selinux_hide_compat.py",
                                sha256=hashlib.sha256(TOOL.read_bytes()).hexdigest(), size=TOOL.stat().st_size),
                    arguments=["--linkage"], source_path="kernel/feature/selinux_hide.c",
                    source_form=name, behavior=behavior,
                    original_sha256=hashlib.sha256(original).hexdigest(),
                    integrated_sha256=hashlib.sha256(integrated).hexdigest()))
                git.assert_called_once_with(["git", "-C", str(kernel / "KernelSU-Next"), "show",
                                             "a" * 40 + ":kernel/feature/selinux_hide.c"])
                source.write_bytes(integrated + b"/* tampered */\n")
                with self.assertRaisesRegex(SystemExit, "integrated source identity mismatch"):
                    eval(expression, namespace)
                source.write_bytes(integrated)
                git.return_value = original + b"/* unknown identity */\n"
                with self.assertRaisesRegex(RuntimeError, "linkage source is unknown"):
                    eval(expression, namespace)
        self.assertNotIn("STATIC_PATCH", build)
        self.assertNotIn("PROV_KERNELSU_PATCH", build)

    def test_unknown_partial_and_ambiguous_linkage_rejected_without_writes(self):
        original = self.fixture("conditional")
        mutations = [
            original.replace("#define SUSFS_EXPORT\n", "#define SUSFS_EXPORT static\n"),
            original.replace("#define SUSFS_EXPORT static", "#define SUSFS_EXPORT"),
            original.replace("#ifdef CONFIG_KSU_SUSFS", "#ifndef CONFIG_KSU_SUSFS", 1),
            original.replace("SUSFS_EXPORT int", "static int", 1),
            original.replace("u32 def_sid", "u64 def_sid", 1),
            original.replace("__nocfi ", "", 1),
            original.replace("#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 6, 0)", "#if 1", 1),
            original.replace("#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 6, 0)\n/*", "#if 1\n/*", 1),
            original + "\n#define SUSFS_EXPORT static\n",
            "",
        ]
        # Remove or duplicate each declaration and definition header separately.
        for match in re.finditer(r"(?m)^SUSFS_EXPORT [^\n]+\n[^\n]+\n", original):
            mutations += [original[:match.start()] + original[match.end():],
                          original[:match.start()] + match.group() + original[match.start():]]
        for changed in mutations:
            with self.subTest(index=mutations.index(changed)):
                self.assertNotEqual(changed, original)
                path = self.write(changed)
                with self.assertRaisesRegex(tool.CompatibilityError, "linkage"):
                    tool.rewrite(path, linkage=True)
                self.assertEqual(path.read_text(), changed)

    def test_rewritten_conditional_production_linkage_adapts_and_is_idempotent(self):
        build = (ROOT / "build-gki-6.6.sh").read_text()
        command = ('python3 "$REPO_ROOT/tools/selinux_hide_compat.py" --linkage \\\n'
                   '  "$KERNEL_DIR/KernelSU-Next/kernel/feature/selinux_hide.c"')
        self.assertEqual(build.count(command), 1)
        kernel = WORK / "android15"
        path = kernel / "KernelSU-Next/kernel/feature/selinux_hide.c"
        path.parent.mkdir(parents=True)
        original = self.fixture("conditional-rewritten")
        path.write_text(original)
        path.chmod(0o640)
        for form in ("conditional-eightarg", "conditional-sixarg", "conditional-sixarg"):
            result = subprocess.run(
                ["bash", "-euc", command],
                env=dict(os.environ, REPO_ROOT=str(ROOT), KERNEL_DIR=str(kernel)),
                capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), form)
            self.assertEqual(path.read_text(), tool._adapt_context_sid(original))
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_rewritten_source_tamper_partial_and_mixed_rejected(self):
        original = self.fixture("conditional-rewritten")
        mutations = [
            original + "/* changed */\n",
            original.replace("#define SUSFS_EXPORT\n", "#define SUSFS_EXPORT static\n", 1),
            original.replace("#define SUSFS_EXPORT static", "#define SUSFS_EXPORT", 1),
            original.replace("#ifdef CONFIG_KSU_SUSFS", "#ifndef CONFIG_KSU_SUSFS", 1),
            original.replace(", u32 *orig_sid_p, int *orig_rc_p", "", 1),
            original.replace("__nocfi ", "", 1),
            original.replace("KERNEL_VERSION(6, 18, 0)", "KERNEL_VERSION(6, 6, 0)", 1),
            original.replace("if (security_dump_masked_av_fn)", "if (&security_dump_masked_av_fn != NULL)", 1),
            original[:len(original) // 2],
            original + self.fixture("conditional"),
        ]
        for match in re.finditer(r"(?m)^SUSFS_EXPORT [^\n]+\n[^\n]+\n", original):
            mutations += [original[:match.start()] + original[match.end():],
                          original[:match.start()] + match.group() + original[match.start():]]
        for index, changed in enumerate(mutations):
            with self.subTest(index=index):
                self.assertNotEqual(original, changed)
                path = self.write(changed)
                with self.assertRaisesRegex(tool.CompatibilityError, "linkage"):
                    tool.rewrite(path, linkage=True)
                self.assertEqual(path.read_text(), changed)

    def test_upstream_fixed_android15_production_sequence(self):
        build = (ROOT / "build-gki-6.6.sh").read_text()
        kernel = WORK / "upstream-android15"
        path = kernel / "KernelSU-Next/kernel/feature/selinux_hide.c"
        path.parent.mkdir(parents=True)
        original = (self.FIXTURES / "upstream-fixed.c").read_bytes()
        path.write_bytes(original)
        for linkage in (True, True, False, False):
            command = ('python3 "$REPO_ROOT/tools/selinux_hide_compat.py"' +
                       (' --linkage' if linkage else '') + ' \\\n' +
                       '  "$KERNEL_DIR/KernelSU-Next/kernel/feature/selinux_hide.c"')
            self.assertEqual(build.count(command), 1)
            result = subprocess.run(
                ["bash", "-euc", command],
                env=dict(os.environ, REPO_ROOT=str(ROOT), KERNEL_DIR=str(kernel)),
                capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "upstream-fixed" if linkage else "pointer")
            expected = original
            if not linkage:
                for name in tool.NAMES:
                    expected = expected.replace(f"if ({name})".encode(), f"if ({name} != NULL)".encode())
            self.assertEqual(path.read_bytes(), expected)

    def test_upstream_fixed_malformed_rejected_without_writes(self):
        original = self.fixture("upstream-fixed")
        mutations = []
        for before, after in (
            ("u32 def_sid", "u64 def_sid"),
            ("gfp_flags, NULL, NULL);", "gfp_flags, NULL, (int *)1);"),
            ("#ifdef CONFIG_KSU_SUSFS", "#ifndef CONFIG_KSU_SUSFS"),
            ("#ifndef CONFIG_KSU_SUSFS", "#ifdef CONFIG_KSU_SUSFS"),
            ("LINUX_VERSION_CODE >= KERNEL_VERSION(6, 6, 0)", "1"),
            ("LINUX_VERSION_CODE < KERNEL_VERSION(6, 6, 0)", "0"),
            ("struct selinux_state fake_state;", ""),
            ("fake_state.initialized = true;", "fake_state.initialized = false;"),
            ("fake_state.policy = backup_sepolicy;", "fake_state.policy = NULL;"),
            ("__nocfi ", ""),
        ):
            self.assertIn(before, original)
            mutations.append(original.replace(before, after))
        for match in re.finditer(r"(?m)^(?:SUSFS_EXPORT|static) int (?:__)?security_context_to_sid_with_policy[^\n]+\n[^\n]+\n", original):
            mutations.extend((original[:match.start()] + original[match.end():],
                              original[:match.start()] + match.group() + original[match.start():]))
        mutations.extend((original[:len(original)//2], original + self.fixture("conditional-rewritten")))
        for index, changed in enumerate(mutations):
            with self.subTest(index=index):
                self.assertNotEqual(changed, original)
                path = self.write(changed)
                with self.assertRaisesRegex(tool.CompatibilityError, "linkage"):
                    tool.rewrite(path, linkage=True)
                self.assertEqual(path.read_text(), changed)

    def test_rewritten_exact_body_call_and_guard_preservation(self):
        raw = self.fixture("conditional-rewritten")
        _, generated = tool._linkage_text(raw)
        self.assertEqual(hashlib.sha256(generated.encode()).hexdigest(),
                         "389700f0870736d7e18e2773e272a9faa4244b094d9c63dbec02a1e5fd08c9ee")
        self.assertEqual(generated.count(tool._SIXARG_WRAPPER), 1)
        restored = generated.replace(tool._SIXARG_WRAPPER, "")
        self.assertEqual(restored.count("static int " + tool._PRIVATE_CONTEXT_SID), 2)
        restored = restored.replace("static int " + tool._PRIVATE_CONTEXT_SID,
                                    "SUSFS_EXPORT int " + tool._PRIVATE_CONTEXT_SID)
        restored = restored.replace(tool._PRIVATE_CONTEXT_SID, tool._CONTEXT_SID)
        # Whole-file equality proves every upstream body, argument and guard is
        # byte-preserved apart from the two linkage/name headers and call names.
        self.assertEqual(restored.encode(), raw.encode())
        for changed in (
            generated + "/* tampered */\n",
            generated.replace(tool._SIXARG_WRAPPER, ""),
            generated.replace("NULL, NULL);", "NULL, (int *)1);", 1),
            generated.replace(tool._PRIVATE_CONTEXT_SID, tool._CONTEXT_SID, 1),
            generated.replace("static int " + tool._PRIVATE_CONTEXT_SID,
                              "SUSFS_EXPORT int " + tool._PRIVATE_CONTEXT_SID, 1),
            raw + "\nstatic int " + tool._PRIVATE_CONTEXT_SID + ";\n",
        ):
            path = self.write(changed)
            with self.assertRaisesRegex(tool.CompatibilityError, "linkage"):
                tool.rewrite(path, linkage=True)
            self.assertEqual(path.read_text(), changed)

    def test_separate_translation_unit_sixarg_and_internal_eightarg_abi(self):
        # This is a real userspace C compile/link/run of extracted adapter code
        # with a recording stub, NOT a kernel compilation or runtime proof.
        self.check_abi(upstream=False)

    def test_upstream_fixed_510_66_susfs_abi(self):
        self.check_abi(upstream=True)

    def check_abi(self, *, upstream):
        _, generated = tool._linkage_text(self.fixture("upstream-fixed" if upstream else "conditional-rewritten"))
        name = tool._CONTEXT_SID if upstream else tool._PRIVATE_CONTEXT_SID
        headers = re.findall(r"static int " + name + r"\([^;{]+\)", generated)
        if not upstream:
            self.assertEqual(len(headers), 2)
        calls = re.findall(r"(?<!int )\b" + name + r"\([^;{}]+\);", generated)
        # Includes the wrapper's forwarding call plus the four original calls.
        self.assertEqual(len(calls), 4 if upstream else 5)
        internal = [call for call in calls if "backup_sepolicy" in call]
        self.assertEqual(len(internal), 4)
        checks = []
        for call, context, length, sid, orig_sid, orig_rc in zip(
                internal, ("buf", "scon", "tcon", "value"),
                ("size", "sconlen", "tconlen", "size"),
                ("&sid", "&ssid", "&tsid", "&tmp_sid"),
                ("NULL", "NULL", "NULL", "&sid"),
                ("NULL", "NULL", "NULL", "&error")):
            checks.append(f"assert({call[:-1]} == stub_return);")
            checks.append(f"assert(recorded.policy == backup_sepolicy && recorded.context == {context});")
            checks.append(f"assert(recorded.length == {length} && recorded.sid == {sid} && *({sid}) == 101);")
            checks.append("assert(recorded.def_sid == SECSID_NULL && recorded.flags == GFP_KERNEL);")
            checks.append(f"assert(recorded.orig_sid == {orig_sid} && recorded.orig_rc == {orig_rc});")
        checks.append("assert(sid == 202 && error == -303);")
        source = (self.FIXTURES / "abi-implementation.c.in").read_text()
        if upstream:
            # Extract the actual upstream guards, declarations and wrapper; only
            # the implementation body is replaced by the recording stub.
            exports = generated.split("#ifdef CONFIG_KSU_SUSFS\n", 1)[1].split("\n\n", 1)[0]
            declarations = generated.split("#if defined(CONFIG_KSU_SUSFS)", 1)[1].split("SUSFS_EXPORT int security_sid", 1)[0]
            definition = generated.rsplit("#if defined(CONFIG_KSU_SUSFS)", 1)[1].split("\n{\n    struct selinux_policy *orig_policy;", 1)[0]
            values = {"PROTOTYPE": "#ifdef CONFIG_KSU_SUSFS\n" + exports + "\n#if defined(CONFIG_KSU_SUSFS)" + declarations,
                      "WRAPPER": "", "DEFINITION": "#if defined(CONFIG_KSU_SUSFS)" + definition,
                      "CALLS": "\n".join(checks)}
            source = source.replace("    struct selinux_policy policy;", "#ifndef CONFIG_KSU_SUSFS\n    struct selinux_policy policy;")
            source = source.replace("@CALLS@", "@CALLS@\n#endif")
        else:
            values = {"PROTOTYPE": headers[0] + ";", "WRAPPER": tool._SIXARG_WRAPPER,
                      "DEFINITION": headers[1], "CALLS": "\n".join(checks)}
        for marker, value in values.items():
            source = source.replace("@" + marker + "@", value)
        implementation = WORK / "abi-implementation.c"
        implementation.write_text(source)
        for version, susfs in ((version, susfs) for version in ((5, 10), (6, 6)) for susfs in (False, True)):
            with self.subTest(upstream=upstream, version=version, susfs=susfs):
                flags = ["-DCONFIG_KSU_SUSFS"] if susfs else []
                flags += [f"-DLINUX_VERSION_CODE={version[0] * 65536 + version[1] * 256}"]
                objects = []
                for index, unit in enumerate((implementation, self.FIXTURES / "abi-caller.c")):
                    obj = WORK / f"abi-{susfs}-{index}.o"
                    result = subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                                             *flags, "-I", str(self.FIXTURES), "-c", str(unit), "-o", str(obj)],
                                            capture_output=True, text=True, timeout=20)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    objects.append(str(obj))
                symbols = subprocess.check_output(["nm", "-g", objects[0]], text=True, timeout=10)
                self.assertNotIn("__security_context_to_sid_with_policy" if upstream else name, symbols)
                self.assertEqual(tool._CONTEXT_SID in symbols, susfs)
                binary = WORK / f"abi-{susfs}"
                result = subprocess.run(["cc", *objects, "-o", str(binary)],
                                        capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                subprocess.run([str(binary)], check=True, timeout=10)

    def test_linkage_symlink_rejected(self):
        path = self.write(self.fixture("conditional"))
        link = WORK / "linkage-link.c"
        link.symlink_to(path.name)
        with self.assertRaisesRegex(tool.CompatibilityError, "non-symlink"):
            tool.rewrite(link, linkage=True)
        self.assertEqual(path.read_text(), self.fixture("conditional"))

    def test_post_linkage_pointer_rewrite_has_only_two_expected_changes(self):
        for name in ("legacy", "conditional", "conditional-rewritten", "upstream-fixed"):
            with self.subTest(name=name):
                path = self.write(self.fixture(name))
                tool.rewrite(path, linkage=True)
                before = path.read_text()
                expected = before
                for symbol in tool.NAMES:
                    self.assertEqual(before.count(f"if ({symbol})"), 1)
                    self.assertIn(f"if (!{symbol})", before)
                    expected = expected.replace(f"if ({symbol})", f"if ({symbol} != NULL)")
                self.assertIn("context_struct_compute_av(", before)
                self.assertEqual(tool.rewrite(path), "pointer")
                self.assertEqual(path.read_text(), expected)
                self.assertEqual(tool.rewrite(path), "pointer")
                self.assertEqual(path.read_text(), expected)


if __name__ == "__main__":
    unittest.main()
