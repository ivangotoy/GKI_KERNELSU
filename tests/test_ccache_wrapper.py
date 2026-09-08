import shlex
import json
import re
#!/usr/bin/env python3
import os
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WRAPPER = ROOT / "tools" / "ccache-clang-wrapper.sh"
WORK = pathlib.Path(os.environ.get("TMPDIR", ROOT / "tests")) / f"ccache-wrapper-test-{os.getpid()}"


class CcacheClangWrapperTests(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(WORK, ignore_errors=True)
        WORK.mkdir(parents=True)
        self.log = WORK / "calls.log"
        self.real = WORK / "real-clang"
        self.ccache = WORK / "ccache"
        self.real.write_text("#!/usr/bin/env bash\nprintf 'real:%s\\n' \"$*\" >> \"$CALL_LOG\"\n")
        self.ccache.write_text("#!/usr/bin/env bash\nprintf 'ccache:%s\\n' \"$*\" >> \"$CALL_LOG\"\nexec \"$@\"\n")
        self.real.chmod(0o700)
        self.ccache.chmod(0o700)
        self.env = {
            **os.environ,
            "CALL_LOG": str(self.log),
            "GKI_REAL_COMPILER": str(self.real),
            "GKI_CCACHE_BINARY": str(self.ccache),
        }

    def tearDown(self):
        shutil.rmtree(WORK, ignore_errors=True)

    def test_compile_uses_ccache_but_link_executes_real_compiler_directly(self):
        subprocess.run(["/usr/bin/bash", str(WRAPPER), "-O2", "-c", "input.c", "-o", "input.o"], check=True, env=self.env)
        subprocess.run(["/usr/bin/bash", str(WRAPPER), "input.o", "-o", "vmlinux"], check=True, env=self.env)
        lines = self.log.read_text().splitlines()
        self.assertEqual(lines[0], f"ccache:{self.real} -O2 -c input.c -o input.o")
        self.assertEqual(lines[1], "real:-O2 -c input.c -o input.o")
        self.assertEqual(lines[2], "real:input.o -o vmlinux")
        self.assertEqual(sum(line.startswith("ccache:") for line in lines), 1)

    def test_compile_fails_closed_when_ccache_is_unavailable(self):
        env = {**self.env, "GKI_CCACHE_BINARY": str(WORK / "missing")}
        result = subprocess.run(["/usr/bin/bash", str(WRAPPER), "-c", "input.c"], env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ccache", result.stderr)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
