"""Offline tests of the pipeline tools; local Git repositories stand in for upstreams."""
import contextlib
import gzip
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import components  # noqa: E402
import forgejo_artifact_contract  # noqa: E402
import llvm_toolchain  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "init.defaultBranch=main",
       "-c", "protocol.file.allow=always"]


def scratch_root():
    """$TMPDIR when set, else the disk-backed $XDG_CACHE_HOME or ~/.cache; never tempfile's /tmp default."""
    root = pathlib.Path(os.environ.get("TMPDIR") or os.environ.get("XDG_CACHE_HOME") or pathlib.Path.home() / ".cache")
    root.mkdir(parents=True, exist_ok=True)
    return root


def git(*args, cwd=None):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name, text, message="c"):
    path = pathlib.Path(repo) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git("add", name, cwd=repo)
    git("commit", "-q", "-m", message, cwd=repo)
    return git("rev-parse", "HEAD", cwd=repo)


def shell_functions(script, *names):
    """The text of the named `name() {` ... `}` functions of a build script, to run them in isolation."""
    lines = (ROOT / script).read_text().splitlines()
    parts = []
    for name in names:
        start = lines.index(f"{name}() {{")
        parts.append("\n".join(lines[start:lines.index("}", start) + 1]))
    return "\n".join(parts) + "\n"


def stub(directory, name, body):
    path = pathlib.Path(directory) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)
    return path


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="gki-test-", dir=scratch_root()))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
                                           "GIT_ALLOW_PROTOCOL": "file"})
        env.start()
        self.addCleanup(env.stop)


class ScratchTests(unittest.TestCase):
    def test_scratch_stays_off_tmp_when_tmpdir_is_unset(self):
        home = pathlib.Path(tempfile.mkdtemp(prefix="gki-home-", dir=scratch_root()))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(home)])
        env = {k: v for k, v in os.environ.items() if k not in ("TMPDIR", "TEMP", "TMP", "XDG_CACHE_HOME")}
        probe = ("import sys; sys.path.insert(0, sys.argv[1]); import test_pipeline as t; s = t.Scratch('run'); "
                 "s.setUp(); print(s.tmp); s.doCleanups()")
        out = subprocess.run([sys.executable, "-c", probe, str(ROOT / "tests")], check=True, capture_output=True,
                             text=True, env={**env, "HOME": str(home)}).stdout.strip()
        self.assertTrue(out.startswith(str(home / ".cache") + "/"), out)


class ComponentsTests(Scratch):
    def upstream(self, name, branch="main"):
        repo = self.tmp / "up" / name
        repo.mkdir(parents=True)
        git("init", "-q", "-b", branch, cwd=repo)
        return repo, commit(repo, "f", name)

    def workspace(self, pins):
        ws = self.tmp / "ws"
        ws.mkdir()
        git("init", "-q", cwd=ws)
        (ws / "manifests").mkdir()
        for family in pins["families"]:
            (ws / "manifests" / f"{family}.xml").write_text("<manifest/>\n")
        (ws / "upstreams.json").write_text(json.dumps(pins, indent=2) + "\n")
        git("add", "-A", cwd=ws)
        git("commit", "-q", "-m", "base", cwd=ws)
        return ws

    def pins(self, repo, pin):
        return {"families": {"android12-5.10": {"kernel_version": "5.10.1", "components": {
            "BAKASU": {"url": f"file://{repo}", "ref": "refs/heads/main", "pin": pin}}}}}

    def test_fresh_passes_at_live_head_and_names_a_moved_component(self):
        repo, head = self.upstream("bakasu")
        ws = self.workspace(self.pins(repo, head))
        args = mock.Mock(workspace=ws, family=None, phase="pre_build")
        components.cmd_fresh(args)
        commit(repo, "f", "moved")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaisesRegex(components.ComponentError, "BAKASU"):
            components.cmd_fresh(args)
        self.assertIn("component=BAKASU", stderr.getvalue())

    def test_ls_remote_retries_a_git_call_that_timed_out(self):
        repo, head = self.upstream("bakasu")
        real, calls = components.run_git, []

        def stalls_once(*args, **kwargs):
            calls.append(args)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired(["git", *args], 600)
            return real(*args, **kwargs)
        with mock.patch.object(components, "run_git", stalls_once), mock.patch.object(components.time, "sleep"):
            self.assertEqual(components.ls_remote(f"file://{repo}", "refs/heads/main"), head)
        self.assertEqual(len(calls), 2)

    def test_kernel_version_retries_a_read_cut_short(self):
        """A gitiles body cut short raises IncompleteRead, an HTTPException that is not an OSError."""
        import base64
        import http.client
        calls = []

        class Cut(io.BytesIO):
            def read(self, *args):
                raise http.client.IncompleteRead(b"VkVS", 64)

        def serve(fails):
            def urlopen(url, timeout):
                calls.append(url)
                return Cut() if len(calls) <= fails else io.BytesIO(
                    base64.b64encode(b"VERSION = 5\nPATCHLEVEL = 10\nSUBLEVEL = 9\n"))
            return urlopen
        with mock.patch("urllib.request.urlopen", serve(1)), mock.patch.object(components.time, "sleep"):
            self.assertEqual(components.kernel_version("a" * 40), "5.10.9")
        self.assertEqual(len(calls), 2)
        calls.clear()
        with mock.patch("urllib.request.urlopen", serve(99)), mock.patch.object(components.time, "sleep"), \
                self.assertRaises(components.ComponentError):
            components.kernel_version("a" * 40)
        self.assertEqual(len(calls), components.TRIES)

    def test_env_rejects_malformed_pins(self):
        repo, head = self.upstream("bakasu")
        ws = self.workspace(self.pins(repo, "not-a-commit"))
        with self.assertRaises(components.ComponentError):
            components.cmd_env(mock.Mock(workspace=ws, family="android12-5.10"))

    def test_resolve_manifest_pins_projects_and_common(self):
        aosp = self.tmp / "aosp"
        build, build_head = self.upstream("../aosp/kernel/build", "build-branch")
        manifest = aosp / "kernel/manifest"
        manifest.mkdir(parents=True)
        git("init", "-q", cwd=manifest)
        manifest_head = commit(manifest, "default.xml", (
            '<manifest><remote name="aosp" fetch=".."/><default remote="aosp" revision="build-branch"/>'
            '<project name="kernel/build" path="build"/>'
            '<project name="kernel/common" path="common" revision="android12-5.10-lts"/></manifest>'))
        with mock.patch.object(components, "AOSP", f"file://{aosp}"):
            raw = components.resolve_manifest(manifest_head, "c" * 40, "android12-5.10-lts", self.tmp)
        projects = {p.get("name"): p.attrib for p in __import__("xml.etree.ElementTree").etree.ElementTree.fromstring(raw).iter("project")}
        self.assertEqual(projects["kernel/build"]["revision"], build_head)
        self.assertEqual(projects["kernel/common"]["revision"], "c" * 40)
        self.assertEqual(projects["kernel/common"]["upstream"], "android12-5.10-lts")
        with mock.patch.object(components, "AOSP", f"file://{aosp}"), \
                self.assertRaisesRegex(components.ComponentError, "kernel/common branch"):
            components.resolve_manifest(manifest_head, "c" * 40, "android15-6.6-lts", self.tmp)

    def test_candidate_record_and_promote_fast_forward_main(self):
        repo, old = self.upstream("bakasu")
        new = commit(repo, "f", "new")
        pins = self.pins(repo, old)
        for name, branch in (("COMMON", "android12-5.10-lts"), ("MANIFEST", "common-android12-5.10-lts")):
            upstream, head = self.upstream(name.lower(), branch)
            pins["families"]["android12-5.10"]["components"][name] = {
                "url": f"file://{upstream}", "ref": f"refs/heads/{branch}", "pin": head}
        ws = self.workspace(pins)
        server = self.tmp / "server.git"
        git("clone", "-q", "--bare", str(ws), str(server))
        base = git("rev-parse", "HEAD", cwd=ws)
        stage = self.tmp / "stage"
        with mock.patch.object(components, "ROOT", ws), mock.patch.object(components, "kernel_version", return_value="5.10.2"), \
                mock.patch.object(components, "resolve_manifest", return_value=b"<manifest/>\n"), \
                mock.patch.dict(os.environ, {"GITHUB_ENV": str(self.tmp / "env"), "FORGEJO_ENV": ""}):
            components.cmd_check(mock.Mock(stage=stage))
            self.assertIn("GKI_UPDATES=1", (self.tmp / "env").read_text())
            components.cmd_candidate(mock.Mock(stage=stage, expect_main=base))
        src = stage / "src"
        pins = json.loads((src / "upstreams.json").read_text())["families"]["android12-5.10"]
        self.assertEqual(pins["components"]["BAKASU"]["pin"], new)
        self.assertEqual(pins["kernel_version"], "5.10.2")
        record = self.tmp / "gki-a12-5.10.2.provenance.json"
        record.write_text(json.dumps({"family": "android12-5.10", "artifact": "gki-a12-5.10.2"}))
        components.cmd_record(mock.Mock(workspace=src, run="7", provenance=[record]))
        components.cmd_promote(mock.Mock(workspace=src, expect_main=base, repo_url=str(server)))
        self.assertEqual(git("rev-parse", "refs/heads/main", cwd=server), git("rev-parse", "HEAD", cwd=src))
        self.assertEqual(git("rev-parse", "HEAD~2", cwd=src), base)

    def test_one_kernel_run_keeps_the_other_family(self):
        repo, old = self.upstream("bakasu")
        new = commit(repo, "f", "new")
        pins = self.pins(repo, old)
        pins["families"]["android15-6.6"] = {"kernel_version": "6.6.1", "components": {
            "BAKASU": {"url": f"file://{repo}", "ref": "refs/heads/main", "pin": old}}}
        for family, version, lts in (("android12-5.10", "5.10", "android12-5.10-lts"), ("android15-6.6", "6.6", "android15-6.6-lts")):
            for name, branch in (("COMMON", lts), ("MANIFEST", "common-" + lts)):
                upstream, head = self.upstream(f"{family}-{name.lower()}", branch)
                pins["families"][family]["components"][name] = {
                    "url": f"file://{upstream}", "ref": f"refs/heads/{branch}", "pin": head}
        ws = self.workspace(pins)
        (ws / "last-build.json").write_text(json.dumps({"run": "5", "artifacts": {
            "android12-5.10": {"family": "android12-5.10", "artifact": "gki-a12-5.10.1"},
            "android15-6.6": {"family": "android15-6.6", "artifact": "gki-a15-6.6.0"}}}))
        git("add", "-A", cwd=ws)
        git("commit", "-q", "-m", "record", cwd=ws)
        base = git("rev-parse", "HEAD", cwd=ws)
        stage = self.tmp / "stage"
        with mock.patch.object(components, "ROOT", ws), mock.patch.object(components, "kernel_version", return_value="6.6.2"), \
                mock.patch.object(components, "resolve_manifest", return_value=b"<manifest/>\n"), \
                mock.patch.dict(os.environ, {"GITHUB_ENV": str(self.tmp / "env"), "FORGEJO_ENV": ""}):
            components.cmd_check(mock.Mock(stage=stage, kernels="6.6"))
            components.cmd_candidate(mock.Mock(stage=stage, expect_main=base))
        src = stage / "src"
        families = json.loads((src / "upstreams.json").read_text())["families"]
        self.assertEqual(families["android15-6.6"]["components"]["BAKASU"]["pin"], new)
        self.assertEqual(families["android12-5.10"]["components"]["BAKASU"]["pin"], old)
        self.assertEqual(families["android12-5.10"]["kernel_version"], "5.10.1")
        record = self.tmp / "gki-a15-6.6.2.provenance.json"
        record.write_text(json.dumps({"family": "android15-6.6", "artifact": "gki-a15-6.6.2"}))
        components.cmd_record(mock.Mock(workspace=src, run="9", provenance=[record]))
        build = json.loads((src / "last-build.json").read_text())
        self.assertEqual(build["artifacts"]["android15-6.6"]["run"], "9")
        self.assertEqual(build["artifacts"]["android12-5.10"], {"family": "android12-5.10", "artifact": "gki-a12-5.10.1", "run": "5"})
        self.assertIn("gki-a15-6.6.2", git("log", "-1", "--format=%s", cwd=src))
        self.assertNotIn("gki-a12", git("log", "-1", "--format=%s", cwd=src))

    def test_promote_refuses_when_main_moved(self):
        repo, head = self.upstream("bakasu")
        ws = self.workspace(self.pins(repo, head))
        base = git("rev-parse", "HEAD", cwd=ws)
        server = self.tmp / "server.git"
        git("clone", "-q", "--bare", str(ws), str(server))
        other = self.tmp / "other"
        git("clone", "-q", str(server), str(other))
        commit(other, "x", "concurrent")
        git("push", "-q", "origin", "HEAD:main", cwd=other)
        commit(ws, "y", "candidate")
        with self.assertRaisesRegex(components.ComponentError, "main moved"):
            components.cmd_promote(mock.Mock(workspace=ws, expect_main=base, repo_url=str(server)))

    def test_promote_verifies_a_push_that_succeeds_on_the_last_attempt(self):
        repo, head = self.upstream("bakasu")
        ws = self.workspace(self.pins(repo, head))
        base = git("rev-parse", "HEAD", cwd=ws)
        server = self.tmp / "server.git"
        git("clone", "-q", "--bare", str(ws), str(server))
        candidate = commit(ws, "y", "candidate")
        real, pushes = components.run_git, []

        def flaky(*args, **kwargs):
            if "push" in args:
                pushes.append(args)
                if len(pushes) < components.TRIES:
                    return subprocess.CompletedProcess(args, 1, "", "transient")
            return real(*args, **kwargs)
        with mock.patch.object(components, "run_git", flaky), mock.patch.object(components.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            components.cmd_promote(mock.Mock(workspace=ws, expect_main=base, repo_url=str(server)))
        self.assertEqual(len(pushes), components.TRIES)
        self.assertEqual(git("rev-parse", "refs/heads/main", cwd=server), candidate)

    def test_promote_keeps_the_token_out_of_git_argv(self):
        repo, head = self.upstream("bakasu")
        ws = self.workspace(self.pins(repo, head))
        base = git("rev-parse", "HEAD", cwd=ws)
        server = self.tmp / "server.git"
        git("clone", "-q", "--bare", str(ws), str(server))
        candidate = commit(ws, "y", "candidate")
        token = "made-up-token-0123456789"
        secrets = (token, __import__("base64").b64encode(f"x-access-token:{token}".encode()).decode())
        real, calls = subprocess.run, []

        def spy(command, *args, **kwargs):
            calls.append((command, kwargs.get("env") or {}))
            return real(command, *args, **kwargs)
        with mock.patch.dict(os.environ, {"TOKEN": token}), mock.patch.object(components.subprocess, "run", spy), \
                contextlib.redirect_stdout(io.StringIO()):
            components.cmd_promote(mock.Mock(workspace=ws, expect_main=base, repo_url=str(server)))
        self.assertEqual(git("rev-parse", "refs/heads/main", cwd=server), candidate)
        for command, env in calls:
            self.assertFalse([a for a in command if any(s in a for s in secrets)], command[:4])
            if "ls-remote" in command or "push" in command:
                self.assertIn(f"Authorization: basic {secrets[1]}", env.values())

    def test_promote_verifies_a_push_whose_client_timed_out(self):
        """A push can land on the server while the client stalls; ls-remote must still get to verify it."""
        repo, head = self.upstream("bakasu")
        ws = self.workspace(self.pins(repo, head))
        base = git("rev-parse", "HEAD", cwd=ws)
        server = self.tmp / "server.git"
        git("clone", "-q", "--bare", str(ws), str(server))
        candidate = commit(ws, "y", "candidate")
        real, stalled = components.run_git, []

        def stalls_after_push(*args, **kwargs):
            result = real(*args, **kwargs)
            if "push" in args and not stalled:
                stalled.append(args)
                raise subprocess.TimeoutExpired(["git", *args], 600)
            return result
        with mock.patch.object(components, "run_git", stalls_after_push), mock.patch.object(components.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            components.cmd_promote(mock.Mock(workspace=ws, expect_main=base, repo_url=str(server)))
        self.assertEqual(len(stalled), 1)
        self.assertEqual(git("rev-parse", "refs/heads/main", cwd=server), candidate)


class BakaSUIdentityTests(Scratch):
    def test_kbuild_identity_is_frozen_from_history_and_tag(self):
        repo = self.tmp / "baka"
        repo.mkdir()
        git("init", "-q", cwd=repo)
        commit(repo, "README", "a")
        git("tag", "v1.2.3", cwd=repo)
        kbuild = ("x\n$(error You should use $(REPO_NAME) as a git submodule instead of copying code directly)\n"
                  "$(shell cd $(KSU_SRC); [ -f ../.git/shallow ] && $(GIT_BIN) fetch --unshallow)\n"
                  "KSU_LOCAL_VERSION := $(shell git rev-list --count HEAD)\n"
                  "# call subst to process placeholders\ny\n")
        commit(repo, "kernel/Kbuild", kbuild)
        head = commit(repo, "kernel/tools/susfs_compat.mk", "keep\n")
        out = subprocess.run([sys.executable, str(ROOT / "tools/bakasu_identity.py"), str(repo)],
                             check=True, capture_output=True, text=True).stdout
        self.assertEqual(out.split(), ["KERNELSU_VERSION=30703", "KERNELSU_TAG=v1.2.3", "KERNELSU_COMMIT_COUNT=3"])
        text = (repo / "kernel/Kbuild").read_text()
        self.assertIn(f"KSU_COMMIT_SHA := {head[:8]}\n", text)
        self.assertIn("$(warning You should use", text)
        self.assertNotIn("rev-list", text)
        (repo / "kernel/Kbuild").write_text("no anchors\n")
        failed = subprocess.run([sys.executable, str(ROOT / "tools/bakasu_identity.py"), str(repo)],
                                capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("anchors changed", failed.stderr)

    def bakasu(self, tag):
        repo = self.tmp / "kernel/BakaSU"
        repo.mkdir(parents=True)
        git("init", "-q", cwd=repo)
        git("tag", tag, commit(repo, "README", "a"), cwd=repo)
        commit(repo, "kernel/Kbuild", "$(error You should use $(REPO_NAME) as a git submodule instead of copying code "
               "directly)\n$(shell cd $(KSU_SRC); [ -f ../.git/shallow ] && $(GIT_BIN) fetch --unshallow)\n"
               "# call subst to process placeholders\n")
        commit(repo, "kernel/tools/susfs_compat.mk", "keep\n")
        return repo

    def consume(self, script):
        """Run the line of a build script that turns the tool output into shell variables."""
        line = next(line for line in (ROOT / script).read_text().splitlines() if "bakasu_identity.py" in line)
        return subprocess.run(["bash", "-Eeuo", "pipefail", "-c", line.strip() + '\necho "tag=${KERNELSU_TAG-}"'],
                              cwd=self.tmp, capture_output=True, text=True,
                              env={**os.environ, "WORKSPACE": str(ROOT), "REPO_ROOT": str(ROOT),
                                   "KERNEL_DIR": str(self.tmp / "kernel")})

    def test_a_tag_that_is_not_a_plain_version_never_reaches_eval(self):
        repo = self.bakasu("v1$(touch${IFS}pwned)")
        failed = subprocess.run([sys.executable, str(ROOT / "tools/bakasu_identity.py"), str(repo)],
                                capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("tag", failed.stderr)
        self.assertEqual(failed.stdout, "")
        for script in ("build-gki.sh", "build-gki-6.6.sh"):
            self.consume(script)
            self.assertFalse((self.tmp / "pwned").exists(), script)

    def test_build_scripts_stop_when_the_identity_tool_fails(self):
        self.bakasu("v1.2.3")
        for script in ("build-gki.sh", "build-gki-6.6.sh"):
            with self.subTest(script=script):
                git("checkout", "-q", "--", ".", cwd=self.tmp / "kernel/BakaSU")
                self.assertEqual(self.consume(script).stdout, "tag=v1.2.3\n")
                # The first run froze Kbuild, so its anchors are gone and the tool fails.
                result = self.consume(script)
                self.assertIn("anchors changed", result.stderr)
                self.assertNotIn("tag=", result.stdout)
                self.assertNotEqual(result.returncode, 0)


GOOD_CONFIG = {name: "y" for name in __import__("verify_image").REQUIRED_Y}
GOOD_CONFIG.update({"CONFIG_DEFAULT_TCP_CONG": '"cubic"', "CONFIG_LOCALVERSION": '"-4k"'})
DM = b"".join(b"\0003" + m + b"\0" for m in __import__("verify_image").DYNAMIC_MANAGER_MARKERS)
FORK = b"\0" + __import__("verify_image").FORK_MANAGER_HASH + b"\0"


def image(config, banner="6.6.1-android15-Wild (b@h) (ClangBuiltLinux clang version 18.1.8 (x)) #1 SMP PREEMPT",
          extra=b"v4.2.0-rc3-12345678\0SUSFS_BUILD_IDENTITY=v2.4.0\0" + DM + FORK):
    text = "".join(f"CONFIG_{k[7:]}={v}\n" if v != "n" else f"# {k} is not set\n" for k, v in config.items())
    return b"\0" * 64 + b"IKCFG_ST" + gzip.compress(text.encode()) + b"IKCFG_ED" + \
        b"Linux version " + banner.encode() + b"\0" + extra


class VerifyImageTests(Scratch):
    def run_verify(self, raw, **overrides):
        path = self.tmp / "Image"
        path.write_bytes(raw)
        args = {"--family": "android15-6.6", "--image": str(path), "--kernel-release": "6.6.1-android15-Wild",
                "--clang-version": "ClangBuiltLinux clang version 18.1.8", "--kernelsu-full-version": "v4.2.0-rc3-12345678",
                "--susfs-version": "v2.4.0", "--output": str(self.tmp / "inv.json")}
        args.update(overrides)
        return subprocess.run([sys.executable, str(ROOT / "tools/verify_image.py"),
                               *[item for pair in args.items() for item in pair]], capture_output=True, text=True)

    def test_accepts_policy_image_and_records_inventory(self):
        result = self.run_verify(image(GOOD_CONFIG))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads((self.tmp / "inv.json").read_text())["kernel_release"], "6.6.1-android15-Wild")

    def test_rejects_policy_violations(self):
        for change in ({"CONFIG_LTO_CLANG_THIN": "y"}, {"CONFIG_CGROUP_PIDS": "y"}, {"CONFIG_KSU": "n"},
                       {"CONFIG_CFS_BANDWIDTH": "y"}, {"CONFIG_NF_TABLES_BRIDGE": "y"}):
            with self.subTest(change=change):
                result = self.run_verify(image({**GOOD_CONFIG, **change}))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(next(iter(change)), result.stderr)

    def test_rejects_usb_and_iso_options_that_are_not_built_in(self):
        """USB serial, the USB drive gadget and ISO images are built in; CDROM would change struct gendisk."""
        for change in ({"CONFIG_USB_SERIAL_CP210X": "m"}, {"CONFIG_USB_ACM": "m"}, {"CONFIG_USB_SERIAL_CH341": "n"},
                       {"CONFIG_USB_CONFIGFS_MASS_STORAGE": "n"}, {"CONFIG_UDF_FS": "n"}, {"CONFIG_CDROM": "y"}):
            with self.subTest(change=change):
                result = self.run_verify(image({**GOOD_CONFIG, **change}))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(next(iter(change)), result.stderr)

    def test_rejects_a_default_tcp_congestion_control_other_than_cubic(self):
        """bbr and bbr3 stay built in; a compiled config that makes either one the default must fail."""
        for change in ({"CONFIG_DEFAULT_BBR3": "y"}, {"CONFIG_DEFAULT_BBR": "y"}, {"CONFIG_DEFAULT_CUBIC": "n"},
                       {"CONFIG_DEFAULT_TCP_CONG": '"bbr"'}, {"CONFIG_DEFAULT_TCP_CONG": '"bbr3"'}):
            with self.subTest(change=change):
                result = self.run_verify(image({**GOOD_CONFIG, **change}))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(next(iter(change)), result.stderr)

    def test_rejects_wrong_compiler_release_and_missing_identities(self):
        self.assertIn("compiler", self.run_verify(image(GOOD_CONFIG), **{"--clang-version": "ClangBuiltLinux clang version 17"}).stderr)
        self.assertIn("release", self.run_verify(image(GOOD_CONFIG), **{"--kernel-release": "6.6.2-android15-Wild"}).stderr)
        self.assertIn("BakaSU", self.run_verify(image(GOOD_CONFIG, extra=b"SUSFS_BUILD_IDENTITY=v2.4.0\0")).stderr)
        self.assertIn("SUSFS", self.run_verify(image(GOOD_CONFIG, extra=b"v4.2.0-rc3-12345678\0" + DM)).stderr)

    def test_rejects_an_image_without_the_dynamic_manager(self):
        """A release once shipped without feature/dynamic_manager.o: the fork manager was not crowned."""
        ids = b"v4.2.0-rc3-12345678\0SUSFS_BUILD_IDENTITY=v2.4.0\0"
        for extra in (ids + b"SET_DYNAMIC_MANAGER\0do_dynamic_manager\0", ids + DM.split(b"\0\0")[0] + b"\0"):
            with self.subTest(extra=extra):
                result = self.run_verify(image(GOOD_CONFIG, extra=extra))
                self.assertEqual((result.returncode, result.stderr),
                                 (1, "ERROR: BakaSU dynamic manager code is absent from the Image\n"))

    def test_rejects_an_image_without_the_fork_manager_signature(self):
        """Without the built-in fork signature the manager is crowned only through ksud and the dynamic manager."""
        ids = b"v4.2.0-rc3-12345678\0SUSFS_BUILD_IDENTITY=v2.4.0\0" + DM
        for extra in (ids, ids + FORK[:-1] + b"0\0", ids + FORK[:40]):
            with self.subTest(extra=extra):
                result = self.run_verify(image(GOOD_CONFIG, extra=extra))
                self.assertEqual((result.returncode, result.stderr),
                                 (1, "ERROR: the fork manager signature is not a built-in manager signature in the Image\n"))


    BANNER_510 = "5.10.9-android12-Wild (b@h) (ClangBuiltLinux clang version 17.0.6 (x)) #1 SMP PREEMPT Tue Dec 1 10:12:34 UTC 2026"
    EPOCH = "1796119954"  # Tue Dec  1 10:12:34 UTC 2026

    def test_build_timestamp_matches_either_day_padding(self):
        for banner in (self.BANNER_510, self.BANNER_510.replace("Dec 1", "Dec  1")):
            with self.subTest(banner=banner):
                result = self.run_verify(image(GOOD_CONFIG, banner=banner), **{
                    "--family": "android12-5.10", "--kernel-release": "5.10.9-android12-Wild",
                    "--clang-version": "ClangBuiltLinux clang version 17.0.6", "--build-epoch": self.EPOCH})
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_build_timestamp_of_another_time_is_rejected(self):
        result = self.run_verify(image(GOOD_CONFIG, banner=self.BANNER_510), **{
            "--family": "android12-5.10", "--kernel-release": "5.10.9-android12-Wild",
            "--clang-version": "ClangBuiltLinux clang version 17.0.6", "--build-epoch": str(int(self.EPOCH) + 86400)})
        self.assertEqual((result.returncode, result.stderr), (1, "ERROR: kernel banner build timestamp mismatch\n"))

    def verify_510_outputs(self, epoch):
        """build-gki.sh verify_compiled_outputs with the real verify_image.py; earlier identity checks stubbed."""
        build = self.tmp / "build"
        build.mkdir(exist_ok=True)
        (build / "Image").write_bytes(image(GOOD_CONFIG, banner=self.BANNER_510))
        stubs = "".join(f"{name}() {{ :; }}\n" for name in (
            "require_file", "assert_component_identities", "assert_embedded_identity", "assert_full_lto_config",
            "normalize_compiled_config", "assert_config_oracle"))
        script = (shell_functions("build-gki.sh", "die", "verify_compiled_outputs") + stubs +
                  "extract_embedded_kernel_release() { echo 5.10.9-android12-Wild; }\nverify_compiled_outputs\n")
        return subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True, env={
            **os.environ, "WORKSPACE": str(ROOT), "BUILD_DIR": str(build), "NORMAL_IMAGE": str(build / "Image"),
            "NORMAL_CONFIG": str(build / "config"), "EXPECTED_KERNEL_RELEASE": "5.10.9-android12-Wild",
            "FAMILY": "android12-5.10", "TOOLCHAIN_CLANG_VERSION": "ClangBuiltLinux clang version 17.0.6",
            "KERNELSU_TAG": "v4.2.0-rc3", "KERNELSU_COMMIT": "12345678abcdef", "SUSFS_VERSION": "v2.4.0",
            "BBG_VERSION": "x", "SOURCE_DATE_EPOCH": epoch})

    def test_510_build_checks_the_banner_build_timestamp(self):
        result = self.verify_510_outputs(self.EPOCH)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.verify_510_outputs(str(int(self.EPOCH) + 60))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ERROR: kernel banner build timestamp mismatch", result.stderr)


class ProvenanceTests(Scratch):
    def test_record_carries_pins_image_and_zip_identity(self):
        ws = self.tmp / "ws"
        (ws / "manifests").mkdir(parents=True)
        (ws / "manifests/android15-6.6.xml").write_text("<manifest/>\n")
        (ws / "upstreams.json").write_text(json.dumps({"families": {"android15-6.6": {
            "kernel_version": "6.6.1", "components": {"SUSFS": {"url": "u", "ref": "r", "pin": "a" * 40}}}}}))
        (self.tmp / "inv.json").write_text('{"image": {"sha256": "x"}}')
        inner, outer, archive = self.tmp / "inner.json", self.tmp / "outer.json", self.tmp / "a.zip"
        tool = [sys.executable, str(ROOT / "tools/provenance.py")]
        subprocess.run([*tool, "image", "--family", "android15-6.6", "--artifact", "gki-a15-6.6.1", "--workspace", str(ws),
                        "--inventory", str(self.tmp / "inv.json"), "--repository-commit", "b" * 40,
                        "--field", "lto=full", "--output", str(inner)], check=True)
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Image", b"k")
        subprocess.run([*tool, "package", "--record", str(inner), "--zip", str(archive), "--output", str(outer)], check=True)
        record = json.loads(outer.read_text())
        self.assertEqual(record["components"]["susfs"]["pin"], "a" * 40)
        self.assertEqual(record["build"], {"lto": "full"})
        self.assertEqual(record["flash_zip"]["sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())


class ArtifactTests(Scratch):
    def flashable(self, names):
        path = self.tmp / "gki.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in names:
                info = zipfile.ZipInfo(name)
                info.external_attr = (0o100755 if name.endswith(("anykernel.sh", "update-binary")) or name.startswith("tools/")
                                      else 0o100644) << 16
                archive.writestr(info, b"data")
        return path

    def test_stage_accepts_one_image_and_rejects_broken_archives(self):
        good = ["Image", "anykernel.sh", "META-INF/com/google/android/update-binary", "tools/ak3-core.sh"]
        forgejo_artifact_contract.stage(self.flashable(good), self.tmp / "out")
        self.assertEqual((self.tmp / "out/Image").read_bytes(), b"data")
        with self.assertRaises(forgejo_artifact_contract.ContractError):
            forgejo_artifact_contract.stage(self.flashable(good[1:]), self.tmp / "out2")

    LAYOUT = ["Image", "anykernel.sh", "META-INF/com/google/android/update-binary", "tools/ak3-core.sh",
              "gki-provenance.json"]

    def downloaded(self, config=None, provenance=None, extra=(), record_changes=None):
        """A Forgejo-downloaded artifact (every mode 0644) and the build record it was built for."""
        config = config if config is not None else b'CONFIG_KSU=y\nCONFIG_DEFAULT_TCP_CONG="cubic"\n'
        kernel = b"\0" * 16 + b"IKCFG_ST" + gzip.compress(config) + b"IKCFG_ED" + b"Linux version 5.10.9\0"
        entry = {"artifact": "gki-a12-5.10.9", "family": "android12-5.10", "kernel_version": "5.10.9",
                 "components": {"bakasu": {"pin": "1" * 40}},
                 "verified_image": {"image": {"sha256": hashlib.sha256(kernel).hexdigest(), "size": len(kernel)},
                                    "config_sha256": hashlib.sha256(config).hexdigest()}}
        record = {"artifacts": {"android12-5.10": {**entry, "run": 7, "flash_zip": {
            "inventory": sorted(self.LAYOUT + list(extra)), "sha256": "0" * 64}}}}
        for key, value in (record_changes or {}).items():
            record["artifacts"]["android12-5.10"][key] = value
        path = self.tmp / "gki-a12-5.10.9.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in self.LAYOUT + list(extra):
                data = {"Image": kernel, "gki-provenance.json": json.dumps(provenance or entry).encode()}.get(name, b"x")
                info = zipfile.ZipInfo(name)
                info.external_attr = 0o100644 << 16
                archive.writestr(info, data)
        (self.tmp / "last-build.json").write_text(json.dumps(record))
        return subprocess.run([sys.executable, "-I", str(ROOT / "tools/forgejo_artifact_contract.py"), "check",
                               str(path), "--record", str(self.tmp / "last-build.json")], capture_output=True, text=True)

    def test_check_accepts_the_recorded_build(self):
        result = self.downloaded()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r"^gki-a12-5\.10\.9: matches the build record of run 7 \(Image sha256 [0-9a-f]{64}\)\n$")

    def test_check_rejects_a_record_of_another_image(self):
        result = self.downloaded(record_changes={"verified_image": {"image": {"sha256": "0" * 64, "size": 1},
                                                                   "config_sha256": "0" * 64}})
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: gki-provenance.json differs from the build record: ['verified_image']", result.stderr)

    def test_check_rejects_an_image_the_provenance_does_not_describe(self):
        entry = {"artifact": "gki-a12-5.10.9", "family": "android12-5.10"}
        result = self.downloaded(provenance=entry, record_changes={
            "verified_image": {"image": {"sha256": "0" * 64, "size": 1}, "config_sha256": "0" * 64}})
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: Image sha256 ", result.stderr)
        self.assertIn(" differs from the build record " + "0" * 64, result.stderr)

    def test_check_rejects_an_unrecorded_file(self):
        result = self.downloaded()
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.tmp / "gki-a12-5.10.9.zip", "a") as archive:
            archive.writestr("extra.bin", b"x")
        result = subprocess.run([sys.executable, "-I", str(ROOT / "tools/forgejo_artifact_contract.py"), "check",
                                 str(self.tmp / "gki-a12-5.10.9.zip"), "--record", str(self.tmp / "last-build.json")],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: artifact inventory differs from the build record: missing=[] extra=['extra.bin']",
                      result.stderr)

    def test_check_rejects_a_default_congestion_control_other_than_cubic(self):
        result = self.downloaded(config=b'CONFIG_KSU=y\nCONFIG_DEFAULT_TCP_CONG="bbr"\n')
        self.assertEqual(result.returncode, 1)
        self.assertIn('ERROR: embedded IKCONFIG does not set CONFIG_DEFAULT_TCP_CONG="cubic"', result.stderr)

    def test_check_rejects_an_artifact_of_another_build(self):
        result = self.downloaded(record_changes={"components": {"bakasu": {"pin": "2" * 40}}})
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: gki-provenance.json differs from the build record: ['components']", result.stderr)

    def test_check_names_a_record_without_an_inventory(self):
        result = self.downloaded(record_changes={"flash_zip": {}})
        self.assertEqual((result.returncode, result.stderr), (1, "ERROR: the build record has no field 'inventory'\n"))

    def test_check_names_an_unreadable_embedded_config(self):
        result = self.downloaded()
        with zipfile.ZipFile(self.tmp / "gki-a12-5.10.9.zip") as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        kernel = members["Image"]
        members["Image"] = kernel.replace(kernel[kernel.find(b"IKCFG_ST") + 8:kernel.find(b"IKCFG_ED")], b"\x1f\x8bjunk")
        record = json.loads((self.tmp / "last-build.json").read_text())
        record["artifacts"]["android12-5.10"]["verified_image"]["image"] = {
            "sha256": hashlib.sha256(members["Image"]).hexdigest(), "size": len(members["Image"])}
        provenance = json.loads(members["gki-provenance.json"])
        provenance["verified_image"] = record["artifacts"]["android12-5.10"]["verified_image"]
        members["gki-provenance.json"] = json.dumps(provenance).encode()
        (self.tmp / "last-build.json").write_text(json.dumps(record))
        with zipfile.ZipFile(self.tmp / "gki-a12-5.10.9.zip", "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        result = subprocess.run([sys.executable, "-I", str(ROOT / "tools/forgejo_artifact_contract.py"), "check",
                                 str(self.tmp / "gki-a12-5.10.9.zip"), "--record", str(self.tmp / "last-build.json")],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: embedded IKCONFIG cannot be read", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_check_rejects_a_family_without_a_record(self):
        entry = {"artifact": "gki-a15-6.6.9", "family": "android15-6.6"}
        result = self.downloaded(provenance=entry)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: no build record for this artifact", result.stderr)


@unittest.skipUnless((ROOT / ".forgejo/workflows/build.yml").is_file(), "no build workflow in this copy")
@unittest.skipUnless(__import__("importlib.util").util.find_spec("yaml"), "PyYAML is not installed")
class WorkflowTests(Scratch):
    def step(self, name):
        import yaml
        steps = yaml.safe_load((ROOT / ".forgejo/workflows/build.yml").read_text())["jobs"]["build"]["steps"]
        return next(step["run"] for step in steps if step["name"] == name)

    def verify_step(self, families, sha256=None):
        script = self.step("Verify the ZIPs")
        src, stage = self.tmp / "src", self.tmp / "stage"
        (stage / "out").mkdir(parents=True)
        src.mkdir()
        (src / "upstreams.json").write_text(json.dumps({"families": families}))
        good = ["Image", "anykernel.sh", "META-INF/com/google/android/update-binary", "tools/ak3-core.sh"]
        for family, entry in families.items():
            name = {"android12-5.10": "gki-a12-", "android15-6.6": "gki-a15-"}[family] + entry["kernel_version"]
            archive = stage / "out" / f"{name}.zip"
            with zipfile.ZipFile(archive, "w") as z:
                for member in good:
                    info = zipfile.ZipInfo(member)
                    info.external_attr = (0o100644 if member == "Image" else 0o100755) << 16
                    z.writestr(info, b"data")
            (stage / "out" / f"{name}.provenance.json").write_text(
                json.dumps({"flash_zip": {"sha256": sha256 or hashlib.sha256(archive.read_bytes()).hexdigest()}}))
        env_file = self.tmp / "github-env"
        env_file.write_text("")
        result = subprocess.run(["bash", "-e", "-c", script], cwd=ROOT, capture_output=True, text=True,
                                env={**os.environ, "STAGE": str(stage), "GKI_SRC": str(src),
                                     "GITHUB_ENV": str(env_file)})
        return result, env_file.read_text()

    def test_verify_step_stages_both_zips(self):
        result, env = self.verify_step({"android12-5.10": {"kernel_version": "5.10.9"},
                                        "android15-6.6": {"kernel_version": "6.6.9"}})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(env, "GKI_A12_ARTIFACT=gki-a12-5.10.9\nGKI_A15_ARTIFACT=gki-a15-6.6.9\n")
        self.assertEqual((self.tmp / "stage/artifact/gki-a15-6.6.9/Image").read_bytes(), b"data")

    def test_verify_step_fails_when_the_names_cannot_be_read(self):
        result, env = self.verify_step({"android12-5.10": {"kernel_version": "5.10.9"}})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(env, "")

    def test_verify_step_names_a_zip_that_differs_from_its_provenance(self):
        result, env = self.verify_step({"android12-5.10": {"kernel_version": "5.10.9"},
                                        "android15-6.6": {"kernel_version": "6.6.9"}}, sha256="0" * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ERROR: gki-a12-5.10.9.zip differs from its provenance record", result.stderr)
        self.assertEqual(env, "")

    def promote_token(self, secrets):
        """The promote step's TOKEN as the runner evaluates `${{ secrets.A || secrets.B }}`: first non-empty secret."""
        import yaml
        steps = yaml.safe_load((ROOT / ".forgejo/workflows/build.yml").read_text())["jobs"]["build"]["steps"]
        expression = next(s for s in steps if s["name"] == "Fast-forward main with the commit of record")["env"]["TOKEN"]
        match = re.fullmatch(r"\$\{\{ (secrets\.\w+(?: \|\| secrets\.\w+)*) \}\}", expression)
        self.assertIsNotNone(match, expression)
        names = [term.removeprefix("secrets.") for term in match.group(1).split(" || ")]
        return next((secrets[n] for n in names if secrets.get(n)), "")

    def test_promote_pushes_with_the_promote_token_when_it_is_set(self):
        self.assertEqual(self.promote_token({"FORGEJO_TOKEN": "auto", "GKI_PROMOTE_TOKEN": "user"}), "user")

    def test_promote_falls_back_to_the_automatic_token_without_the_promote_token(self):
        self.assertEqual(self.promote_token({"FORGEJO_TOKEN": "auto"}), "auto")
        self.assertEqual(self.promote_token({"FORGEJO_TOKEN": "auto", "GKI_PROMOTE_TOKEN": ""}), "auto")

    def token_check(self, token):
        """Run the promote-token check step against a local API that knows a push token and a read-only token."""
        import http.server
        import threading
        import yaml
        seen = []

        class Api(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                authorization = self.headers.get("Authorization")
                push = {"token push-secret": True, "token pull-secret": False}.get(authorization)
                body = json.dumps({"full_name": "o/r", "permissions": {"push": push, "pull": True}}
                                  if push is not None else {"full_name": "o/r"}).encode()
                self.send_response(401 if push is None and authorization != "token bare-secret" else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower() and k != "PROMOTE_TOKEN"}
        env["REPO_API"] = f"http://127.0.0.1:{server.server_port}/api/v1/repos/o/r"
        if token is not None:
            env["PROMOTE_TOKEN"] = token
        names = [s["name"] for s in yaml.safe_load((ROOT / ".forgejo/workflows/build.yml").read_text())["jobs"]["build"]["steps"]]
        self.assertIn("Check the promote token", names)
        result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", self.step("Check the promote token")],
                                capture_output=True, text=True, env=env)
        if token:
            self.assertNotIn(token, result.stdout + result.stderr)
        return result, seen

    def test_token_check_passes_without_the_promote_token(self):
        for token in (None, ""):
            with self.subTest(token=token):
                result, seen = self.token_check(token)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("GKI_PROMOTE_TOKEN is not set", result.stdout)
                self.assertEqual(seen, [])

    def test_token_check_passes_a_token_that_can_push(self):
        result, seen = self.token_check("push-secret")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("GKI_PROMOTE_TOKEN can push to this repository.", result.stdout)
        self.assertEqual(seen, [("/api/v1/repos/o/r", "token push-secret")])

    def test_token_check_fails_a_token_without_push(self):
        result, _ = self.token_check("pull-secret")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: GKI_PROMOTE_TOKEN has no push permission on this repository", result.stderr)

    def test_token_check_fails_an_answer_without_a_push_permission(self):
        result, _ = self.token_check("bare-secret")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: GKI_PROMOTE_TOKEN has no push permission on this repository", result.stderr)

    def decide(self, force, updates):
        """Run the Decide step as the runner does for a dispatch: GKI_UPDATES from Check upstreams, FORCE from the input."""
        env_file = self.tmp / f"env-{force}-{updates}"
        env_file.write_text("")
        result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", self.step("Decide")], capture_output=True,
                                text=True, env={**os.environ, "GITHUB_ENV": str(env_file), "GKI_UPDATES": updates,
                                                "FORCE": force})
        self.assertEqual(result.returncode, 0, result.stderr)
        return env_file.read_text()

    def test_decide_builds_only_when_a_pin_moved_or_force_is_set(self):
        import yaml
        steps = yaml.safe_load((ROOT / ".forgejo/workflows/build.yml").read_text())["jobs"]["build"]["steps"]
        self.assertEqual(next(s for s in steps if s["name"] == "Decide")["env"]["FORCE"], "${{ inputs.force }}")
        for force, updates, build in (("false", "0", ""), ("false", "1", "GKI_BUILD=1\n"),
                                      ("true", "0", "GKI_BUILD=1\n"), ("true", "1", "GKI_BUILD=1\n")):
            with self.subTest(force=force, updates=updates):
                self.assertEqual(self.decide(force, updates), build)

    def test_token_check_fails_a_token_the_server_refuses(self):
        result, _ = self.token_check("revoked-secret")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: GKI_PROMOTE_TOKEN cannot read the repository: 401", result.stderr)

    def test_token_check_runs_before_any_build_step(self):
        import yaml
        names = [s["name"] for s in yaml.safe_load((ROOT / ".forgejo/workflows/build.yml").read_text())["jobs"]["build"]["steps"]]
        self.assertLess(names.index("Check the promote token"), names.index("Decide"))

    def test_stage_step_names_a_stage_that_already_exists(self):
        stub(self.tmp / "bin", "findmnt", "echo ext4\n")
        stage = self.tmp / "stage"
        stage.mkdir()
        result = subprocess.run(["bash", "-e", "-c", self.step("Prepare disk-backed stage")], capture_output=True,
                                text=True, env={**os.environ, "STAGE": str(stage),
                                                "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"ERROR: stage already exists: {stage}", result.stderr)

    def summary_step(self, summary_env, stage=None, gki_src=None):
        script = self.step("Job summary").replace("${{ github.run_id }}", "7")
        env = {k: v for k, v in os.environ.items() if k not in ("FORGEJO_STEP_SUMMARY", "GITHUB_STEP_SUMMARY",
                                                                 "GKI_SRC")}
        env.update(summary_env, STAGE=str(stage or self.tmp / "no-stage"))
        if gki_src:
            env["GKI_SRC"] = str(gki_src)
        # The runner's default shell: bash -e with pipefail.
        return subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], cwd=ROOT, capture_output=True,
                              text=True, env=env)

    def test_summary_step_does_nothing_without_a_summary_file(self):
        result = self.summary_step({})
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_summary_step_writes_the_forgejo_summary_and_falls_back_to_the_github_name(self):
        for name in ("FORGEJO_STEP_SUMMARY", "GITHUB_STEP_SUMMARY"):
            with self.subTest(name=name):
                summary = self.tmp / f"{name}.md"
                result = self.summary_step({name: str(summary)})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("The upstream check did not finish.", summary.read_text())

    def test_summary_step_never_fails_the_run(self):
        result = self.summary_step({"FORGEJO_STEP_SUMMARY": str(self.tmp / "missing-dir/summary.md")})
        self.assertEqual(result.returncode, 0)
        self.assertIn("WARNING: the job summary could not be written", result.stdout)
        broken = self.tmp / "stage"
        broken.mkdir()
        (broken / "check.json").write_text("{not json")
        result = self.summary_step({"FORGEJO_STEP_SUMMARY": str(self.tmp / "summary.md")}, stage=broken)
        self.assertEqual(result.returncode, 0)
        self.assertIn("WARNING: the job summary could not be written", result.stdout)


class SummaryTests(Scratch):
    """components.py summary: the Markdown the workflow appends to the run page."""

    def summary(self, check=None, record=None):
        stage, src = self.tmp / "stage", self.tmp / "src"
        stage.mkdir()
        src.mkdir()
        if check is not None:
            (stage / "check.json").write_text(json.dumps(check))
        if record is not None:
            (src / "last-build.json").write_text(json.dumps(record))
        return subprocess.run([sys.executable, "-I", str(ROOT / "tools/components.py"), "summary", "--stage",
                               str(stage), "--run", "7", "--workspace", str(src)], capture_output=True, text=True)

    def test_pins_against_live_heads_and_the_kernels_built(self):
        pins = components.load()["families"]["android12-5.10"]["components"]
        tips = {name: item["pin"] for name, item in pins.items()}
        tips["BAKASU"] = "f" * 40
        entry = {"artifact": "gki-a12-5.10.9", "run": "7", "verified_image": {"image": {"sha256": "a" * 64}}}
        old = {"artifact": "gki-a15-6.6.9", "run": "6", "verified_image": {"image": {"sha256": "b" * 64}}}
        result = self.summary({"android12-5.10": tips},
                              {"run": "7", "artifacts": {"android12-5.10": entry, "android15-6.6": old}})
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertIn(f"| android12-5.10 | BAKASU | `{pins['BAKASU']['pin'][:12]}` | **`ffffffffffff` (new)** |", lines)
        self.assertIn(f"| android12-5.10 | COMMON | `{pins['COMMON']['pin'][:12]}` | current |", lines)
        self.assertIn(f"| android12-5.10 | gki-a12-5.10.9 | `{'a' * 64}` |", lines)
        self.assertNotIn("gki-a15-6.6.9", result.stdout)
        self.assertNotIn("android15-6.6 |", result.stdout)

    def test_a_run_that_built_nothing_says_so(self):
        result = self.summary(record={"run": "6", "artifacts": {"android12-5.10": {"run": "6"}}})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("The upstream check did not finish.", result.stdout)
        self.assertIn("No kernel was built and recorded in this run.", result.stdout)


class ManifestSourceTests(Scratch):
    """tools/verify_manifest_source.py: is a cached 6.6 repo source exactly the pinned manifest checkout?"""

    def source(self):
        """A source root with two pinned projects (one nested), a linkfile and a copyfile, and its manifest."""
        root = self.tmp / "src"
        commits = {}
        for rel, files in (("common", {"Makefile": "all:\n", "build.sh": "#!/bin/sh\n"}),
                           ("common/tools", {"tool.c": "int main;\n"}), ("build", {"setup.sh": "x\n"})):
            project = root / rel
            project.mkdir(parents=True, exist_ok=True)
            git("init", "-q", cwd=project)
            for name, text in files.items():
                (project / name).write_text(text)
                if name.endswith(".sh"):
                    (project / name).chmod(0o755)
                git("add", name, cwd=project)
            git("commit", "-q", "-m", "c", cwd=project)
            commits[rel] = git("rev-parse", "HEAD", cwd=project)
        (root / "common/.git/info/exclude").write_text("tools/\n")
        (root / "Makefile").symlink_to("common/Makefile")
        (root / "setup.sh").write_text("x\n")
        manifest = self.tmp / "manifest.xml"
        manifest.write_text(
            "<manifest>\n"
            f'  <project name="kernel/common" path="common" revision="{commits["common"]}">\n'
            '    <linkfile src="Makefile" dest="Makefile"/>\n  </project>\n'
            f'  <project name="kernel/tools" path="common/tools" revision="{commits["common/tools"]}"/>\n'
            f'  <project name="kernel/build" path="build" revision="{commits["build"]}">\n'
            '    <copyfile src="setup.sh" dest="setup.sh"/>\n  </project>\n</manifest>\n')
        return root, manifest

    def verify(self, root, manifest, count=3, *extra):
        return subprocess.run([sys.executable, "-I", str(ROOT / "tools/verify_manifest_source.py"), str(manifest),
                               str(root), str(count), *extra], capture_output=True, text=True)

    def test_the_pinned_checkout_passes(self):
        result = self.verify(*self.source())
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_a_changed_tracked_file_is_named(self):
        root, manifest = self.source()
        (root / "build/setup.sh").write_text("y\n")
        result = self.verify(root, manifest)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: tracked source bytes differ: build/setup.sh", result.stderr)

    def test_safety_only_accepts_changed_sources(self):
        root, manifest = self.source()
        (root / "build/setup.sh").write_text("y\n")
        (root / "stray.o").write_text("")
        self.assertEqual(self.verify(root, manifest, 3, "--safety-only").returncode, 0)

    def test_an_untracked_file_in_a_project_is_named(self):
        root, manifest = self.source()
        (root / "common/stray.o").write_text("")
        result = self.verify(root, manifest)
        self.assertEqual(result.returncode, 1)
        self.assertIn("working source file set differs: common: unexpected=['stray.o']", result.stderr)

    def test_a_file_outside_every_project_is_rejected(self):
        root, manifest = self.source()
        (root / "stray.o").write_text("")
        result = self.verify(root, manifest)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: unexpected source files outside manifest projects", result.stderr)

    def test_a_project_off_its_pin_is_rejected(self):
        root, manifest = self.source()
        commit(root / "build", "new.sh", "y\n")
        result = self.verify(root, manifest)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: resolved project checkout mismatch: build", result.stderr)

    def test_a_changed_copyfile_is_rejected(self):
        root, manifest = self.source()
        (root / "setup.sh").write_text("y\n")
        result = self.verify(root, manifest)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: repo copyfile differs: setup.sh", result.stderr)

    def test_git_metadata_outside_the_root_is_rejected_even_in_safety_mode(self):
        root, manifest = self.source()
        outside = self.tmp / "elsewhere.git"
        (root / "build/.git").rename(outside)
        (root / "build/.git").symlink_to(outside)
        result = self.verify(root, manifest, 3, "--safety-only")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: source or Git metadata escapes source root", result.stderr)

    def test_a_project_count_mismatch_is_rejected(self):
        result = self.verify(*self.source(), 4)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: manifest project count or paths mismatch", result.stderr)


class ResourceGuardTests(Scratch):
    """tools/resource_guard.py supervising real commands.

    The abort paths run supervise() in a separate interpreter (it makes its process a child subreaper) with
    os.kill replaced by a recorder: the guard's choice of pids and signals is checked, no signal is sent, and
    the short commands exit by themselves.
    """
    DRIVER = r"""
import json, os, signal, sys
sys.path.insert(0, sys.argv[1])
import resource_guard
kills = []
resource_guard.os.kill = lambda pid, sig: kills.append([pid, int(sig)])
resource_guard.POLL_SECONDS = 0.02
case, command = sys.argv[2], sys.argv[3:]
ok = {"MemAvailable": 64 << 20, "SwapTotal": 8 << 20, "SwapFree": 8 << 20}
calls = []
def telemetry():
    calls.append(1)
    if case == "low" or case == "pressure" and len(calls) > 3:
        return {**ok, "MemAvailable": 1 << 20}
    if case == "swap" and len(calls) > 3:
        return {**ok, "SwapFree": 1 << 20}
    if case == "broken" and len(calls) > 3:
        raise ValueError("missing memory telemetry")
    if case == "signal" and len(calls) > 3:
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
    return ok
report = resource_guard.supervise(command, timeout=0.3 if case == "timeout" else 30, telemetry=telemetry)
print(json.dumps({"report": report, "kills": kills}))
"""

    def guard(self, case, *command):
        result = subprocess.run([sys.executable, "-I", "-c", self.DRIVER, str(ROOT / "tools"), case, *command],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        for pid, sig in out["kills"]:
            self.assertGreater(pid, 0)
            self.assertIn(sig, (signal.SIGTERM, signal.SIGKILL))
        return out["report"], out["kills"]

    def test_the_command_exit_code_and_report_pass_through(self):
        import resource_guard
        if resource_guard.pressure(resource_guard.memory()):
            self.skipTest("the host is already below the guard's memory or swap floor")
        report_file = self.tmp / "report.json"
        result = subprocess.run([sys.executable, "-I", str(ROOT / "tools/resource_guard.py"), "--report",
                                 str(report_file), "--", "sh", "-c", "exit 3"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(result.stdout, "Resource guard: command completed\n")
        report = json.loads(report_file.read_text())
        self.assertEqual((report["aborted"], report["reason"], report["returncode"], report["unreaped_pids"]),
                         (False, None, 3, []))

    def test_low_memory_stops_the_command(self):
        report, kills = self.guard("pressure", "sleep", "0.5")
        self.assertEqual((report["aborted"], report["reason"], report["returncode"]),
                         (True, "MemAvailable below 3 GiB", 125))
        self.assertEqual(report["minimum_available_kib"], 1 << 20)
        self.assertEqual(kills[0][1], signal.SIGTERM)
        self.assertEqual(report["unreaped_pids"], [])

    def test_low_swap_stops_the_command(self):
        report, kills = self.guard("swap", "sleep", "0.5")
        self.assertEqual((report["reason"], report["returncode"]), ("SwapFree below 4 GiB", 125))
        self.assertTrue(kills)

    def test_broken_telemetry_stops_the_command(self):
        report, kills = self.guard("broken", "sleep", "0.5")
        self.assertEqual((report["reason"], report["returncode"]),
                         ("telemetry failure: missing memory telemetry", 125))
        self.assertTrue(kills)

    def test_a_timeout_stops_the_command(self):
        report, kills = self.guard("timeout", "sleep", "1")
        self.assertEqual((report["reason"], report["returncode"]), ("timeout", 125))
        self.assertEqual(kills[0][1], signal.SIGTERM)

    def test_a_termination_request_stops_the_command_with_its_signal_status(self):
        report, kills = self.guard("signal", "sleep", "0.5")
        self.assertEqual((report["reason"], report["returncode"]), (f"signal {int(signal.SIGTERM)}", 143))
        self.assertTrue(kills)

    def test_a_descendant_left_running_is_owned_and_stopped(self):
        report, kills = self.guard("leak", "sh", "-c", "sleep 0.5 & exit 0")
        self.assertEqual((report["reason"], report["returncode"]), ("command exited with live descendants", 125))
        self.assertEqual({sig for _, sig in kills}, {signal.SIGTERM})
        self.assertEqual(report["unreaped_pids"], [])

    def test_memory_already_low_never_starts_the_command(self):
        marker = self.tmp / "started"
        report, kills = self.guard("low", "touch", str(marker))
        self.assertEqual((report["reason"], report["returncode"], kills), ("MemAvailable below 3 GiB", 125, []))
        self.assertNotIn("unreaped_pids", report)
        self.assertFalse(marker.exists())


class ToolchainArchiveTests(Scratch):
    def test_missing_archive_is_refetched_and_checksum_verified(self):
        payload = b"archive bytes"
        archive = self.tmp / "llvm.tar.xz"

        def serve(url, timeout):
            return io.BytesIO(payload)
        expected = dict(llvm_toolchain.EXPECTED, asset_sha256=hashlib.sha256(payload).hexdigest())
        with mock.patch("urllib.request.urlopen", serve), mock.patch.object(llvm_toolchain, "EXPECTED", expected):
            llvm_toolchain.fetch_archive(archive)
        self.assertEqual(archive.read_bytes(), payload)
        archive.unlink()
        with mock.patch("urllib.request.urlopen", serve), mock.patch.object(llvm_toolchain.time, "sleep"), \
                self.assertRaisesRegex(ValueError, "checksum"):
            llvm_toolchain.fetch_archive(archive)
        self.assertFalse(archive.exists())


    def test_a_dropped_archive_download_is_retried_and_bounded(self):
        payload = b"archive bytes"
        archive = self.tmp / "llvm.tar.xz"
        calls = []

        def flaky(fails):
            def serve(url, timeout):
                calls.append(url)
                if len(calls) <= fails:
                    raise OSError("connection reset")
                return io.BytesIO(payload)
            return serve
        expected = dict(llvm_toolchain.EXPECTED, asset_sha256=hashlib.sha256(payload).hexdigest())
        with mock.patch("urllib.request.urlopen", flaky(1)), mock.patch.object(llvm_toolchain, "EXPECTED", expected), \
                mock.patch.object(llvm_toolchain.time, "sleep"):
            llvm_toolchain.fetch_archive(archive)
        self.assertEqual((len(calls), archive.read_bytes()), (2, payload))
        archive.unlink()
        calls.clear()
        with mock.patch("urllib.request.urlopen", flaky(99)), mock.patch.object(llvm_toolchain.time, "sleep"), \
                self.assertRaises(OSError):
            llvm_toolchain.fetch_archive(archive)
        self.assertEqual(len(calls), llvm_toolchain.FETCH_ATTEMPTS)
        self.assertFalse(archive.exists() or archive.with_name(archive.name + ".part").exists())


    def test_a_download_cut_short_is_retried(self):
        import http.client
        payload = b"archive bytes"
        archive = self.tmp / "llvm.tar.xz"
        calls = []

        class Cut(io.BytesIO):
            def read(self, *args):
                raise http.client.IncompleteRead(b"arch", 9)

        def serve(url, timeout):
            calls.append(url)
            return Cut() if len(calls) == 1 else io.BytesIO(payload)
        expected = dict(llvm_toolchain.EXPECTED, asset_sha256=hashlib.sha256(payload).hexdigest())
        with mock.patch("urllib.request.urlopen", serve), mock.patch.object(llvm_toolchain, "EXPECTED", expected), \
                mock.patch.object(llvm_toolchain.time, "sleep"):
            llvm_toolchain.fetch_archive(archive)
        self.assertEqual((len(calls), archive.read_bytes()), (2, payload))


    def test_a_truncated_download_is_retried(self):
        """A connection closed early returns short data without an error: only the checksum shows it."""
        payload = b"archive bytes"
        archive = self.tmp / "llvm.tar.xz"
        calls = []

        def serve(url, timeout):
            calls.append(url)
            return io.BytesIO(payload[:4] if len(calls) == 1 else payload)
        expected = dict(llvm_toolchain.EXPECTED, asset_sha256=hashlib.sha256(payload).hexdigest())
        with mock.patch("urllib.request.urlopen", serve), mock.patch.object(llvm_toolchain, "EXPECTED", expected), \
                mock.patch.object(llvm_toolchain.time, "sleep"):
            llvm_toolchain.fetch_archive(archive)
        self.assertEqual((len(calls), archive.read_bytes()), (2, payload))
        self.assertFalse(archive.with_name(archive.name + ".part").exists())


class ToolchainCacheTests(Scratch):
    """llvm_toolchain verify_cache/verify_payload/overlay on a stand-in archive with its own pinned hashes."""
    CLANG = "#!/bin/sh\necho 'clang stand-in 1'\n"
    LLD = "#!/bin/sh\necho 'lld stand-in 1'\n"

    def setUp(self):
        super().setUp()
        tree = self.tmp / "tree"
        for name, text, mode in (("bin/clang", self.CLANG, 0o755), ("bin/ld.lld", self.LLD, 0o755),
                                 ("lib/libc++.so.1", "lib\n", 0o644)):
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_text(text)
            (tree / name).chmod(mode)
        (tree / "lib/libc++.so").symlink_to("libc++.so.1")
        top = self.tmp / llvm_toolchain.ARCHIVE_ROOT
        tree.rename(top)
        self.archive = self.tmp / "llvm.tar.xz"
        subprocess.run(["tar", "-cJf", str(self.archive), "-C", str(self.tmp), top.name], check=True)
        extracted = self.tmp / "extracted"
        extracted.mkdir()
        subprocess.run(["tar", "-xJf", str(self.archive), "-C", str(extracted)], check=True)
        self.root = extracted / top.name
        expected = dict(llvm_toolchain.EXPECTED, asset_sha256=hashlib.sha256(self.archive.read_bytes()).hexdigest(),
                        clang_sha256=hashlib.sha256(self.CLANG.encode()).hexdigest(),
                        lld_sha256=hashlib.sha256(self.LLD.encode()).hexdigest(),
                        clang_version="clang stand-in 1", lld_version="lld stand-in 1")
        patch = mock.patch.object(llvm_toolchain, "EXPECTED", expected)
        patch.start()
        self.addCleanup(patch.stop)
        fetch = mock.patch.object(llvm_toolchain, "fetch_archive", side_effect=AssertionError("network"))
        fetch.start()
        self.addCleanup(fetch.stop)

    def verify_cache(self):
        llvm_toolchain.verify_cache(self.root, self.archive)

    def test_the_extracted_pinned_archive_passes(self):
        self.verify_cache()

    def test_a_changed_archive_is_rejected(self):
        self.archive.write_bytes(self.archive.read_bytes() + b"\0")
        with self.assertRaisesRegex(ValueError, "LLVM pinned archive mismatch"):
            self.verify_cache()

    def test_a_changed_support_file_is_rejected(self):
        (self.root / "lib/libc++.so.1").write_text("other\n")
        with self.assertRaisesRegex(ValueError, r"LLVM cached archive member changed: lib/libc\+\+.so.1"):
            self.verify_cache()

    def test_a_retargeted_link_is_rejected(self):
        (self.root / "lib/libc++.so").unlink()
        (self.root / "lib/libc++.so").symlink_to("../bin/clang")
        with self.assertRaisesRegex(ValueError, r"LLVM cached archive member changed: lib/libc\+\+.so$"):
            self.verify_cache()

    def test_a_group_writable_file_is_rejected(self):
        (self.root / "lib/libc++.so.1").chmod(0o664)
        with self.assertRaisesRegex(ValueError, "LLVM cached archive member changed"):
            self.verify_cache()

    def test_an_extra_file_is_rejected(self):
        (self.root / "lib/extra.so").write_text("x\n")
        with self.assertRaisesRegex(ValueError, "LLVM cached payload inventory changed"):
            self.verify_cache()

    def test_a_link_out_of_the_payload_is_rejected(self):
        (self.root / "lib/escape").symlink_to(self.tmp / llvm_toolchain.ARCHIVE_ROOT / "lib/libc++.so.1")
        with self.assertRaisesRegex(ValueError, "LLVM link escapes payload"):
            self.verify_cache()

    def test_a_compiler_with_another_identity_is_rejected(self):
        (self.root / "bin/clang").write_text(self.CLANG.replace("1", "2"))
        with self.assertRaisesRegex(ValueError, "LLVM executable identity mismatch: clang"):
            self.verify_cache()

    def test_a_compiler_reporting_another_version_is_rejected(self):
        with mock.patch.dict(llvm_toolchain.EXPECTED, clang_version="clang stand-in 2"), \
                self.assertRaisesRegex(ValueError, "LLVM executable version mismatch: clang"):
            self.verify_cache()

    def kleaf(self):
        destination = self.tmp / "clang-r510928"
        (destination / "bin").mkdir(parents=True)
        (destination / "lib").mkdir()
        (destination / "BUILD.bazel").write_text("filegroup()\n")
        (destination / "bin/clang").write_text("old\n")
        (destination / "bin/python3").write_text("py\n")
        return destination

    def test_overlay_replaces_the_compiler_and_keeps_kleaf_files(self):
        destination = self.kleaf()
        llvm_toolchain.overlay(self.root, destination)
        self.assertEqual((destination / "bin/clang").read_text(), self.CLANG)
        self.assertEqual((destination / "bin/ld.lld").read_text(), self.LLD)
        self.assertEqual((destination / "BUILD.bazel").read_text(), "filegroup()\n")
        self.assertEqual((destination / "bin/python3").read_text(), "py\n")

    def test_overlay_refuses_a_destination_without_kleaf_metadata(self):
        destination = self.kleaf()
        (destination / "BUILD.bazel").unlink()
        with self.assertRaisesRegex(ValueError, "unsafe Kleaf toolchain destination"):
            llvm_toolchain.overlay(self.root, destination)
        self.assertEqual((destination / "bin/clang").read_text(), "old\n")

    def test_the_command_line_names_a_compiler_that_is_not_the_pinned_one(self):
        destination = self.kleaf()
        result = subprocess.run([sys.executable, "-I", str(ROOT / "tools/llvm_toolchain.py"), "overlay",
                                 str(self.root), str(destination)], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stderr), (1, "ERROR: LLVM executable identity mismatch: clang\n"))
        self.assertEqual((destination / "bin/clang").read_text(), "old\n")

    def test_overlay_refuses_a_payload_carrying_python(self):
        destination = self.kleaf()
        (self.root / "bin/python3").write_text("py\n")
        with self.assertRaisesRegex(ValueError, "unexpected metadata/Python in LLVM overlay"):
            llvm_toolchain.overlay(self.root, destination)


class BbrContextTests(Scratch):
    """tools/android12_bbr_context.py: the BBRv3 sysctl hunk on 5.10 trees with and without tcp_min_rcvbuf."""
    import android12_bbr_context as tool
    HUNK = (b"--- a/net/ipv4/sysctl_net_ipv4.c\n+++ b/net/ipv4/sysctl_net_ipv4.c\n" + tool.HEADER + b"\n"
            + tool.OLD + b"\n")

    def adapt(self, base):
        patch, tree, out = self.tmp / "bbr.patch", self.tmp / "sysctl_net_ipv4.c", self.tmp / "out.patch"
        patch.write_bytes(self.HUNK)
        tree.write_bytes(b"x\n" + base + b"\ny\n")
        result = subprocess.run([sys.executable, "-I", str(ROOT / "tools/android12_bbr_context.py"), str(patch),
                                 str(tree), str(out)], capture_output=True, text=True)
        return result, out.read_bytes() if out.exists() else None

    def test_a_tree_without_the_declaration_keeps_the_patch(self):
        result, out = self.adapt(self.tool.LEGACY)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(out, self.HUNK)

    def test_a_tree_with_the_declaration_gets_it_in_the_context(self):
        result, out = self.adapt(self.tool.DECLARED)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b" \n static int tcp_min_rcvbuf = 4096;\n \n /* obsolete */", out)
        self.assertIn(b"@@ -49,12 +52,127 @@", out)
        self.assertNotIn(self.tool.HEADER, out)

    def test_a_tree_with_neither_form_writes_nothing(self):
        result, out = self.adapt(b"static int one_day_secs = 24 * 3600;\n/* obsolete */")
        self.assertEqual((result.returncode, result.stderr), (1, "ERROR: BBRv3 sysctl context changed: neither the "
                                                                 "plain nor the tcp_min_rcvbuf form matches\n"))
        self.assertIsNone(out)


class StateFileTests(Scratch):
    def test_prepared_state_round_trips_through_source(self):
        """The prepare phase writes state.env from upstream-derived values; compile sources it."""
        lines = (ROOT / "build-gki-6.6.sh").read_text().splitlines()
        start = lines.index('if [[ "$PHASE" == prepare ]]; then') + 1
        writers = {"build-gki-6.6.sh": "\n".join(lines[start:next(i for i in range(start, len(lines))
                                                                  if 'state.env"' in lines[i]) + 1])}
        lines = (ROOT / "build-gki.sh").read_text().splitlines()
        start = lines.index("save_state() {")
        writers["build-gki.sh"] = "\n".join(lines[start:lines.index("}", start) + 1]) + "\nsave_state"
        hostile = {"SOURCE_DATE_EPOCH": "1", "REPOSITORY_COMMIT": "b" * 40, "KERNELSU_VERSION": "30703",
                   "KERNELSU_TAG": "v1.2.3", "SUSFS_VERSION": "v2.4.0 $(touch pwned) `touch pwned`; touch pwned",
                   "BBG_VERSION": "", "PAHOLE_VERSION": "", "COMMON_PINNED_SOURCE_HEAD": "",
                   "COMMON_DERIVED_BUILD_HEAD": "", "CLANG_BIN": ""}
        for script, writer in writers.items():
            with self.subTest(script=script):
                root = self.tmp / script
                root.mkdir()
                result = subprocess.run(
                    ["bash", "-Eeuo", "pipefail", "-c",
                     writer + '\nsource "$BUILD_DIR/state.env"\nprintf %s "$SUSFS_VERSION"'],
                    cwd=root, capture_output=True, text=True,
                    env={**os.environ, **hostile, "BUILD_ROOT": str(root), "BUILD_DIR": str(root)})
                self.assertFalse((root / "pwned").exists())
                self.assertEqual((result.returncode, result.stdout), (0, hostile["SUSFS_VERSION"]), result.stderr)


class ZipOutputTests(Scratch):
    """A ZIP write that fails part way must not leave a file under the final output name."""

    def write_6_6(self, escape, existing=None):
        lines = (ROOT / "build-gki-6.6.sh").read_text().splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("export OUTPUT_ZIP"))
        end = next(i for i in range(start, len(lines)) if lines[i] == 'cd "$REPO_ROOT"')
        root, out = self.tmp / "ak3", self.tmp / "out"
        (root / "tools").mkdir(parents=True)
        out.mkdir()
        if existing is not None:
            (out / "gki-a15-6.6.1.zip").write_bytes(existing)
        for name, data in (("Image", b"kernel" * 4096), ("anykernel.sh", b"#!/bin/sh\n"), ("tools/ak3-core.sh", b"x\n")):
            (root / name).write_bytes(data)
        if escape:
            (self.tmp / "outside").write_text("x")
            (root / "zzz-escape").symlink_to(self.tmp / "outside")
        result = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", "\n".join(lines[start:end])], capture_output=True,
                                text=True, env={**os.environ, "ANYKERNEL_DIR": str(root), "SOURCE_DATE_EPOCH": "1700000000",
                                                "OUTPUT_ZIP": str(out / "gki-a15-6.6.1.zip")})
        return result, out

    def test_6_6_writer_failure_leaves_no_final_zip(self):
        result, out = self.write_6_6(escape=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlink escapes package root", result.stderr)
        self.assertEqual(sorted(p.name for p in out.iterdir()), [])

    def test_6_6_writer_success_publishes_the_complete_zip(self):
        result, out = self.write_6_6(escape=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["gki-a15-6.6.1.zip"])
        with zipfile.ZipFile(out / "gki-a15-6.6.1.zip") as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.namelist(), ["Image", "anykernel.sh", "tools/ak3-core.sh"])
            self.assertEqual(archive.read("Image"), b"kernel" * 4096)

    def test_6_6_writer_refuses_an_existing_zip(self):
        result, out = self.write_6_6(escape=False, existing=b"earlier")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr, f"ERROR: refusing to overwrite existing output: {out / 'gki-a15-6.6.1.zip'}\n")
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["gki-a15-6.6.1.zip"])
        self.assertEqual((out / "gki-a15-6.6.1.zip").read_bytes(), b"earlier")


    def package_5_10(self, cross_mount_fails):
        """Run build-gki.sh package_anykernel; a stub mv copies only part of a file across directories and fails."""
        build, out = self.tmp / "build", self.tmp / "out"
        ak3 = build / "AnyKernel3"
        (ak3 / "tools").mkdir(parents=True)
        out.mkdir()
        (ak3 / "anykernel.sh").write_text("#!/bin/sh\n")
        (build / "Image").write_bytes(b"kernel" * 4096)
        stub(self.tmp / "bin", "python3", "exit 0\n")
        stub(self.tmp / "bin", "mv", (
            'src="$1"; dst="$2"\n'
            'if [ "$CROSS_FAILS" = 1 ] && [ "$(dirname "$src")" != "$(dirname "$dst")" ]; then\n'
            '  head -c 100 "$src" > "$dst"; echo "mv: write error: killed" >&2; exit 1\n'
            'fi\nexec /usr/bin/mv "$@"\n'))
        values = {"BUILD_DIR": build, "ANYKERNEL_DIR": ak3, "NORMAL_IMAGE": build / "Image", "WORKSPACE": ROOT,
                  "FAMILY": "android12-5.10", "OUTPUT_NAME": "gki-a12-5.10.1.zip",
                  "OUTPUT_ZIP": out / "gki-a12-5.10.1.zip", "SOURCE_DATE_EPOCH": "1700000000"}
        for name in ("REPOSITORY_COMMIT", "LTO_MODE", "TOOLCHAIN_NAME", "TOOLCHAIN_CLANG_VERSION", "TOOLCHAIN_LLD_VERSION",
                     "TOOLCHAIN_ARCHIVE_SHA256", "PAHOLE_TAG", "PAHOLE_COMMIT", "KERNELSU_VERSION", "KERNELSU_TAG",
                     "SUSFS_VERSION", "BBG_VERSION"):
            values[name] = "x"
        script = ("".join(f"{key}='{value}'\n" for key, value in values.items())
                  + shell_functions("build-gki.sh", "die", "require_file", "safe_remove_tree", "package_anykernel")
                  + "stage() { :; }\npackage_anykernel\n")
        result = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", script], capture_output=True, text=True,
                                env={**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
                                     "CROSS_FAILS": "1" if cross_mount_fails else "0"})
        return result, out

    def test_5_10_failed_move_into_the_output_leaves_no_final_zip(self):
        result, out = self.package_5_10(cross_mount_fails=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sorted(p.name for p in out.iterdir()), [])

    def test_5_10_move_publishes_the_complete_zip(self):
        result, out = self.package_5_10(cross_mount_fails=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["gki-a12-5.10.1.zip"])
        with zipfile.ZipFile(out / "gki-a12-5.10.1.zip") as archive:
            self.assertEqual(archive.namelist(), ["Image", "anykernel.sh"])


    def test_provenance_write_failure_leaves_no_final_record(self):
        """The package record is written next to the ZIP; a write cut short (disk full) must not publish it."""
        import provenance
        record, archive, out = self.tmp / "inner.json", self.tmp / "a.zip", self.tmp / "out"
        out.mkdir()
        record.write_text('{"family": "android15-6.6"}')
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Image", b"k")
        argv = ["provenance.py", "package", "--record", str(record), "--zip", str(archive),
                "--output", str(out / "gki-a15-6.6.1.provenance.json")]
        real_open = pathlib.Path.open

        def disk_full(path, mode="r", *args, **kwargs):
            stream = real_open(path, mode, *args, **kwargs)
            if "r" not in mode:
                def write(text):
                    io.TextIOWrapper.write(stream, text[:10])
                    stream.flush()
                    raise OSError(28, "No space left on device")
                stream.write = write
            return stream
        with mock.patch.object(sys, "argv", argv), mock.patch.object(pathlib.Path, "open", disk_full), \
                self.assertRaises(OSError):
            provenance.main()
        self.assertEqual(sorted(p.name for p in out.iterdir()), [])
        with mock.patch.object(sys, "argv", argv):
            provenance.main()
        self.assertEqual(json.loads((out / "gki-a15-6.6.1.provenance.json").read_text())["flash_zip"]["filename"],
                         "a.zip")
        with mock.patch.object(sys, "argv", argv), self.assertRaises(FileExistsError):
            provenance.main()
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["gki-a15-6.6.1.provenance.json"])


class ExistingOutputTests(Scratch):
    """build-gki-6.6.sh stops before any work when its ZIP or record is already in the output directory."""

    def run_6_6(self, phase, names):
        artifact = "gki-a15-" + json.loads((ROOT / "upstreams.json").read_text())["families"]["android15-6.6"]["kernel_version"]
        run = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        out, bin_dir, marker = run / "out", run / "bin", run / "findmnt-called"
        out.mkdir()
        for suffix in names:
            (out / f"{artifact}{suffix}").write_text(f"earlier {suffix}\n")
        script = (ROOT / "build-gki-6.6.sh").read_text()
        tools = re.search(r"^for tool in (.*); do$", script, re.M).group(1).split()
        for tool in tools:
            if shutil.which(tool) is None:
                stub(bin_dir, tool, "exit 0\n")
        stub(bin_dir, "findmnt", f"touch '{marker}'\n")
        result = subprocess.run(["bash", str(ROOT / "build-gki-6.6.sh"), phase], capture_output=True, text=True,
                                timeout=60, cwd=run, env={**os.environ, "GITHUB_WORKSPACE": str(ROOT), "GKI_OUTPUT_DIR": str(out),
                                                   "PATH": f"{bin_dir}:{os.environ['PATH']}"})
        files = {p.name: p.read_text() for p in out.iterdir()}
        return result, marker.exists(), files, {f"{artifact}{suffix}": f"earlier {suffix}\n" for suffix in names}

    def test_existing_output_stops_both_phases_untouched(self):
        for phase in ("prepare", "compile"):
            for names in ((".zip",), (".provenance.json",), (".zip", ".provenance.json")):
                with self.subTest(phase=phase, names=names):
                    result, walked_on, files, seeded = self.run_6_6(phase, names)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(result.stderr, "ERROR: refusing to overwrite existing output\n")
                    self.assertFalse(walked_on)
                    self.assertEqual(files, seeded)

    def test_empty_output_directory_is_not_refused(self):
        result, _, files, _ = self.run_6_6("prepare", ())
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("refusing to overwrite", result.stderr)
        self.assertEqual(files, {})


class ManifestSyncTests(Scratch):
    """build-gki.sh runs initialize_manifest as an `if` condition, where bash does not apply set -e."""

    COMMON = "c" * 40

    def sync(self, superproject_branch="common-android12-5.10-lts", init_failures=0):
        template = self.tmp / "manifests-template"
        template.mkdir()
        git("init", "-q", cwd=template)
        manifest_head = commit(template, "default.xml", "<manifest/>\n")
        pinned = self.tmp / "pinned.xml"
        pinned.write_text(
            f'<manifest><superproject name="kernel/superproject" remote="aosp" revision="{superproject_branch}"/>'
            f'<project name="kernel/common" path="common" revision="{self.COMMON}" upstream="android12-5.10-lts" '
            'dest-branch="android12-5.10-lts"/></manifest>\n')
        repo = stub(self.tmp / "bin", "repo", (
            'case "$1" in\n'
            '  init)\n'
            '    n="$(cat "$INIT_COUNT" 2>/dev/null || echo 0)"; echo "$((n + 1))" > "$INIT_COUNT"\n'
            '    [ "$n" -ge "$INIT_FAILURES" ] || { echo "init: transient failure" >&2; exit 1; }\n'
            '    mkdir -p .repo && cp -a "$TEMPLATE" .repo/manifests ;;\n'
            '  sync) exit 0 ;;\n'
            'esac\n'))
        build = self.tmp / "build"
        (build / "kernel").mkdir(parents=True)
        values = {"BUILD_DIR": build, "KERNEL_DIR": build / "kernel", "REPO_BIN": repo, "PINNED_MANIFEST": pinned,
                  "RESOLVED_MANIFEST_PROJECT_COUNT": 1, "SELECTED_HEAD_COMMIT": self.COMMON,
                  "SOURCE_BRANCH_REF": "refs/heads/android12-5.10-lts", "MANIFEST_BRANCH": "common-android12-5.10-lts",
                  "MANIFEST_HEAD": manifest_head, "MANIFEST_URL": "file:///nonexistent", "INIT_TIMEOUT": "1m",
                  "SYNC_TIMEOUT": "1m", "MAX_SYNC_ATTEMPTS": 3, "SYNC_RETRY_DELAY": 0,
                  "REPO_LAUNCHER_COMMIT": "d" * 40}
        script = ("".join(f"{key}='{value}'\n" for key, value in values.items())
                  + shell_functions("build-gki.sh", "die", "require_file", "require_dir", "assert_git_head", "safe_remove_tree",
                                    "install_pinned_manifest", "initialize_manifest", "sync_kernel_source")
                  + "stage() { :; }\nverify_resolved_manifest_checkout() { :; }\nsync_kernel_source\necho SYNCED\n")
        return subprocess.run(["bash", "-Eeuo", "pipefail", "-c", script], cwd=self.tmp, capture_output=True,
                              text=True, env={**os.environ, "INIT_COUNT": str(self.tmp / "init-count"),
                                              "INIT_FAILURES": str(init_failures), "TEMPLATE": str(template)})

    def test_pinned_manifest_syncs(self):
        result = self.sync()
        self.assertEqual((result.returncode, result.stdout.splitlines()[-1]), (0, "SYNCED"), result.stderr)

    def test_a_failed_repo_init_is_retried(self):
        result = self.sync(init_failures=1)
        self.assertEqual((result.returncode, result.stdout.splitlines()[-1:]), (0, ["SYNCED"]), result.stderr)
        self.assertEqual((self.tmp / "init-count").read_text().strip(), "2")

    def test_a_pinned_manifest_that_fails_validation_stops_the_sync(self):
        result = self.sync(superproject_branch="another-branch")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("SYNCED", result.stdout)
        self.assertIn("superproject branch identity mismatch", result.stderr)


class SandboxWrapperTests(Scratch):
    def prepare(self, install):
        """Run both wrappers' prepare with a fake install, findmnt and python3; yield (wrapper, root, result)."""
        bin_dir = self.tmp / "bin"
        stub(bin_dir, "install", 'for a in "$@"; do case "$a" in "$SCRATCH"/*) mkdir -p -- "$a" ;; esac; done\n' + install)
        stub(bin_dir, "findmnt", "echo tmpfs\n")
        stub(bin_dir, "python3", "exit 0\n")
        (self.tmp / "kc/common").mkdir(parents=True, exist_ok=True)
        (self.tmp / "kc/common/Makefile").write_text("")
        (self.tmp / "kc/.repo").mkdir(exist_ok=True)
        for wrapper in ("tools/run-gki-sandbox.sh", "tools/run-gki-6.6-sandbox.sh"):
            root = self.tmp / "root" / wrapper.split("/")[1]
            result = subprocess.run(["bash", str(ROOT / wrapper), "prepare"], cwd=ROOT, capture_output=True,
                                    text=True, env={
                                        "PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(self.tmp),
                                        "SCRATCH": str(self.tmp), "GKI_SANDBOX_ROOT": str(root),
                                        "GKI_BUILD_OUTPUT_DIR": str(self.tmp / "out"),
                                        "GKI_CCACHE_DIR": str(self.tmp / "ccache"),
                                        "GKI_BAZEL_CACHE": str(self.tmp / "bazel"),
                                        "GKI_KERNEL_CACHE_A12": str(self.tmp / "kc"),
                                        "GKI_KERNEL_CACHE": str(self.tmp / "kc")})
            yield wrapper, root, result

    def test_root_is_removed_when_a_check_fails_before_bwrap(self):
        """The wrappers promise to remove the sandbox root after any failure, not only a failed build."""
        for wrapper, root, result in self.prepare(""):
            with self.subTest(wrapper=wrapper):
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("not disk-backed", result.stderr)
                self.assertFalse(root.exists(), wrapper)

    def test_root_is_removed_when_creating_it_fails_part_way(self):
        """An install that leaves a partial root behind must not block the next prepare."""
        for wrapper, root, result in self.prepare('case "$*" in *homes/gki*) exit 1 ;; esac\n'):
            with self.subTest(wrapper=wrapper):
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertFalse(root.exists(), wrapper)


PROBE = """import os, socket, struct, sys, time
gateway = next(socket.inet_ntoa(struct.pack("<L", int(f[2], 16))) for f in
               (line.split() for line in open("/proc/net/route").readlines()[1:]) if f[1] == "00000000")
out = []
for name, family, address in (("loopback", socket.AF_INET, ("127.0.0.1", int(sys.argv[1]))),
                              ("gateway", socket.AF_INET, (gateway, int(sys.argv[1]))),
                              ("abstract", socket.AF_UNIX, "\\0" + sys.argv[2])):
    s = socket.socket(family)
    s.settimeout(3)
    try:
        s.connect(address)
        out.append(name + " reached")
    except OSError:
        out.append(name + " blocked")
out.append("uid %d gid %d" % (os.getuid(), os.getgid()))
out.append(" ".join(line.split()[0] + line.split()[1].lstrip("0") for line in open("/proc/self/status")
                    if line.startswith(("CapPrm", "CapEff", "CapBnd", "CapAmb"))))
open("/review/build-output/probe.txt", "w").write("\\n".join(out) + "\\n")
inbound = socket.socket()
inbound.bind(("0.0.0.0", int(sys.argv[3])))
inbound.listen(4)
inbound.settimeout(0.1)
end = time.monotonic() + 2.5
while time.monotonic() < end:
    try:
        conn, _ = inbound.accept()
    except OSError:
        continue
    conn.sendall(sys.argv[2].encode())
    conn.close()
"""


@unittest.skipUnless(all(shutil.which(c) for c in ("bwrap", "pasta"))
                     and pathlib.Path("/home/gki/Downloads/GKI-toolchain-cache").is_dir()
                     and pathlib.Path("/home/gki/.cache/kernel-org-llvm-18.1.8/llvm-18.1.8-x86_64").is_dir(),
                     "needs bwrap, pasta and the build host's toolchain caches")
class SandboxNetworkTests(Scratch):
    """Third-party build code in either sandbox reaches the network but not the host's loopback services
    or abstract unix sockets (adb, redis, container control sockets on the build host)."""

    def bound_below_ephemeral(self, address):
        """pasta forwards only non-ephemeral ports by default, so a probe port must lie below the ephemeral range."""
        low = int(pathlib.Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().split()[0])
        for port in range(low - 1, 1023, -1):
            sock = socket.socket()
            try:
                sock.bind((address, port))
                return sock
            except OSError:
                sock.close()
        self.fail("no free port below the ephemeral range")

    def test_the_build_sandbox_cannot_reach_host_loopback_or_abstract_sockets(self):
        listener = self.bound_below_ephemeral("127.0.0.1")
        listener.listen(4)
        self.addCleanup(listener.close)
        name = f"gki-sandbox-probe-{os.getpid()}"
        abstract = socket.socket(socket.AF_UNIX)
        abstract.bind("\0" + name)
        abstract.listen(4)
        self.addCleanup(abstract.close)
        workspace = self.tmp / "ws"
        workspace.mkdir()
        (workspace / "probe.py").write_text(PROBE)
        probe_port = self.bound_below_ephemeral("0.0.0.0")
        inbound = probe_port.getsockname()[1]
        probe_port.close()
        for script in ("build-gki.sh", "build-gki-6.6.sh"):
            (workspace / script).write_text(f'python3 probe.py {listener.getsockname()[1]} {name} {inbound}\n')
        for wrapper in ("tools/run-gki-sandbox.sh", "tools/run-gki-6.6-sandbox.sh"):
            with self.subTest(wrapper=wrapper):
                tag = wrapper.split("/")[1]
                root, out = self.tmp / "root" / tag, self.tmp / "out" / tag
                (root / "homes").mkdir(parents=True)
                (root / "tmp").mkdir()
                (root / "trust").mkdir()
                (root / "trust/disk-attestation").write_text("gki-sandbox-disk-v1\n")
                (self.tmp / "kc").mkdir(exist_ok=True)
                log = self.tmp / f"{tag}.log"
                reached = False
                with log.open("w") as stream, subprocess.Popen(
                        ["bash", str(ROOT / wrapper), "compile"], cwd=workspace, stdout=stream, stderr=stream, env={
                            "PATH": "/usr/bin:/bin", "HOME": str(self.tmp),
                            "GKI_SANDBOX_ROOT": str(root), "GKI_BUILD_OUTPUT_DIR": str(out),
                            "GKI_CCACHE_DIR": str(self.tmp / "ccache"),
                            "GKI_BAZEL_CACHE": str(self.tmp / "bazel"),
                            "GKI_KERNEL_CACHE_A12": str(self.tmp / "kc"),
                            "GKI_KERNEL_CACHE": str(self.tmp / "kc")}) as proc:
                    deadline = time.monotonic() + 60
                    while proc.poll() is None and time.monotonic() < deadline:
                        try:
                            with socket.create_connection(("127.0.0.1", inbound), timeout=0.2) as conn:
                                reached = reached or conn.recv(64) == name.encode()
                        except OSError:
                            pass
                        time.sleep(0.1)
                    if proc.poll() is None:
                        proc.kill()
                    returncode = proc.wait()
                self.assertEqual(returncode, 0, log.read_text())
                self.assertFalse(reached, "a listener inside the sandbox was reachable from the host")
                self.assertEqual((out / "probe.txt").read_text().split("\n")[:5],
                                 ["loopback blocked", "gateway blocked", "abstract blocked",
                                  f"uid {os.getuid()} gid {os.getgid()}", "CapPrm: CapEff: CapBnd: CapAmb:"])


class DiskCheckTests(Scratch):
    def test_6_6_disk_check_names_the_path_when_findmnt_reports_nothing(self):
        stub(self.tmp / "bin", "findmnt", "exit 0\n")
        stub(self.tmp / "bin", "df", 'echo "Filesystem Type"; echo "/dev/made-up ext4"\n')
        target = self.tmp / "target"
        target.mkdir()
        script = shell_functions("build-gki-6.6.sh", "require_disk_backed") + f'require_disk_backed "{target}"\necho PASSED\n'
        result = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", script], capture_output=True, text=True,
                                env={**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}"})
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("PASSED", result.stdout)
        self.assertIn(f"ERROR: findmnt reports no filesystem for {target}", result.stderr)


class SourceCheckMessageTests(Scratch):
    def test_every_6_6_source_check_names_what_failed(self):
        """A top-level grep check that stops the 6.6 prepare must say which check failed, not just exit 1."""
        common = self.tmp / "common"
        for name in ("Makefile", "drivers/Makefile", "drivers/Kconfig", "fs/susfs.c", "security/Makefile",
                     "security/Kconfig", "include/net/tcp.h", "drivers/misc/ntsync.c",
                     "arch/arm64/lib/copy_template.S", "arch/arm64/lib/clear_page.S", "build.config.gki.aarch64"):
            (common / name).parent.mkdir(parents=True, exist_ok=True)
            (common / name).write_text("")
        stub(self.tmp / "bin", "repo", 'echo "repo launcher version 2.53"\n')
        prelude = (f'COMMON_DIR="{common}"\nGKI_BUILD_CONFIG="{common}/build.config.gki.aarch64"\nKERNEL_SUBLEVEL=1\n'
                   "ksu_make_line='obj-$(CONFIG_KSU) += kernelsu/'\nbbg_make_line='obj-$(CONFIG_BBG) += baseband-guard/'\n")
        stops = 0
        for line in (ROOT / "build-gki-6.6.sh").read_text().splitlines():
            if not line.startswith(("grep ", "repo version")):
                continue
            result = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", prelude + line + "\necho PASSED\n"],
                                    capture_output=True, text=True,
                                    env={**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}"})
            if "PASSED" in result.stdout:
                continue
            stops += 1
            with self.subTest(line=line[:80]):
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ERROR: ", result.stderr)
        self.assertGreaterEqual(stops, 11)

    def test_every_6_6_protected_export_check_stops_with_an_error_line(self):
        """The protected-export removal stops the 6.6 prepare with an ERROR line when a reference survives."""
        script = (ROOT / "build-gki-6.6.sh").read_text()
        block = script[script.index("# Bazel protected-export handling"):script.index("# Generic GKI does not include")]
        exports = '  "protected_exports_list": "android/abi_gki_protected_exports_aarch64",\n'
        names = '  protected_module_names_list = other\n'
        cases = {
            "protected_exports_list reference remains": (exports, "protected_modules = []\n", True),
            "protected_modules was not set": ("", "protected_modules = None\n", False),
            "protected_module_names_list reference remains": (names, "protected_modules = []\n", False),
        }
        for message, (build, modules, keep_perl) in cases.items():
            with self.subTest(message=message):
                common = self.tmp / message.replace(" ", "-") / "common"
                (common / "android").mkdir(parents=True)
                (common / "BUILD.bazel").write_text(build)
                (common / "modules.bzl").write_text(modules)
                bin_dir = common.parent / "bin"
                if keep_perl:
                    stub(bin_dir, "perl", "exit 0\n")
                result = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", f'COMMON_DIR="{common}"\n' + block],
                                        capture_output=True, text=True,
                                        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"})
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"ERROR: {message}", result.stderr)


class CredentialCheckTests(Scratch):
    """build-gki-6.6.sh refuses Git credential configuration without printing the credential into the log."""

    def check(self, config):
        path = self.tmp / "gitconfig"
        path.write_text(config)
        script = shell_functions("build-gki-6.6.sh", "reject_git_credentials") + "reject_git_credentials\necho PASSED\n"
        return subprocess.run(["bash", "-Eeuo", "pipefail", "-c", script], cwd=self.tmp, capture_output=True, text=True,
                              env={**os.environ, "GIT_CONFIG_GLOBAL": str(path), "GIT_CONFIG_NOSYSTEM": "1"})

    def test_a_credential_setting_stops_the_build_without_its_value(self):
        for config, key in (("[http]\n\textraheader = Authorization: basic c2VjcmV0LXRva2Vu\n", "http.extraheader"),
                            ("[credential]\n\thelper = store --file=/srv/c2VjcmV0LXRva2Vu\n", "credential.helper")):
            with self.subTest(key=key):
                result = self.check(config)
                self.assertEqual(result.returncode, 1)
                self.assertNotIn("PASSED", result.stdout)
                self.assertIn(key, result.stderr)
                self.assertIn("ERROR: credential/http.extraheader/includeif configuration rejected", result.stderr)
                self.assertNotIn("c2VjcmV0LXRva2Vu", result.stdout + result.stderr)

    def test_a_config_without_credentials_passes(self):
        result = self.check("[user]\n\tname = t\n")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "PASSED\n", ""))


def all_shell_functions(script):
    """Every top-level `name() {` ... `}` function of a build script, to drive a phase with stubs on top."""
    lines = (ROOT / script).read_text().splitlines()
    names = [m.group(1) for m in (re.fullmatch(r"([a-z_0-9]+)\(\) \{", line) for line in lines) if m]
    return shell_functions(script, *names)


class RepoLauncherTests(Scratch):
    """build-gki.sh setup runs the repo launcher only at its pinned commit and hash, like build-gki-6.6.sh."""

    def setup(self, payload, expected_sha=None):
        encoded = __import__("base64").b64encode(payload).decode()
        # Any launcher URL: --output writes the payload, otherwise print it base64 (gitiles ?format=TEXT).
        stub(self.tmp / "bin", "curl", (
            'printf "%s\\n" "$*" >> "$CALLS"\n'
            'out=""; while [ "$#" -gt 0 ]; do [ "$1" = --output ] && out="$2"; shift; done\n'
            f'if [ -n "$out" ]; then printf "%s" "{encoded}" | base64 -d > "$out"; else printf "%s" "{encoded}"; fi\n'))
        build = self.tmp / "build"
        values = {"BUILD_DIR": build, "KERNEL_DIR": build / "kernel", "REPO_DIR": build / "git-repo",
                  "REPO_BIN": build / "git-repo/repo", "DOWNLOAD_TIMEOUT": 5, "KERNEL_PATCHES_DIR": build / "kp",
                  "ANYKERNEL_DIR": build / "ak3", "KERNEL_PATCHES_COMMIT": "e" * 40, "ANYKERNEL_COMMIT": "f" * 40, "MAX_NETWORK_ATTEMPTS": 2,
                  "NETWORK_RETRY_DELAY": 0, "REPO_LAUNCHER_COMMIT": "d" * 40,
                  "REPO_LAUNCHER_SHA256": expected_sha or "0" * 64}
        script = ("".join(f"{key}='{value}'\n" for key, value in values.items())
                  + all_shell_functions("build-gki.sh")
                  + "stage() { :; }\nclone_repository() { :; }\nrequire_dir() { :; }\nfetch_checkout_assert() { :; }\n"
                  + "setup_build_environment\necho SETUP\n")
        result = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", script], cwd=self.tmp, capture_output=True,
                                text=True, env={**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
                                                "CALLS": str(self.tmp / "calls")})
        return result, build / "git-repo/repo"

    def test_a_launcher_that_differs_from_the_pinned_hash_is_never_installed(self):
        result, launcher = self.setup(b"#!/bin/sh\necho swapped launcher\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("SETUP", result.stdout)
        self.assertFalse(launcher.exists())
        self.assertIn("repo launcher hash mismatch", result.stderr)

    def test_the_pinned_launcher_is_fetched_by_commit_over_https_only(self):
        payload = b"#!/bin/sh\necho pinned launcher\n"
        result, launcher = self.setup(payload, hashlib.sha256(payload).hexdigest())
        self.assertEqual((result.returncode, result.stdout.splitlines()[-1:]), (0, ["SETUP"]), result.stderr)
        self.assertEqual((launcher.read_bytes(), launcher.stat().st_mode & 0o777), (payload, 0o700))
        calls = (self.tmp / "calls").read_text()
        self.assertIn("https://gerrit.googlesource.com/git-repo/+/" + "d" * 40 + "/repo?format=TEXT", calls)
        self.assertIn("--proto-redir =https", calls)

    def test_repo_init_takes_the_pinned_git_repo_revision(self):
        text = (ROOT / "build-gki.sh").read_text()
        init = shell_functions("build-gki.sh", "initialize_manifest")
        self.assertIn('--repo-rev="$REPO_LAUNCHER_COMMIT"', init)
        self.assertIn("--repo-url=https://gerrit.googlesource.com/git-repo", init)
        pins = {name: re.search(rf'^readonly {name}="?([0-9a-f]+)"?$', text, re.M).group(1)
                for name in ("REPO_LAUNCHER_COMMIT", "REPO_LAUNCHER_SHA256")}
        six = (ROOT / "build-gki-6.6.sh").read_text()
        for name, value in pins.items():
            self.assertIn(f"readonly {name}={value}", six)


class PinnedCloneTests(Scratch):
    """build-gki.sh setup fetches kernel_patches and AnyKernel3 at their pins alone, without history."""

    def test_kernel_patches_and_anykernel3_are_fetched_at_the_pin_without_history(self):
        pins, upstreams = {}, self.tmp / "upstreams"
        for name in ("kernel_patches", "AnyKernel3"):
            repo = upstreams / f"{name}.git"
            repo.mkdir(parents=True)
            git("init", "-q", cwd=repo)
            git("config", "uploadpack.allowReachableSHA1InWant", "true", cwd=repo)
            commit(repo, "a", "1\n")
            pins[name] = commit(repo, "b", "2\n")
            commit(repo, "c", "3\n")  # the live head is past the pin
            git("branch", "gki-2.0", cwd=repo)
        build = self.tmp / "build"
        values = {"BUILD_DIR": build, "KERNEL_DIR": build / "kernel", "REPO_DIR": build / "git-repo",
                  "KERNEL_PATCHES_DIR": build / "kp", "ANYKERNEL_DIR": build / "ak3",
                  "KERNEL_PATCHES_COMMIT": pins["kernel_patches"], "ANYKERNEL_COMMIT": pins["AnyKernel3"],
                  "MAX_NETWORK_ATTEMPTS": 1, "NETWORK_RETRY_DELAY": 0, "INIT_TIMEOUT": "60s", "CLONE_TIMEOUT": "60s"}
        script = ("".join(f"{key}='{value}'\n" for key, value in values.items())
                  + all_shell_functions("build-gki.sh")
                  + "stage() { :; }\ndownload_repo_launcher() { :; }\nsetup_build_environment\n")
        result = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", script], cwd=self.tmp, capture_output=True,
                                text=True, env={**os.environ, "GIT_CONFIG_COUNT": "1",
                                                "GIT_CONFIG_KEY_0": f"url.{upstreams.as_uri()}/.insteadOf",
                                                "GIT_CONFIG_VALUE_0": "https://github.com/WildKernels/"})
        self.assertEqual(result.returncode, 0, result.stderr)
        for name, directory in (("kernel_patches", "kp"), ("AnyKernel3", "ak3")):
            with self.subTest(name=name):
                self.assertEqual(git("rev-parse", "HEAD", cwd=build / directory), pins[name])
                self.assertEqual(git("rev-list", "--count", "HEAD", cwd=build / directory), "1")
                self.assertEqual((build / directory / "b").read_text(), "2\n")


class NetworkRetryTests(Scratch):
    """build-gki-6.6.sh retries its network calls like build-gki.sh: bounded attempts, each from a clean start."""

    def run_6_6(self, functions, call, fakes, fails):
        for name, body in fakes.items():
            stub(self.tmp / "bin", name, body)
        script = ("MAX_NETWORK_ATTEMPTS=5\nNETWORK_RETRY_DELAY=0\n"
                  + shell_functions("build-gki-6.6.sh", "retry_network", *functions) + call + "\necho DONE\n")
        return subprocess.run(["bash", "-Eeuo", "pipefail", "-c", script], cwd=self.tmp, capture_output=True,
                              text=True, env={**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
                                              "COUNT": str(self.tmp / "count"), "FAILS": str(fails)})

    def attempts(self):
        return int((self.tmp / "count").read_text())

    def clone(self, fails):
        upstream, head = self.tmp / "up", None
        upstream.mkdir()
        git("init", "-q", cwd=upstream)
        head = commit(upstream, "f", "x")
        # A failed fetch leaves debris: a junk file and a shallow marker that a reused checkout would keep.
        fake_git = ('if [ "$3" = fetch ]; then\n'
                    '  n=$(( $(cat "$COUNT" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$COUNT"\n'
                    '  if [ "$n" -le "$FAILS" ]; then : > "$2/junk"; : > "$2/.git/shallow"; '
                    'echo "fetch: transient failure" >&2; exit 128; fi\n'
                    'fi\nexec /usr/bin/git "$@"\n')
        result = self.run_6_6(("fetch_exact_once", "clone_exact_full"),
                              f'clone_exact_full "{upstream}" "{head}" "{self.tmp / "dest"}"', {"git": fake_git}, fails)
        return result, head

    def test_a_clone_that_fails_once_is_retried_from_a_clean_directory(self):
        result, head = self.clone(fails=1)
        self.assertEqual((result.returncode, result.stdout.splitlines()[-1:]), (0, ["DONE"]), result.stderr)
        self.assertEqual(self.attempts(), 2)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.tmp / "dest"), head)
        self.assertFalse((self.tmp / "dest/junk").exists())

    def test_a_clone_that_always_fails_stops_after_the_last_attempt(self):
        result, _ = self.clone(fails=99)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("DONE", result.stdout)
        self.assertEqual(self.attempts(), 5)
        self.assertIn("failed after 5 attempts", result.stderr)

    def manifest_init(self, fails):
        fake_repo = ('[ "$1" = init ] || exit 3\n'
                     'n=$(( $(cat "$COUNT" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$COUNT"\n'
                     '[ ! -e .repo ] || { echo "stale .repo from a failed attempt" >&2; exit 2; }\n'
                     'mkdir -p .repo/manifests\n'
                     'if [ "$n" -le "$FAILS" ]; then echo "init: transient failure" >&2; exit 1; fi\n')
        (self.tmp / "kernel").mkdir()
        return self.run_6_6(("repo_init_once",), f'KERNEL_DIR="{self.tmp / "kernel"}"; cd "$KERNEL_DIR"\n'
                            'MANIFEST_BRANCH=made-up-branch; REPO_LAUNCHER_COMMIT=' + "d" * 40 + '\n'
                            'retry_network "kernel manifest init" repo_init_once', {"repo": fake_repo}, fails)

    def test_a_manifest_init_that_fails_once_is_retried_without_its_partial_state(self):
        result = self.manifest_init(fails=1)
        self.assertEqual((result.returncode, result.stdout.splitlines()[-1:]), (0, ["DONE"]), result.stderr)
        self.assertEqual(self.attempts(), 2)

    def test_a_manifest_init_that_always_fails_stops_after_the_last_attempt(self):
        result = self.manifest_init(fails=99)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.attempts(), 5)
        self.assertIn("failed after 5 attempts", result.stderr)

    def test_a_failing_repo_sync_stops_within_the_job_time_limit(self):
        """repo sync keeps a 50 min ceiling per attempt, so its attempts must stay at 2 to fit the 150 min job."""
        text = (ROOT / "build-gki-6.6.sh").read_text()
        sync_max = next(line for line in text.splitlines() if line.startswith("readonly MAX_SYNC_ATTEMPTS="))
        joined = text.replace("\\\n", " ").splitlines()
        statement = next(line.strip() for line in joined if '"kernel source sync"' in line)
        fake_repo = ('[ "$1" = sync ] || exit 3\n'
                     'n=$(( $(cat "$COUNT" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$COUNT"\n'
                     'echo "sync: transient failure" >&2; exit 1\n')
        stub(self.tmp / "bin", "timeout", 'shift; exec "$@"\n')
        result = self.run_6_6((), sync_max.replace("readonly ", "") + "\n" + statement, {"repo": fake_repo}, 99)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.attempts(), 2)
        self.assertIn("kernel source sync failed after 2 attempts", result.stderr)

    def test_every_6_6_network_call_goes_through_the_retry(self):
        network = __import__("re").compile(r"\bgit\b.*\bfetch\b|\brepo\b.*\b(init|sync)\b")
        function, calls = None, 0
        for line in (ROOT / "build-gki-6.6.sh").read_text().replace("\\\n", " ").splitlines():
            if line.endswith("() {"):
                function = line[:-4]
            elif line == "}":
                function = None
            code = line.split(" #", 1)[0].strip()
            if code.startswith(("#", "echo ")) or not network.search(code):
                continue
            calls += 1
            with self.subTest(line=code[:80]):
                self.assertTrue("retry_network " in code or (function or "").endswith("_once"), function)
        self.assertGreaterEqual(calls, 4)


class SusfsStatxContextTests(Scratch):
    """The SUSFS vfs_statx hunk on kernels with and without the stable vfs_getattr error check."""
    GETATTR = "\terror = vfs_getattr(&path, stat, request_mask, flags);\n"
    CHECK = "\tif (error)\n\t\tgoto out_path;\n"
    OLD_KERNEL = ("static int vfs_statx(int dfd)\n{\n\tstruct path path;\n\tint error;\n\nretry:\n"
                  "\terror = user_path_at(dfd, &path);\n\tif (error)\n\t\tgoto out;\n\n" + GETATTR +
                  "\tstat->mnt_id = real_mount(path.mnt)->mnt_id;\n\tstat->result_mask |= STATX_MNT_ID;\n"
                  "\tif (path.mnt->mnt_root == path.dentry)\n\t\tstat->attributes |= STATX_ATTR_MOUNT_ROOT;\n"
                  "\tstat->attributes_mask |= STATX_ATTR_MOUNT_ROOT;\n\tpath_put(&path);\nout:\n\treturn error;\n}\n")
    NEW_KERNEL = OLD_KERNEL.replace(GETATTR, GETATTR + CHECK).replace("\tpath_put(", "out_path:\n\tpath_put(")
    OTHER = "diff --git a/fs/other.c b/fs/other.c\n--- a/fs/other.c\n+++ b/fs/other.c\n@@ -1,1 +1,2 @@\n x\n+y\n"

    def susfs_patch(self, check=False):
        context = "".join(" " + line for line in (self.GETATTR + (self.CHECK if check else "")).splitlines(True))
        count = 14 if check else 12
        return ("diff --git a/fs/stat.c b/fs/stat.c\n--- a/fs/stat.c\n+++ b/fs/stat.c\n"
                f"@@ -4,{count} +4,{count + 6} @@ static int vfs_statx(int dfd)\n \tint error;\n \n retry:\n"
                "+\tsusfs_lookup();\n \terror = user_path_at(dfd, &path);\n \tif (error)\n \t\tgoto out;\n \n"
                + context +
                "+#ifdef CONFIG_KSU_SUSFS_SUS_KSTAT\n+\tif (stat->result_mask & STATX_SUS_KSTAT)\n"
                "+\t\tgoto bypass_orig_flow;\n+#endif\n \tstat->mnt_id = real_mount(path.mnt)->mnt_id;\n"
                "+bypass_orig_flow:\n \tstat->result_mask |= STATX_MNT_ID;\n"
                " \tif (path.mnt->mnt_root == path.dentry)\n \t\tstat->attributes |= STATX_ATTR_MOUNT_ROOT;\n"
                + self.OTHER)

    def integrate(self, name, kernel, patch):
        """Run the adaptation and patch(1) as build-gki.sh does; return (tool, patch result, stat.c, adapted)."""
        tree = self.tmp / name
        (tree / "fs").mkdir(parents=True)
        (tree / "fs/stat.c").write_text(kernel)
        (tree / "fs/other.c").write_text("x\n")
        (tree / "susfs.patch").write_text(patch)
        adapted = self.tmp / f"{name}.patch"
        tool = subprocess.run([sys.executable, "-I", str(ROOT / "tools/susfs_statx_context.py"), "susfs.patch",
                               "fs/stat.c", str(adapted)], cwd=tree, capture_output=True, text=True)
        if tool.returncode:
            return tool, None, None, None
        applied = subprocess.run(["patch", "--batch", "--forward", "-p1", "-i", str(adapted)], cwd=tree,
                                 capture_output=True, text=True)
        return tool, applied, (tree / "fs/stat.c").read_text(), adapted.read_text()

    def test_new_kernel_check_runs_before_the_susfs_block(self):
        _, applied, old_result, _ = self.integrate("old", self.OLD_KERNEL, self.susfs_patch())
        tool, applied, result, _ = self.integrate("new", self.NEW_KERNEL, self.susfs_patch())
        self.assertEqual(tool.returncode, 0, tool.stderr)
        self.assertEqual(applied.returncode, 0, applied.stdout)
        self.assertNotIn("fuzz", applied.stdout)
        expected = old_result.replace(self.GETATTR, self.GETATTR + self.CHECK).replace("\tpath_put(",
                                                                                      "out_path:\n\tpath_put(")
        self.assertEqual(result, expected)
        self.assertLess(result.index("goto out_path;"), result.index("stat->result_mask & STATX_SUS_KSTAT"))

    def test_old_kernel_and_adapted_hunk_use_the_patch_unchanged(self):
        for name, kernel, patch in (("old", self.OLD_KERNEL, self.susfs_patch()),
                                    ("adapted", self.NEW_KERNEL, self.susfs_patch(check=True))):
            with self.subTest(case=name):
                tool, applied, _, adapted = self.integrate(name, kernel, patch)
                self.assertEqual(tool.returncode, 0, tool.stderr)
                self.assertEqual(adapted, patch)
                self.assertEqual(applied.returncode, 0, applied.stdout)

    def test_an_unexpected_vfs_statx_shape_stops_the_build(self):
        kernel = self.NEW_KERNEL.replace(self.CHECK, "\tif (error < 0)\n\t\tgoto out_path;\n")
        tool, _, _, _ = self.integrate("odd", kernel, self.susfs_patch())
        self.assertNotEqual(tool.returncode, 0)
        self.assertIn("vfs_statx shape changed", tool.stderr)
        self.assertFalse((self.tmp / "odd.patch").exists())

    def test_build_gki_applies_the_adapted_susfs_patch(self):
        text = (ROOT / "build-gki.sh").read_text()
        self.assertIn("tools/susfs_statx_context.py", text)
        self.assertNotRegex(text, r'apply_patch_required "50_add_susfs')


class ScriptTests(unittest.TestCase):
    def test_repo_launcher_version_check_survives_output_after_the_match(self):
        """`repo version | grep -q` under pipefail fails with SIGPIPE when repo writes after grep has quit."""
        line = next(line for line in (ROOT / "build-gki-6.6.sh").read_text().splitlines()
                    if line.startswith("repo version"))
        with tempfile.TemporaryDirectory(dir=scratch_root()) as directory:
            for version, expected in (("2.54", 0), ("2.53", 1)):
                with self.subTest(version=version):
                    stub(directory, "repo", f'echo "repo launcher version {version}"\nsleep 0.3\n'
                                            'for i in $(seq 200); do echo "       (detail line $i)"; done\n')
                    result = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", line], capture_output=True, text=True,
                                            env={**os.environ, "PATH": f"{directory}:{os.environ['PATH']}"})
                    self.assertEqual(result.returncode, expected, result.stderr)

    def test_shell_entry_points_parse(self):
        for name in ("build-gki.sh", "build-gki-6.6.sh", "tools/run-gki-sandbox.sh", "tools/run-gki-6.6-sandbox.sh",
                     "tools/ccache-clang-wrapper.sh"):
            with self.subTest(name=name):
                subprocess.run(["bash", "-n", str(ROOT / name)], check=True)

    def test_build_scripts_refuse_an_unknown_phase(self):
        for name in ("build-gki.sh", "build-gki-6.6.sh"):
            result = subprocess.run(["bash", str(ROOT / name), "everything"], capture_output=True, text=True,
                                    env={**os.environ, "GITHUB_WORKSPACE": str(ROOT)})
            self.assertEqual(result.returncode, 2, name)

    def test_every_network_call_of_the_build_scripts_is_bounded(self):
        """A hung download or clone must fail its retry attempt, not stall the run until the job timeout."""
        network = __import__("re").compile(
            r"\bcurl\b|\bgit\b.*\b(clone|fetch|ls-remote|submodule update)\b|\brepo\b.*\b(init|sync)\b|"
            r"BASEBAND_GUARD_SETUP_SCRIPT\"( --cleanup)?(\s|$)")
        for name in ("build-gki.sh", "build-gki-6.6.sh"):
            text = (ROOT / name).read_text().replace("\\\n", " ")
            for number, line in enumerate(text.splitlines(), 1):
                code = line.split(" #", 1)[0].strip()
                if code.startswith(("#", "echo ", "printf ", "die ")) or not network.search(code):
                    continue
                with self.subTest(script=name, line=code[:80]):
                    self.assertRegex(code, r"\btimeout\b|--max-time")

    def test_every_bazel_call_runs_without_a_resident_server(self):
        """A Bazel server started outside resource_guard would stay resident and hold RAM after the build."""
        for number, line in enumerate((ROOT / "build-gki-6.6.sh").read_text().splitlines(), 1):
            if "tools/bazel " in line and not line.lstrip().startswith("#"):
                with self.subTest(line=number):
                    self.assertIn("tools/bazel --batch ", line)

    def test_the_suite_runs_the_export_tests_of_the_private_copy(self):
        """The gate runs this file only; the export tests reach it through load_tests."""
        if not (ROOT / "tests/test_export_public.py").is_file():
            self.skipTest("no export tests in this copy")

        def names(suite):
            for test in suite:
                yield from names(test) if isinstance(test, unittest.TestSuite) else [type(test).__name__]
        loaded = set(names(load_tests(unittest.defaultTestLoader, unittest.TestSuite(), None)))
        self.assertLessEqual({"ExportTests", "RealTreeTests"}, loaded)

    def test_both_scripts_build_usb_serial_and_iso_support_in(self):
        """6.6 also drops these drivers from the Kleaf module list, or the build looks for .ko files it does not make."""
        built_in = ("CONFIG_USB_SERIAL", "CONFIG_USB_SERIAL_FTDI_SIO", "CONFIG_USB_SERIAL_CP210X",
                    "CONFIG_USB_SERIAL_CH341", "CONFIG_ISO9660_FS", "CONFIG_JOLIET", "CONFIG_UDF_FS")
        for script, extra in (("build-gki.sh", ()), ("build-gki-6.6.sh", ("CONFIG_USB_ACM",))):
            text = (ROOT / script).read_text()
            loop = re.search(r"^ *for cfg in (CONFIG_USB_SERIAL .*); do set_config \"\$cfg\" y; done$", text, re.M)
            self.assertIsNotNone(loop, script)
            self.assertEqual(set(loop.group(1).split()), {*built_in, *extra}, script)
        block = text[text.index("for module in drivers/usb/class/cdc-acm.ko"):]
        block = block[:block.index("\ndone\n") + 6]
        with tempfile.TemporaryDirectory() as tmp:
            bzl = pathlib.Path(tmp) / "modules.bzl"
            keep = '_COMMON_GKI_MODULES_LIST = [\n    "drivers/net/usb/usbnet.ko",\n]\n'
            names = "".join(f'    "drivers/usb/{name}.ko",\n' for name in ("class/cdc-acm", "serial/ftdi_sio", "serial/usbserial"))
            run = ["bash", "-euo", "pipefail", "-c", block]
            bzl.write_text(keep.replace("]", names + "]"))
            self.assertEqual(subprocess.run(run, env={**os.environ, "COMMON_DIR": tmp}).returncode, 0)
            self.assertEqual(bzl.read_text(), keep)
            again = subprocess.run(run, env={**os.environ, "COMMON_DIR": tmp}, capture_output=True, text=True)
            self.assertNotEqual(again.returncode, 0)
            self.assertIn("cdc-acm.ko is not listed exactly once", again.stderr)

    def test_every_repository_patch_is_used(self):
        scripts = (ROOT / "build-gki.sh").read_text() + (ROOT / "build-gki-6.6.sh").read_text()
        for patch in (ROOT / "patches").rglob("*.patch"):
            self.assertIn(patch.name, scripts, patch)


class SusfsKallsymsDeclTests(Scratch):
    """SUSFS 58c8f25 symbol-hide loop on 6.6 (no p declared) and on 5.10 (p declared above it)."""
    TABLE = ("\t/* KernelSU / susfs symbols, will be removed in compile time when the feature is enabled. */\n"
             "\tstatic const char * const ksu_susfs_prefixes[] = {\n\t\t\"__ksu_is_allow_uid\",\n\t\tNULL\n\t};\n\n")
    LOOP = ("\tif (ksu_susfs_symbol_hide)\n\t\tfor (p = ksu_susfs_prefixes; *p; p++)\n"
            "\t\t\tif (!strncmp(name, *p, strlen(*p)))\n\t\t\t\treturn true;\n\n")
    HEAD = ("#include <stdbool.h>\n#include <string.h>\n#include <ctype.h>\nstatic int ksu_susfs_symbol_hide;\n"
            "static bool is_ignored_symbol(const char *name, char type)\n{\n")
    A15 = (HEAD + "\n" + TABLE + LOOP + "\tif (type == 'u' || type == 'n')\n\t\treturn true;\n\n"
           "\treturn toupper(type) == 'A';\n}\nint main(void) { return is_ignored_symbol(\"x\", 't'); }\n")
    A12 = (HEAD + "\n" + TABLE + "\tstatic const char * const ignored_symbols[] = {\n\t\t\"kallsyms_addresses\",\n"
           "\t\tNULL\n\t};\n\n\tconst char * const *p;\n\n" + LOOP + "\tfor (p = ignored_symbols; *p; p++)\n"
           "\t\tif (!strcmp(name, *p))\n\t\t\treturn true;\n\n\treturn type == 'u';\n}\n"
           "int main(void) { return is_ignored_symbol(\"x\", 't'); }\n")

    def run_tool(self, name, text):
        path = self.tmp / f"{name}.c"
        path.write_text(text)
        tool = subprocess.run([sys.executable, "-I", str(ROOT / "tools/susfs_kallsyms_decl.py"), str(path)],
                              capture_output=True, text=True)
        return tool, path

    def compiles(self, path):
        return subprocess.run(["cc", "-fsyntax-only", "-Werror", str(path)], capture_output=True, text=True)

    def test_6_6_loop_gets_its_declaration_and_compiles(self):
        raw = self.tmp / "raw.c"
        raw.write_text(self.A15)
        self.assertIn("undeclared", self.compiles(raw).stderr)
        tool, path = self.run_tool("a15", self.A15)
        self.assertEqual(tool.returncode, 0, tool.stderr)
        result = path.read_text()
        self.assertEqual(result.count("\tconst char * const *p;\n"), 1)
        self.assertLess(result.index("const char * const *p;"), result.index("for (p = ksu_susfs_prefixes"))
        self.assertEqual(self.compiles(path).returncode, 0, self.compiles(path).stderr)

    def test_declared_or_absent_loop_is_unchanged(self):
        plain = self.A15.replace(self.LOOP, "")
        for name, text in (("a12", self.A12), ("plain", plain)):
            with self.subTest(case=name):
                tool, path = self.run_tool(name, text)
                self.assertEqual(tool.returncode, 0, tool.stderr)
                self.assertEqual(path.read_text(), text)

    def test_fixed_upstream_is_left_alone(self):
        fixed = self.A15.replace(self.TABLE, self.TABLE + "\tconst char * const *p;\n\n")
        tool, path = self.run_tool("fixed", fixed)
        self.assertEqual(tool.returncode, 0, tool.stderr)
        self.assertEqual(path.read_text(), fixed)

    def test_an_unexpected_shape_stops_the_build(self):
        for name, text in (("twice", self.A15.replace(self.LOOP, self.LOOP + self.LOOP)),
                           ("late", self.A15.replace("\treturn toupper", "\tconst char * const *p;\n\treturn toupper"))):
            with self.subTest(case=name):
                tool, path = self.run_tool(name, text)
                self.assertNotEqual(tool.returncode, 0)
                self.assertIn("kallsyms.c shape changed", tool.stderr)
                self.assertEqual(path.read_text(), text)

    def test_build_gki_6_6_runs_it_after_the_susfs_patch(self):
        text = (ROOT / "build-gki-6.6.sh").read_text()
        susfs = text.index('apply_patch_exact "$COMMON_DIR" "$COMMON_DIR/50_add_susfs_in_gki-android15-6.6.patch"')
        decl = text.index('tools/susfs_kallsyms_decl.py" "$COMMON_DIR/scripts/kallsyms.c"')
        self.assertLess(susfs, decl)


class BakasuSusfsPatchTests(unittest.TestCase):
    """The BakaSU/SUSFS patches add no global function that nothing calls."""

    def test_every_added_global_function_has_a_caller(self):
        for patch in ("patches/android12-5.10-bakasu-susfs.patch", "patches/android15-6.6-bakasu-susfs.patch"):
            hunks = patch_hunks(patch)
            self.assertEqual(len(hunks), (ROOT / patch).read_text().count("\n@@ "))
            added = "".join(new for _, _, new in hunks)
            names = re.findall(r"^(?:int|void|bool|u32) (ksu_\w+)\(", added, re.M)
            self.assertTrue(names, patch)
            for name in names:
                with self.subTest(patch=patch, name=name):
                    calls = [line for line in added.splitlines() if re.search(rf"\b{name}\(", line)
                             and not re.match(rf"^(?:int|void|bool|u32|extern) ", line)]
                    self.assertTrue(calls, f"{name} is defined but never called")


def patch_new_file(patch, path):
    """The text of a file that `patch` creates, checked against its `@@ -0,0 +1,N @@` count."""
    lines = (ROOT / patch).read_text().splitlines()
    start = lines.index(f"diff --git a/{path} b/{path}")
    header = lines[start + 5]
    count = int(header.removeprefix("@@ -0,0 +1,").removesuffix(" @@"))
    body = []
    for line in lines[start + 6:]:
        if not line.startswith("+"):
            break
        body.append(line[1:])
    assert len(body) == count, f"{path}: hunk says {count} lines, has {len(body)}"
    return "\n".join(body) + "\n"


class AmneziawgJunkSpecTests(Scratch):
    """junk.c from the AmneziaWG patch, compiled against a user-space allocator that catches overruns and bad frees."""
    PATCH = "patches/amneziawg-v3.1.20260906-in-tree.patch"
    KSHIM = r"""
#pragma once
#define _DEFAULT_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef struct { int counter; } atomic_t;
#define atomic_read(a) ((a)->counter)
#define GFP_KERNEL 0
struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD(n) struct list_head n = { &(n), &(n) }
static inline void list_add(struct list_head *e, struct list_head *h)
{ e->next = h->next; e->prev = h; h->next->prev = e; h->next = e; }
static inline void list_del(struct list_head *e) { e->prev->next = e->next; e->next->prev = e->prev; }
#define list_entry(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define list_for_each_entry(pos, h, m) for (pos = list_entry((h)->next, __typeof__(*pos), m); \
    &pos->m != (h); pos = list_entry(pos->m.next, __typeof__(*pos), m))
#define list_for_each_entry_reverse(pos, h, m) for (pos = list_entry((h)->prev, __typeof__(*pos), m); \
    &pos->m != (h); pos = list_entry(pos->m.prev, __typeof__(*pos), m))
#define list_for_each_entry_safe(pos, n, h, m) for (pos = list_entry((h)->next, __typeof__(*pos), m), \
    n = list_entry(pos->m.next, __typeof__(*pos), m); &pos->m != (h); \
    pos = n, n = list_entry(n->m.next, __typeof__(*n), m))
struct mutex { int locked; };
#define mutex_lock(l) ((l)->locked++)
#define mutex_unlock(l) ((l)->locked--)
void *kmalloc(size_t n, int flags);
void *kzalloc(size_t n, int flags);
void kfree(const void *p);
char *kstrdup(const char *s, int flags);
void get_random_bytes(void *buf, size_t n);
u32 get_random_u32(void);
long long ktime_get_real_seconds(void);
int kstrtoint(const char *s, unsigned int base, int *res);
int kstrtou8(const char *s, unsigned int base, u8 *res);
"""
    SHIM = r"""
#include <kshim.h>
#include <limits.h>
#include <unistd.h>
#define PAD 4096
#define ZERO_SIZE_PTR ((void *)16)
struct blk { unsigned char *p; size_t n; };
static struct blk live[1024];
static int nlive, kstrdup_calls;
int fail_kstrdup_at;
static void die(const char *what) { printf("%s\n", what); fflush(stdout); _exit(3); }
static int intact(const struct blk *b)
{ for (size_t i = 0; i < PAD; i++) if (b->p[b->n + i] != 0xCB) return 0; return 1; }
void check_all(void) { for (int i = 0; i < nlive; i++) if (!intact(&live[i])) die("OVERFLOW"); }
void *kmalloc(size_t n, int flags)
{
    if (n > (1u << 24)) return NULL;
    if (!n) return ZERO_SIZE_PTR;
    unsigned char *p = malloc(n + PAD);
    memset(p, 0xA5, n);
    memset(p + n, 0xCB, PAD);
    live[nlive].p = p; live[nlive].n = n; nlive++;
    return p;
}
void *kzalloc(size_t n, int flags) { void *p = kmalloc(n, flags); if (p && p != ZERO_SIZE_PTR) memset(p, 0, n); return p; }
void kfree(const void *p)
{
    if (!p || p == ZERO_SIZE_PTR) return;
    for (int i = 0; i < nlive; i++)
        if (live[i].p == p) {
            if (!intact(&live[i])) die("OVERFLOW");
            free(live[i].p);
            live[i] = live[--nlive];
            return;
        }
    die("BADFREE");
}
char *kstrdup(const char *s, int flags)
{
    if (++kstrdup_calls == fail_kstrdup_at) return NULL;
    char *d = kmalloc(strlen(s) + 1, flags);
    if (d) strcpy(d, s);
    return d;
}
void get_random_bytes(void *buf, size_t n) { if (n > (1u << 24)) die("HUGE"); memset(buf, 0x5A, n); }
u32 get_random_u32(void) { return 7; }
long long ktime_get_real_seconds(void) { return 0x01020304; }
static int parse(const char *s, unsigned int base, long lo, long hi, long *res)
{
    char *end;
    errno = 0;
    long v = strtol(s, &end, base);
    if (end == s || (*end && strcmp(end, "\n"))) return -EINVAL;
    if (errno || v < lo || v > hi) return -ERANGE;
    *res = v;
    return 0;
}
int kstrtoint(const char *s, unsigned int base, int *res)
{ long v; int e = parse(s, base, INT_MIN, INT_MAX, &v); if (!e) *res = v; return e; }
int kstrtou8(const char *s, unsigned int base, u8 *res)
{ long v; int e = parse(s, base, 0, 255, &v); if (!e) *res = v; return e; }
"""
    MAIN = r"""
#include "junk.h"
#include "peer.h"
extern int fail_kstrdup_at;
void check_all(void);
int main(int argc, char **argv)
{
    static struct amn_jp_spec spec;
    struct amn_wg_peer peer = { { 0x0a0b0c0d } };
    if (argc > 2) fail_kstrdup_at = atoi(argv[2]);
    int rc = jp_spec_setup(&spec, argv[1]);
    if (!rc) jp_spec_applymods(&spec, &peer);
    check_all();
    printf("rc=%d size=%d mods=%d", rc, spec.pkt_size, spec.mods_size);
    for (int i = 0; !rc && i < spec.pkt_size; i++) printf("%s%02x", i ? "" : " pkt=", spec.pkt[i]);
    printf("\n");
    jp_spec_free(&spec);
    check_all();
    return 0;
}
"""

    def setUp(self):
        super().setUp()
        src = self.tmp / "src"
        (src / "linux").mkdir(parents=True)
        for name in ("junk.c", "junk.h"):
            (src / name).write_text(patch_new_file(self.PATCH, f"drivers/net/amneziawg/{name}"))
        (src / "kshim.h").write_text(self.KSHIM)
        for name in ("list", "mutex", "slab", "string", "random", "ktime"):
            (src / "linux" / f"{name}.h").write_text("#include <kshim.h>\n")
        (src / "messages.h").write_text("")
        (src / "peer.h").write_text("#include <kshim.h>\nstruct amn_wg_peer { atomic_t jp_packet_counter; };\n")
        (src / "shim.c").write_text(self.SHIM)
        (src / "main.c").write_text(self.MAIN)
        self.binary = self.tmp / "junk"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-fwrapv", "-ftrivial-auto-var-init=pattern", "-w",
                                "-I", str(src), "-o", str(self.binary),
                                *(str(src / name) for name in ("junk.c", "shim.c", "main.c"))],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)

    def spec(self, text, fail_kstrdup_at=0):
        run = subprocess.run([str(self.binary), text, str(fail_kstrdup_at)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout.strip()

    def test_a_valid_spec_is_laid_out_in_order(self):
        self.assertEqual(self.spec("<b 0xdeadbeef><c><t><r 2><rc 1><rd 1>"),
                         "rc=0 size=16 mods=5 pkt=deadbeef0a0b0c0d010203045a5a6837")

    def test_negative_tag_sizes_are_rejected(self):
        for text in ("<r 100><r -60>", "<rc 8><rc -4>", "<rd 8><rd -4>", "<r -1>"):
            with self.subTest(spec=text):
                self.assertEqual(self.spec(text), "rc=-22 size=0 mods=0")

    def test_sizes_that_wrap_or_exceed_a_packet_are_rejected(self):
        for text in ("<r 1431655766><r 1431655766><r 1431655766>", "<r 40000><r 40000>"):
            with self.subTest(spec=text):
                self.assertEqual(self.spec(text), "rc=-22 size=0 mods=0")
        self.assertEqual(self.spec("<b 0xff><r 65534>").split(" pkt=")[0], "rc=0 size=65535 mods=1")

    def test_a_failed_copy_of_the_spec_frees_nothing_it_did_not_allocate(self):
        self.assertEqual(self.spec("<r 4>", fail_kstrdup_at=1), "rc=-12 size=0 mods=0")
        self.assertEqual(self.spec("<r 4>", fail_kstrdup_at=2), "rc=-12 size=0 mods=0")



class AmneziawgBogusEndpointTests(Scratch):
    """The bogus endpoint prefix helpers of netlink.c from the AmneziaWG patch, compiled with a fixed random source."""
    HEAD = r"""
#include <arpa/inet.h>
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef uint32_t __be32;
static void strscpy(char *dst, const char *src, size_t n) { snprintf(dst, n, "%s", src); }
static int kstrtoint(const char *s, unsigned int base, int *res)
{
    char *end;
    long v = strtol(s, &end, base);
    if (end == s || *end || v < INT_MIN || v > INT_MAX) return -EINVAL;
    *res = v;
    return 0;
}
static int in4_pton(const char *s, int len, u8 *dst, int delim, const char **end)
{ return inet_pton(AF_INET, s, dst) == 1; }
static int in6_pton(const char *s, int len, u8 *dst, int delim, const char **end)
{ return inet_pton(AF_INET6, s, dst) == 1; }
static void get_random_bytes(void *buf, size_t n) { memset(buf, 0x5A, n); }
"""
    MAIN = r"""
int main(int argc, char **argv)
{
    u8 out[16];
    if (strchr(argv[1], ':')) {
        struct amn_ipv6_prefix prefix;
        if (parse_ipv6_prefix(argv[1], &prefix) || generate_ipv6_address_with_prefix(&prefix, out)) return 2;
    } else {
        struct amn_ipv4_prefix prefix;
        if (parse_ipv4_prefix(argv[1], &prefix) || generate_ipv4_address_with_prefix(&prefix, (__be32 *)out)) return 2;
    }
    for (int i = 0; i < (strchr(argv[1], ':') ? 16 : 4); i++) printf("%02x", out[i]);
    printf("\n");
    return 0;
}
"""

    def setUp(self):
        super().setUp()
        text = patch_new_file(AmneziawgJunkSpecTests.PATCH, "drivers/net/amneziawg/netlink.c")
        helpers = text[text.index("struct amn_ipv4_prefix {"):text.index("static int\nget_peer(")]
        source = self.tmp / "prefix.c"
        source.write_text(self.HEAD + helpers + self.MAIN)
        self.binary = self.tmp / "prefix"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-fwrapv", "-w", "-o", str(self.binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)

    def address(self, prefix):
        run = subprocess.run([str(self.binary), prefix], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout.strip()

    def test_ipv4_suffix_is_random_for_every_prefix_length(self):
        self.assertEqual(self.address("192.0.2.0/24"), "c000025a")
        self.assertEqual(self.address("192.0.2.7/32"), "c0000207")
        self.assertEqual(self.address("192.0.2.0/0"), "5a5a5a5a")

    def test_ipv6_keeps_the_prefix_bits_of_a_partial_byte(self):
        self.assertEqual(self.address("2001:db8::/32"), "20010db85a5a5a5a5a5a5a5a5a5a5a5a")
        self.assertEqual(self.address("2001:db8::/20"), "20010a5a5a5a5a5a5a5a5a5a5a5a5a5a")

class AmneziawgJunkPacketTests(Scratch):
    """The dummy junk packets of the handshake initiation in send.c from the AmneziaWG patch, with a canary allocator."""
    HEAD = r"""
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef u32 u16_range_t;
#define GFP_KERNEL 0
#define REKEY_TIMEOUT 5
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define READ_ONCE(x) (x)
#define mutex_lock(l) ((void)(l))
#define mutex_unlock(l) ((void)(l))
#define atomic_set(a, v) (*(a) = (v))
#define atomic_inc(a) ((*(a))++)
#define atomic64_read(a) (*(a))
#define atomic64_set(a, v) (*(a) = (v))
static void net_dbg_ratelimited(const char *fmt, ...) { }
static int u16_range_is_zero(u16_range_t r) { return r == 0; }
static u16 u16_range_lo(u16_range_t r) { return (u16)r; }
static int wg_birthdate_has_expired(u64 b, u16 t) { return 1; }
static u64 ktime_get_coarse_boottime_ns(void) { return 1; }
static u32 seq = 0x9e3779b9;
static u32 get_random_u32(void) { seq = seq * 1664525u + 1013904223u; return seq; }
static u32 get_random_u32_below(u32 ceil) { return get_random_u32() % ceil; }
static u32 get_random_u32_inclusive(u32 floor, u32 ceil) { return floor + get_random_u32_below(ceil - floor + 1); }
#define PAD 70000
static unsigned char *block;
static size_t block_len;
static int fail_alloc, raise_range;
static void *kzalloc(size_t n, int flags)
{
    if (fail_alloc)
        return NULL;
    block = malloc(n + PAD);
    memset(block, 0, n);
    memset(block + n, 0xCB, PAD);
    block_len = n;
    return block;
}
static void kfree(void *p)
{
    for (size_t i = 0; p && i < PAD; i++)
        if (block[block_len + i] != 0xCB) { printf("OVERFLOW\n"); fflush(stdout); _exit(3); }
    free(p);
}
static void get_random_bytes(void *buf, size_t n) { memset(buf, 0x5A, n); }
struct amn_jp_spec { int pkt_size; u8 *pkt; int lock; };
struct net_device { char name[16]; };
struct amn_wg_device { struct net_device *dev; u16_range_t rekey_timeout; struct amn_jp_spec ispecs[5]; u16 jc, jmin, jmax; };
struct sockaddr_x { int x; };
struct amn_wg_peer { struct amn_wg_device *device; u64 last_sent_handshake; u64 internal_id;
                     struct { struct sockaddr_x addr; } endpoint; u32 jp_packet_counter; };
struct amn_message_handshake_initiation { u8 bytes[148]; };
static void jp_spec_applymods(struct amn_jp_spec *s, struct amn_wg_peer *p) { }
static void wg_socket_send_buffer_to_peer(struct amn_wg_peer *p, void *buf, size_t len, u8 ds, int a, int b)
{
    if (len > block_len) { printf("PAST_BUFFER %zu > %zu\n", len, block_len); fflush(stdout); _exit(4); }
    printf("%zu ", len);
    fflush(stdout);
    if (raise_range) {
        p->device->jmin = 1000;
        p->device->jmax = 2000;
    }
}
"""
    MAIN = r"""
    return;
}
int main(int argc, char **argv)
{
    struct net_device dev = { "awg0" };
    struct amn_wg_device wg = { .dev = &dev, .jc = atoi(argv[1]), .jmin = atoi(argv[2]), .jmax = atoi(argv[3]) };
    struct amn_wg_peer peer = { .device = &wg };
    fail_alloc = argc > 4 && argv[4][0] == 'f';
    raise_range = argc > 4 && argv[4][0] == 'r';
    wg_packet_send_handshake_initiation(&peer);
    printf("done\n");
    return 0;
}
"""

    def setUp(self):
        super().setUp()
        text = patch_new_file(AmneziawgJunkSpecTests.PATCH, "drivers/net/amneziawg/send.c")
        start = text.index("static void wg_packet_send_handshake_initiation(struct amn_wg_peer *peer)\n{\n")
        end = text.index("\tif (wg_noise_handshake_create_initiation(", start)
        source = self.tmp / "junk_send.c"
        source.write_text(self.HEAD + text[start:end] + self.MAIN)
        self.binary = self.tmp / "junk_send"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(self.binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)

    def sizes(self, jc, jmin, jmax, mode="-"):
        run = subprocess.run([str(self.binary), str(jc), str(jmin), str(jmax), mode], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertTrue(run.stdout.endswith("done\n"), run.stdout)
        return [int(n) for n in run.stdout.split()[:-1]]

    def test_junk_packets_stay_within_jmin_and_jmax(self):
        sizes = self.sizes(8, 40, 70)
        self.assertEqual(len(sizes), 8)
        self.assertTrue(all(40 <= n <= 70 for n in sizes), sizes)

    def test_jmin_above_jmax_never_writes_past_the_buffer(self):
        sizes = self.sizes(8, 1000, 10)
        self.assertEqual(len(sizes), 8)
        self.assertTrue(all(n <= 10 for n in sizes), sizes)

    def test_no_junk_is_sent_when_the_buffer_cannot_be_allocated(self):
        self.assertEqual(self.sizes(8, 40, 70, "fail"), [])

    def test_a_range_raised_while_sending_does_not_grow_the_packets(self):
        sizes = self.sizes(8, 40, 70, "raise")
        self.assertEqual(len(sizes), 8)
        self.assertTrue(all(40 <= n <= 70 for n in sizes), sizes)

class AmneziawgUnknownPeerTests(Scratch):
    """The unknown-peer branch of wg_noise_handshake_consume_initiation in noise.c from the AmneziaWG patch."""
    HEAD = r"""
#include <stdio.h>
#include <string.h>
#define unlikely(x) (x)
#define net_dbg_skb_ratelimited(...) ((void)0)
struct amn_endpoint { int addr; };
struct sk_buff { int src; };
struct dev { const char *name; };
struct amn_wg_device { struct dev *dev; };
static int wg_socket_endpoint_from_skb(struct amn_endpoint *e, const struct sk_buff *skb)
{ e->addr = skb->src; return 0; }
static int sent;
static void wg_genl_mcast_peer_unknown(struct amn_wg_device *wg, const unsigned char *s, struct amn_endpoint *e)
{ sent = e->addr; }
static int unknown_peer(struct amn_wg_device *wg, void *peer, struct amn_endpoint *endpoint,
                        const unsigned char *s, struct sk_buff *skb)
{
"""
    MAIN = r"""
    return 0;
out:
    return 1;
}
int main(void)
{
    struct dev dev = { "awg0" };
    struct amn_wg_device wg = { &dev };
    struct amn_endpoint e;
    struct sk_buff skb = { 7 };
    unsigned char s[32] = { 0 };
    int rc = unknown_peer(&wg, NULL, &e, s, &skb);
    printf("%d %d ", rc, sent);
    fflush(stdout);
    sent = 0;
    rc = unknown_peer(&wg, NULL, NULL, s, &skb);
    printf("%d %d\n", rc, sent);
    return 0;
}
"""

    def test_an_unknown_peer_without_an_endpoint_buffer_is_dropped(self):
        text = patch_new_file(AmneziawgJunkSpecTests.PATCH, "drivers/net/amneziawg/noise.c")
        start = text.index("\tif (!peer) {\n", text.index("wg_noise_handshake_consume_initiation("))
        end = text.index("\t\tgoto out;\n\t}\n", start) + len("\t\tgoto out;\n\t}\n")
        source = self.tmp / "unknown_peer.c"
        source.write_text(self.HEAD + text[start:end] + self.MAIN)
        binary = self.tmp / "unknown_peer"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary)], capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stdout.strip()), (0, "1 7 1 0"))

class AmneziawgPrivateKeyTests(Scratch):
    """The private key branch of wg_set_device in netlink.c from the AmneziaWG patch, with recording stubs."""
    HEAD = r"""
#include <stdbool.h>
#include <stdio.h>
typedef unsigned char u8;
struct amn_wg_peer { struct amn_wg_peer *next; int id; };
struct identity { int lock; bool has_identity; };
struct amn_wg_device { struct identity static_identity; int dev; int cookie_checker; struct amn_wg_peer *peer_list; };
#define list_for_each_entry_safe(pos, n, head, member) \
    for (pos = *(head), n = pos ? pos->next : NULL; pos; pos = n, n = pos ? pos->next : NULL)
static int running;
static void say(const char *what, int id) { if (id) printf("%s%d ", what, id); else printf("%s ", what); }
static void down_write(int *l) { say("lock", 0); }
static void up_write(int *l) { say("unlock", 0); }
static int netif_running(int dev) { return running; }
static void wg_noise_set_static_identity_private_key(struct identity *s, const u8 *k) { s->has_identity = true; say("set", 0); }
static void wg_cookie_checker_precompute_device_keys(int *c) { say("cookie", 0); }
static void wg_noise_precompute_static_static(struct amn_wg_peer *p) { say("pre", p->id); }
static void wg_noise_expire_current_peer_keypairs(struct amn_wg_peer *p) { say("expire", p->id); }
static void wg_packet_send_staged_packets(struct amn_wg_peer *p) { say("send", p->id); }
static void set_key(struct amn_wg_device *wg, u8 *private_key)
{
    struct amn_wg_peer *peer, *temp;
    bool send_staged_packets;
"""
    MAIN = r"""
}
int main(int argc, char **argv)
{
    struct amn_wg_peer second = { NULL, 2 }, first = { &second, 1 };
    struct amn_wg_device wg = { .static_identity = { .has_identity = argv[1][0] == '1' }, .peer_list = &first };
    u8 key[32] = { 1 };
    running = argv[2][0] == '1';
    set_key(&wg, key);
    printf("\n");
    return 0;
}
"""

    def setUp(self):
        super().setUp()
        text = patch_new_file(AmneziawgJunkSpecTests.PATCH, "drivers/net/amneziawg/netlink.c")
        branch = text.index("u8 *private_key = nla_data(info->attrs[WGDEVICE_A_PRIVATE_KEY]);")
        start = text.index("\t\tdown_write(&wg->static_identity.lock);\n", branch)
        end = text.index("\t\tup_write(&wg->static_identity.lock);\n", start) + len("\t\tup_write(&wg->static_identity.lock);\n")
        source = self.tmp / "private_key.c"
        source.write_text(self.HEAD + text[start:end] + self.MAIN)
        self.binary = self.tmp / "private_key"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(self.binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)

    def calls(self, had_key, running):
        run = subprocess.run([str(self.binary), had_key, running], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.split()

    def test_the_first_private_key_sends_the_staged_packets_of_every_peer(self):
        self.assertEqual(self.calls("0", "1"), ["lock", "set", "cookie", "pre1", "expire1", "send1",
                                                "pre2", "expire2", "send2", "unlock"])

    def test_a_replaced_key_or_a_down_device_sends_nothing(self):
        quiet = ["lock", "set", "cookie", "pre1", "expire1", "pre2", "expire2", "unlock"]
        self.assertEqual(self.calls("1", "1"), quiet)
        self.assertEqual(self.calls("0", "0"), quiet)

def fuse_bpf_slice(start, end):
    """Text of backing.c from the FUSE-BPF patch, from `start` up to (not including) `end`, or to its end."""
    text = patch_new_file("patches/android12-5.10-fuse-bpf-v1.1-backport.patch", "fs/fuse/backing.c")
    first = text.index(start)
    return text[first:] if end is None else text[first:text.index(end, first)]


def fuse_bpf_macro():
    """The fuse_bpf_backing macro that the FUSE-BPF patch adds to fuse_i.h."""
    lines = (ROOT / "patches/android12-5.10-fuse-bpf-v1.1-backport.patch").read_text().splitlines()
    first = lines.index("+#define fuse_bpf_backing(inode, io, initialize, backing, finalize,\t\\")
    last = lines.index("+})", first)
    return "\n".join(line[1:] for line in lines[first:last + 1]) + "\n"


class FuseCode:
    """Where the FUSE-BPF tests take their code: the 5.10 backport by default."""
    SLICE = staticmethod(lambda start, end: fuse_bpf_slice(start, end))
    MACRO = staticmethod(lambda: fuse_bpf_macro())
    POST = staticmethod(lambda first, last: fuse_bpf_post_image(first, last))


FUSE_BPF_SHIM = r"""
#define _GNU_SOURCE
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
#define GFP_KERNEL 0
#define PAGE_SIZE 4096UL
#define ENOMEM 12
#define EIO 5
#define EINVAL 22
#define EPERM 1
#define ENOSYS 38
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
static inline void *ERR_PTR(long e) { return (void *)e; }
static inline long PTR_ERR(const void *p) { return (long)p; }
static inline bool IS_ERR(const void *p) { return (unsigned long)p >= (unsigned long)-4095; }
struct fuse_bpf_in_arg { uint32_t size; uint32_t padding; const void *value; const void *end_offset; };
struct fuse_bpf_arg { uint32_t size; uint32_t padding; void *value; void *end_offset; };
#define FUSE_BPF_FORCE (1 << 0)
#define FUSE_BPF_OUT_ARGVAR (1 << 6)
struct fuse_bpf_args { uint64_t nodeid; uint32_t opcode; uint32_t error_in; uint32_t in_numargs;
                       uint32_t out_numargs; uint32_t flags; uint32_t padding;
                       struct fuse_bpf_in_arg in_args[5]; struct fuse_bpf_arg out_args[3]; };
#define FUSE_BPF_USER_FILTER 1
#define FUSE_BPF_BACKING 2
#define FUSE_BPF_POST_FILTER 4
#define FUSE_PREFILTER 0x10000
#define FUSE_POSTFILTER 0x20000
#define FUSE_READDIR 28
struct fuse_err_ret { void *result; bool ret; };
struct bpf_prog { int unused; };
struct super_block;
struct inode { struct super_block *i_sb; };
struct fuse_mount { int unused; };
struct fuse_inode { struct inode inode; struct inode *backing_inode; struct bpf_prog *bpf; u64 nodeid; };
static struct fuse_inode *get_fuse_inode(struct inode *i) { return (struct fuse_inode *)i; }
static struct fuse_mount the_mount;
static struct fuse_mount *get_fuse_mount(struct inode *i) { return &the_mount; }
static bool fuse_lock_inode(struct inode *i) { return false; }
static void fuse_unlock_inode(struct inode *i, bool l) { }
static int prefilter_flags, postfilter_flags, request_error;
static int fuse_bpf_run(struct bpf_prog *prog, struct fuse_bpf_args *fa)
{ return (fa->opcode & 0x30000) == 0x20000 ? postfilter_flags : prefilter_flags; }
static ssize_t (*daemon)(struct fuse_bpf_args *fa);
static ssize_t fuse_bpf_simple_request(struct fuse_mount *fm, struct fuse_bpf_args *fa)
{ return daemon ? daemon(fa) : request_error; }
static int pages, stale_page;
static unsigned long __get_free_page(int gfp)
{
    u8 *page = malloc(PAGE_SIZE);
    pages++;
    if (stale_page) {
        for (size_t at = 0; at + 32 <= PAGE_SIZE; at += 32) {
            u64 ino = 9, off = 99; u32 len = 5, type = 8;
            memcpy(page + at, &ino, 8); memcpy(page + at + 8, &off, 8);
            memcpy(page + at + 16, &len, 4); memcpy(page + at + 20, &type, 4);
            memcpy(page + at + 24, "STALE", 5);
        }
    } else {
        memset(page, 0, PAGE_SIZE);
    }
    return (unsigned long)page;
}
static unsigned long get_zeroed_page(int gfp)
{
    u8 *page = (u8 *)__get_free_page(gfp);
    memset(page, 0, PAGE_SIZE);
    return (unsigned long)page;
}
static void free_page(unsigned long page) { if (page) { pages--; free((void *)page); } }
"""


class FuseBpfReaddirTests(FuseCode, Scratch):
    """Readdir from backing.c of the FUSE-BPF patch, run through the patch's fuse_bpf_backing macro."""
    HEAD = r"""
#define FUSE_NAME_MAX 1024
struct fuse_read_in { u64 fh; u64 offset; u32 size; u32 read_flags; u64 lock_owner; u32 flags; u32 padding; };
struct fuse_read_out { u64 offset; u32 again; u32 padding; };
struct fuse_read_io { struct fuse_read_in fri; struct fuse_read_out fro; };
struct fuse_dirent { u64 ino; u64 off; u32 namelen; u32 type; char name[]; };
#define FUSE_NAME_OFFSET offsetof(struct fuse_dirent, name)
#define FUSE_DIRENT_ALIGN(x) (((x) + sizeof(u64) - 1) & ~(sizeof(u64) - 1))
#define FUSE_DIRENT_SIZE(d) FUSE_DIRENT_ALIGN(FUSE_NAME_OFFSET + (d)->namelen)
struct dir_context;
typedef int (*filldir_t)(struct dir_context *, const char *, int, loff_t, u64, unsigned int);
struct dir_context { filldir_t actor; loff_t pos; };
struct file { void *private_data; loff_t f_pos; };
struct fuse_file { u64 nodeid; u64 fh; struct file *backing_file; };
static int emit_room = -1;
static bool dir_emit(struct dir_context *ctx, const char *name, int len, u64 ino, unsigned type)
{
    if (emit_room == 0)
        return false;
    if (emit_room > 0)
        emit_room--;
    printf("%.*s ", len, name);
    return true;
}
static int iterate_dir(struct file *dir, struct dir_context *ctx)
{
    ctx->actor(ctx, "alpha", 5, 0, 11, 8);
    ctx->actor(ctx, "beta", 4, 1, 12, 8);
    ctx->pos = 2;
    return 0;
}
"""
    MAIN = r"""
int main(int argc, char **argv)
{
    struct bpf_prog prog;
    struct inode backing;
    struct fuse_inode dir = { .backing_inode = &backing, .bpf = &prog };
    struct file backing_dir = { 0 };
    struct fuse_file ff = { .fh = 77, .backing_file = &backing_dir };
    struct file file = { .private_data = &ff };
    struct dir_context ctx = { .pos = 0 };
    bool force_again = false, allow_force;
    struct fuse_err_ret fer;
    prefilter_flags = atoi(argv[1]);
    postfilter_flags = atoi(argv[2]);
    request_error = atoi(argv[3]);
    if (argc > 4)
        emit_room = atoi(argv[4]);
    stale_page = 1;
    fer = fuse_bpf_backing(&dir.inode, struct fuse_read_io, fuse_readdir_initialize, fuse_readdir_backing,
                           fuse_readdir_finalize, &file, &ctx, &force_again, &allow_force, false);
    printf("| ret=%d result=%ld pos=%lld pages=%d\n", fer.ret, PTR_ERR(fer.result), ctx.pos, pages);
    if (argc > 4)
        printf("backing pos=%lld\n", backing_dir.f_pos);
    return 0;
}
"""

    def setUp(self):
        super().setUp()
        source = self.tmp / "readdir.c"
        source.write_text(FUSE_BPF_SHIM + self.HEAD + self.MACRO()
                          + self.SLICE("int fuse_readdir_initialize(", "int fuse_access_initialize(") + self.MAIN)
        self.binary = self.tmp / "readdir"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(self.binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)

    def readdir(self, prefilter, postfilter=0, request=0, *room):
        run = subprocess.run([str(self.binary), str(prefilter), str(postfilter), str(request), *map(str, room)],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_a_backed_readdir_emits_the_backing_entries(self):
        self.assertEqual(self.readdir(2), "alpha beta | ret=1 result=0 pos=2 pages=0")

    def test_a_denied_readdir_returns_the_program_error_and_emits_nothing(self):
        self.assertEqual(self.readdir(-1), "| ret=1 result=-1 pos=0 pages=0")

    def test_a_failed_postfilter_request_emits_no_stale_page_content(self):
        self.assertNotIn("STALE", self.readdir(2 | 4, 1, -38))

    def test_a_full_caller_buffer_resumes_at_the_entry_it_did_not_take(self):
        self.assertEqual(self.readdir(2, 0, 0, 1), "alpha | ret=1 result=0 pos=1 pages=0\nbacking pos=1")

    def test_a_caller_buffer_too_small_for_one_entry_fails_without_moving(self):
        self.assertEqual(self.readdir(2, 0, 0, 0), "| ret=1 result=-22 pos=0 pages=0\nbacking pos=0")

    REQUEST = r"""
#define FUSE_MAX_IN_ARGS 5
#define FUSE_MAX_OUT_ARGS 3
struct fuse_in_arg { unsigned size; const void *value; };
struct fuse_arg { unsigned size; void *value; };
struct fuse_args { uint64_t nodeid; uint32_t opcode; uint32_t error_in; unsigned short in_numargs;
                   unsigned short out_numargs; bool force:1; bool out_argvar:1;
                   struct fuse_in_arg in_args[FUSE_MAX_IN_ARGS]; struct fuse_arg out_args[FUSE_MAX_OUT_ARGS]; };
static ssize_t fuse_simple_request(struct fuse_mount *fm, struct fuse_args *args) { return request_error; }
"""

    def daemon_readdir(self, prefilter, request):
        """Readdir whose daemon requests go through the patch's own fuse_bpf_simple_request."""
        stub = ("static ssize_t fuse_bpf_simple_request(struct fuse_mount *fm, struct fuse_bpf_args *fa)\n"
                "{ return daemon ? daemon(fa) : request_error; }")
        self.assertIn(stub, FUSE_BPF_SHIM)
        real = self.SLICE("ssize_t fuse_bpf_simple_request(struct fuse_mount *fm,", None)
        source = self.tmp / "readdir-request.c"
        source.write_text(FUSE_BPF_SHIM.replace(stub, "ssize_t fuse_bpf_simple_request(struct fuse_mount *fm, "
                                                      "struct fuse_bpf_args *fa);")
                          + self.REQUEST + real + self.HEAD + self.MACRO()
                          + self.SLICE("int fuse_readdir_initialize(", "int fuse_access_initialize(") + self.MAIN)
        binary = self.tmp / "readdir-request"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary), str(prefilter), "0", str(request)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_a_readdir_left_to_the_daemon_frees_its_page(self):
        self.assertEqual(self.daemon_readdir(0, 0), "| ret=0 result=0 pos=0 pages=0")

    def test_a_readdir_the_daemon_prefilters_and_answers_frees_its_page(self):
        self.assertEqual(self.daemon_readdir(1, 0), "| ret=0 result=0 pos=0 pages=0")

    def test_a_failed_prefilter_request_frees_the_readdir_page(self):
        self.assertEqual(self.daemon_readdir(1 | 2, -5), "| ret=1 result=-5 pos=0 pages=0")

    def test_a_backed_readdir_through_the_daemon_frees_its_page_once(self):
        self.assertEqual(self.daemon_readdir(1 | 2, 0), "alpha beta | ret=1 result=0 pos=2 pages=0")

class FuseBpfStatfsTests(FuseCode, Scratch):
    """Statfs from backing.c of the FUSE-BPF patch, with a daemon that answers like fs/fuse/dev.c copy_out_args."""
    HEAD = r"""
#define FUSE_STATFS 17
#define EBADF 9
struct fuse_kstatfs { u64 blocks, bfree, bavail, files, ffree; u32 bsize, namelen, frsize, padding, spare[6]; };
struct fuse_statfs_out { struct fuse_kstatfs st; };
struct kstatfs { long f_type; u64 f_blocks; };
struct dentry { struct inode *d_inode; };
struct path { struct dentry *dentry; };
#define FUSE_SUPER_MAGIC 0x65735546
static struct inode *d_inode(struct dentry *d) { return d->d_inode; }
static u64 get_node_id(struct inode *i) { return 1; }
static struct dentry backing_dentry;
static void get_fuse_backing_path(struct dentry *d, struct path *p) { p->dentry = &backing_dentry; }
static void path_put(struct path *p) { }
static int vfs_statfs(struct path *p, struct kstatfs *buf) { buf->f_blocks = 100; return 0; }
static void convert_statfs_to_fuse(struct fuse_kstatfs *st, struct kstatfs *buf) { st->blocks = buf->f_blocks; }
static void convert_fuse_statfs(struct kstatfs *buf, struct fuse_kstatfs *st) { buf->f_blocks = st->blocks; }
static ssize_t reply(struct fuse_bpf_args *fa)
{
    struct fuse_statfs_out out = { .st.blocks = 42 };
    if (fa->out_numargs != 1 || fa->out_args[0].size != sizeof(out))
        return -EINVAL;
    memcpy(fa->out_args[0].value, &out, sizeof(out));
    return 0;
}
"""
    MAIN = r"""
int main(void)
{
    struct bpf_prog prog;
    struct inode backing;
    struct fuse_inode root = { .backing_inode = &backing, .bpf = &prog };
    struct dentry dentry = { &root.inode };
    struct kstatfs buf = { 0 };
    struct fuse_err_ret fer;
    prefilter_flags = FUSE_BPF_BACKING | FUSE_BPF_POST_FILTER;
    postfilter_flags = FUSE_BPF_USER_FILTER;
    daemon = reply;
    fer = fuse_bpf_backing(&root.inode, struct fuse_statfs_out, fuse_statfs_initialize, fuse_statfs_backing,
                           fuse_statfs_finalize, &dentry, &buf);
    printf("%ld %llu\n", PTR_ERR(fer.result), (unsigned long long)buf.f_blocks);
    return 0;
}
"""

    def test_a_daemon_postfilter_answer_reaches_the_caller(self):
        source = self.tmp / "statfs.c"
        source.write_text(FUSE_BPF_SHIM + self.HEAD + self.MACRO()
                          + self.SLICE("int fuse_statfs_initialize(", "int fuse_get_link_initialize(") + self.MAIN)
        binary = self.tmp / "statfs"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary)], capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stdout.strip()), (0, "0 42"))

class FuseBpfGetattrTests(FuseCode, Scratch):
    """Getattr from backing.c of the FUSE-BPF patch, with finalize_attr from its fuse_i.h, run through its macro."""
    INODE = "struct inode { struct super_block *i_sb; };"
    HEAD = r"""
#define FUSE_GETATTR 3
#define EACCES 13
#define S_IFMT 0170000
#define S_IFREG 0100000
#define S_ISREG(m) (((m) & S_IFMT) == S_IFREG)
#define fuse_get_attr_version(fc) 7
struct fuse_conn { bool writeback_cache; int user_ns; };
static struct fuse_conn the_conn;
static struct fuse_conn *get_fuse_conn(struct inode *i) { return &the_conn; }
struct fuse_attr { u64 ino, size, blocks, atime, mtime, ctime;
                   u32 atimensec, mtimensec, ctimensec, mode, nlink, uid, gid, rdev, blksize, flags; };
struct fuse_attr_out { u64 attr_valid; u32 attr_valid_nsec; u32 dummy; struct fuse_attr attr; };
struct fuse_getattr_in { u32 getattr_flags; u32 dummy; u64 fh; };
struct fuse_getattr_io { struct fuse_getattr_in fgi; struct fuse_attr_out fao; };
struct kstat { u64 ino; unsigned mode, nlink; int uid, gid; struct timespec64 atime, mtime, ctime;
               long long size; u64 blocks; u32 blksize; };
struct dentry { struct inode *d_inode; };
struct path { struct dentry *dentry; };
struct fuse_dentry { struct path backing_path; };
static struct dentry backing_dentry;
static struct fuse_dentry the_fuse_dentry = { { &backing_dentry } };
static struct fuse_dentry *get_fuse_dentry(const struct dentry *d) { return &the_fuse_dentry; }
static u64 get_node_id(struct inode *i) { return 1; }
static long long i_size_read(struct inode *i) { return 0; }
static int from_kuid(int ns, int id) { return id; }
#define from_kgid from_kuid
static unsigned ilog2(u32 v) { unsigned b = 0; while (v >>= 1) b++; return b; }
static int getattr_error, bad;
static int vfs_getattr(struct path *p, struct kstat *stat, u32 mask, unsigned flags)
{
    if (getattr_error)
        return getattr_error;
    stat->mode = 0100644; stat->nlink = 1; stat->size = 10; stat->blksize = 4096;
    return 0;
}
static bool fuse_invalid_attr(struct fuse_attr *attr) { return !(attr->mode & S_IFMT); }
static void fuse_make_bad(struct inode *i) { bad = 1; }
static u64 attr_timeout(struct fuse_attr_out *o) { return 0; }
static void fuse_change_attributes(struct inode *i, struct fuse_attr *a, u64 t, u64 v) { }
static void fuse_fillattr(struct inode *i, struct fuse_attr *a, struct kstat *s) { s->size = a->size; }
"""
    MAIN = r"""
int main(int argc, char **argv)
{
    struct bpf_prog prog;
    struct super_block sb = { 12 };
    struct inode backing = { .i_sb = &sb, .i_mode = 0100644 };
    struct fuse_inode file = { .inode = { .i_sb = &sb, .i_mode = 0100644 }, .backing_inode = &backing, .bpf = &prog };
    struct dentry entry = { &file.inode };
    struct kstat stat = { 0 };
    struct fuse_err_ret fer;
    backing_dentry.d_inode = &backing;
    prefilter_flags = FUSE_BPF_BACKING;
    getattr_error = atoi(argv[1]);
    fer = fuse_bpf_backing(&file.inode, struct fuse_getattr_io, fuse_getattr_initialize, fuse_getattr_backing,
                           fuse_getattr_finalize, &entry, &stat, 0, 0);
    printf("ret=%d result=%ld bad=%d size=%lld\n", fer.ret, PTR_ERR(fer.result), bad, stat.size);
    return 0;
}
"""

    def getattr(self, error):
        self.assertIn(self.INODE, FUSE_BPF_SHIM)
        shim = FUSE_BPF_SHIM.replace(self.INODE, "struct timespec64 { long long tv_sec; long tv_nsec; };\n"
                                     "struct super_block { unsigned s_blocksize_bits; };\n"
                                     "struct inode { struct super_block *i_sb; unsigned i_mode;"
                                     " struct timespec64 i_mtime, i_ctime; };")
        source = self.tmp / "getattr.c"
        source.write_text(shim + self.HEAD
                          + self.POST("static inline int finalize_attr(struct inode *inode, struct fuse_attr_out *outarg,", "}")
                          + self.MACRO() + self.SLICE("int fuse_getattr_initialize(", "static void fattr_to_iattr(")
                          + self.MAIN)
        binary = self.tmp / "getattr"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary), str(error)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_a_backed_getattr_fills_the_attributes(self):
        self.assertEqual(self.getattr(0), "ret=1 result=0 bad=0 size=10")

    def test_a_failed_backing_getattr_returns_its_error_and_keeps_the_inode_good(self):
        self.assertEqual(self.getattr(-13), "ret=1 result=-13 bad=0 size=0")

class FuseBpfHandleBackingTests(FuseCode, Scratch):
    """fuse_handle_backing from backing.c of the FUSE-BPF patch on a cached inode that a second lookup changes at
    the same time: the stub iput runs the second call once, where a preempted caller would let it run."""
    HEAD = r"""
#include <stdint.h>
#include <stdio.h>
#define EINVAL 22
#define FUSE_ACTION_KEEP 0
#define FUSE_ACTION_REMOVE 1
#define FUSE_ACTION_REPLACE 2
#define xchg(p, v) __atomic_exchange_n((p), (v), __ATOMIC_SEQ_CST)
static inline long PTR_ERR(const void *p) { return (long)p; }
static inline int IS_ERR(const void *p) { return (unsigned long)p >= (unsigned long)-4095; }
struct inode { int refs; };
struct path { int refs; };
struct file { struct inode *f_inode; struct path f_path; };
struct fuse_entry_bpf_out { uint64_t backing_action, backing_fd, bpf_action, bpf_fd; };
struct fuse_entry_bpf { struct fuse_entry_bpf_out out; struct file *backing_file; struct file *bpf_file; };
int fuse_handle_backing(struct fuse_entry_bpf *feb, struct inode **backing_inode, struct path *backing_path);
static struct fuse_entry_bpf *racer;
static struct inode **racer_slot;
static struct path racer_path;
static void ihold(struct inode *i) { i->refs++; }
static void iput(struct inode *i)
{
    if (!i)
        return;
    if (racer) {
        struct fuse_entry_bpf *second = racer;
        racer = NULL;
        fuse_handle_backing(second, racer_slot, &racer_path);
    }
    i->refs--;
}
static void path_get(struct path *p) { }
static void path_put(struct path *p) { }
static void path_put_init(struct path *p) { }
"""
    MAIN = r"""
int main(void)
{
    struct inode old = { 2 }, first = { 1 }, second = { 1 };
    struct file first_file = { &first }, second_file = { &second };
    struct fuse_entry_bpf a = { .out.backing_action = FUSE_ACTION_REPLACE, .backing_file = &first_file };
    struct fuse_entry_bpf b = { .out.backing_action = FUSE_ACTION_REPLACE, .backing_file = &second_file };
    struct inode *slot = &old;
    struct path path = { 0 };
    racer = &b;
    racer_slot = &slot;
    fuse_handle_backing(&a, &slot, &path);
    printf("old=%d first=%d second=%d slot=%s\n", old.refs, first.refs, second.refs,
           slot == &first ? "first" : slot == &second ? "second" : "other");
    return 0;
}
"""

    def test_two_replacements_of_a_shared_backing_inode_put_each_old_inode_once(self):
        source = self.tmp / "handle-backing.c"
        source.write_text(self.HEAD + self.SLICE("int fuse_handle_backing(", "int fuse_handle_bpf_prog(") + self.MAIN)
        binary = self.tmp / "handle-backing"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary)], capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stdout.strip()), (0, "old=1 first=1 second=2 slot=second"))

class FuseBpfCreateNodeTests(FuseCode, Scratch):
    """mknod and symlink from backing.c of the FUSE-BPF patch, against a recording fuse_iget_backing."""
    HEAD = r"""
typedef unsigned short umode_t;
#define EBADF 9
#define I_MUTEX_PARENT 1
#define unlikely(x) (x)
struct fuse_mknod_in { u32 mode; u32 rdev; u32 umask; u32 padding; };
struct qstr { const char *name; u32 len; };
struct dentry { struct inode *d_inode; void *d_fsdata; struct qstr d_name; struct dentry *d_parent; };
struct path { void *mnt; struct dentry *dentry; };
struct fuse_dentry { struct path backing_path; struct bpf_prog *bpf; };
struct super_block { int unused; };
static struct fuse_dentry *get_fuse_dentry(struct dentry *d) { return d->d_fsdata; }
static void get_fuse_backing_path(struct dentry *d, struct path *p) { *p = get_fuse_dentry(d)->backing_path; }
static void path_put(struct path *p) { }
static void inode_lock_nested(struct inode *i, int c) { }
static void inode_unlock(struct inode *i) { }
#define IS_POSIXACL(i) 0
static dev_t new_decode_dev(u32 d) { return d; }
static struct inode created;
static int vfs_mknod(struct inode *dir, struct dentry *d, umode_t mode, dev_t dev) { d->d_inode = &created; return 0; }
static int vfs_symlink(struct inode *dir, struct dentry *d, const char *link) { d->d_inode = &created; return 0; }
static bool d_really_is_negative(struct dentry *d) { return !d->d_inode; }
static bool d_unhashed(struct dentry *d) { return false; }
static struct fuse_inode dir_fi, new_fi;
static int no_inode;
static struct inode *fuse_iget_backing(struct super_block *sb, u64 nodeid, struct inode *backing)
{
    if (no_inode)
        return NULL;
    if (nodeid == dir_fi.nodeid && backing == dir_fi.backing_inode)
        return &dir_fi.inode;
    new_fi.backing_inode = backing;
    return &new_fi.inode;
}
static struct inode *instantiated;
static void d_instantiate(struct dentry *d, struct inode *i) { instantiated = i; }
static void bpf_prog_put(struct bpf_prog *p) { }
static struct fuse_inode old_fi;
static int holds;
static void ihold(struct inode *i) { holds++; }
static int vfs_mkdir(struct inode *dir, struct dentry *d, umode_t mode) { d->d_inode = &created; return 0; }
static int vfs_link(struct dentry *old, struct inode *dir, struct dentry *d, void *delegated) { d->d_inode = &created; return 0; }
static struct dentry *lookup_one_len(const char *name, struct dentry *base, int len) { return NULL; }
static struct dentry *dget_parent(struct dentry *d) { return d->d_parent; }
static void dput(struct dentry *d) { }
static struct inode *d_inode(struct dentry *d) { return d->d_inode; }
struct fuse_mkdir_in { u32 mode; u32 umask; };
"""
    MAIN = r"""
int main(int argc, char **argv)
{
    static struct bpf_prog dir_prog, entry_prog;
    static struct inode dir_backing;
    static struct super_block sb;
    struct dentry backing_entry = { 0 };
    struct fuse_dentry fd = { .backing_path = { NULL, &backing_entry }, .bpf = &entry_prog };
    struct dentry entry = { .d_fsdata = &fd, .d_name = { "node", 4 } };
    struct fuse_mknod_in fmi = { .mode = 0020644 };
    struct fuse_bpf_args fa = { .in_args[0].value = &fmi };
    int err;
    dir_fi.nodeid = 5;
    dir_fi.backing_inode = &dir_backing;
    dir_fi.bpf = &dir_prog;
    dir_fi.inode.i_sb = &sb;
    struct dentry backing_parent = { &dir_backing };
    struct dentry old_backing = { &created };
    struct fuse_dentry old_fd = { .backing_path = { NULL, &old_backing } };
    struct dentry old = { .d_inode = &old_fi.inode, .d_fsdata = &old_fd };
    backing_entry.d_parent = &backing_parent;
    no_inode = argc > 2;
    if (!strcmp(argv[1], "mkdir"))
        err = fuse_mkdir_backing(&fa, &dir_fi.inode, &entry, 0040755);
    else if (!strcmp(argv[1], "mknod"))
        err = fuse_mknod_backing(&fa, &dir_fi.inode, &entry, 0020644, 0);
    else if (argv[1][0] == 'l')
        err = fuse_link_backing(&fa, &old, &dir_fi.inode, &entry);
    else
        err = fuse_symlink_backing(&fa, &dir_fi.inode, &entry, "target", 7);
    if (argv[1][0] == 'l') {
        printf("%d %s holds=%d\n", err, instantiated == &old_fi.inode ? "linked" : "other", holds);
        return 0;
    }
    if (no_inode) {
        printf("%d %s\n", err, instantiated ? "instantiated" : "none");
        return 0;
    }
    printf("%d %s %s %s\n", err,
           instantiated == &new_fi.inode ? "new" : instantiated == &dir_fi.inode ? "dir" : "none",
           get_fuse_inode(instantiated)->backing_inode == &created ? "created" : "other",
           get_fuse_inode(instantiated)->bpf == &entry_prog ? "entry-prog" : "other-prog");
    return 0;
}
"""

    def create(self, kind, *extra):
        source = self.tmp / "create.c"
        source.write_text(FUSE_BPF_SHIM + self.HEAD
                          + self.SLICE("int fuse_mknod_backing(", "void *fuse_mknod_finalize(")
                          + self.SLICE("int fuse_mkdir_backing(", "void *fuse_mkdir_finalize(")
                          + self.SLICE("int fuse_link_backing(", "void *fuse_link_finalize(")
                          + self.SLICE("int fuse_symlink_backing(", "void *fuse_symlink_finalize(") + self.MAIN)
        binary = self.tmp / "create"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary), kind, *extra], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_mknod_instantiates_the_created_node_with_the_entry_program(self):
        self.assertEqual(self.create("mknod"), "0 new created entry-prog")

    def test_link_instantiates_the_linked_inode(self):
        self.assertEqual(self.create("link"), "0 linked holds=1")

    def test_symlink_instantiates_the_created_link_with_the_entry_program(self):
        self.assertEqual(self.create("symlink"), "0 new created entry-prog")

    def test_a_failed_inode_lookup_fails_the_create_without_instantiating(self):
        for kind in ("mkdir", "mknod", "symlink"):
            with self.subTest(kind):
                self.assertEqual(self.create(kind, "no-inode"), "-5 none")

class FuseBpfOpenTests(FuseCode, Scratch):
    """fuse_open_backing from backing.c of the FUSE-BPF patch, with a counting fuse_file allocator."""
    HEAD = r"""
#define O_ACCMODE 3
#define O_RDONLY 0
#define O_WRONLY 1
#define O_RDWR 2
#define MAY_READ 4
#define MAY_WRITE 2
struct dentry { void *d_fsdata; };
struct path { void *mnt; struct dentry *dentry; };
struct file { void *private_data; struct path f_path; unsigned f_flags; };
struct fuse_dentry { struct path backing_path; };
struct fuse_file { struct file *backing_file; u64 fh, nodeid; };
struct fuse_open_in { u32 flags; u32 open_flags; };
struct fuse_open_out { u64 fh; u32 open_flags; u32 padding; };
struct fuse_open_io { struct fuse_open_in foi; struct fuse_open_out foo; };
#define FUSE_OPEN 14
#define FUSE_OPENDIR 27
#define O_CREAT 0100
#define O_EXCL 0200
#define O_NOCTTY 0400
static int puts_done;
static void fput(struct file *f) { puts_done++; }
static struct fuse_dentry *get_fuse_dentry(struct dentry *d) { return d->d_fsdata; }
static int live, permission;
static struct fuse_file *fuse_file_alloc(struct fuse_mount *fm) { live++; return calloc(1, sizeof(struct fuse_file)); }
static void fuse_file_free(struct fuse_file *ff) { live--; free(ff); }
static int inode_permission(struct inode *i, int mask) { return permission; }
static struct file opened;
static void *current_cred(void) { return NULL; }
static struct file *dentry_open(const struct path *p, int flags, void *cred) { return &opened; }
"""
    MAIN = r"""
int main(int argc, char **argv)
{
    struct inode backing;
    struct fuse_inode fi = { .backing_inode = &backing };
    struct fuse_dentry fd = { 0 };
    struct dentry dentry = { &fd };
    struct file file = { .f_path = { NULL, &dentry } };
    struct fuse_open_in foi = { .flags = atoi(argv[1]) };
    struct fuse_bpf_args fa = { .in_args[0].value = &foi };
    int err;
    permission = atoi(argv[2]);
    err = fuse_open_backing(&fa, &fi.inode, &file, false);
    printf("%d live=%d private=%s\n", err, live, file.private_data ? "set" : "null");
    return 0;
}
"""

    def open_backing(self, flags, permission):
        source = self.tmp / "open.c"
        source.write_text(FUSE_BPF_SHIM + self.HEAD
                          + self.SLICE("int fuse_open_backing(", "void *fuse_open_finalize(") + self.MAIN)
        binary = self.tmp / "open"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary), str(flags), str(permission)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_a_successful_open_keeps_its_fuse_file(self):
        self.assertEqual(self.open_backing(2, 0), "0 live=1 private=set")

    def test_an_invalid_access_mode_frees_the_fuse_file(self):
        self.assertEqual(self.open_backing(3, 0), "-22 live=0 private=null")

    def test_a_denied_backing_permission_frees_the_fuse_file(self):
        self.assertEqual(self.open_backing(0, -13), "-13 live=0 private=null")

    def test_an_open_denied_by_the_postfilter_releases_the_backed_file(self):
        common = self.POST("\t\tfer = fuse_bpf_backing(inode, struct fuse_open_io,", "\t}")
        source = self.tmp / "open_common.c"
        source.write_text(FUSE_BPF_SHIM + self.HEAD + self.MACRO()
                          + self.SLICE("int fuse_open_initialize(", "int fuse_create_open_initialize(")
                          + "static int open_common(struct inode *inode, struct file *file, bool isdir)\n{\n"
                          + "\t{\n\t\tstruct fuse_err_ret fer;\n\n" + common + "\treturn 0;\n}\n" + r"""
int main(void)
{
    struct bpf_prog prog;
    struct inode backing;
    struct fuse_inode fi = { .backing_inode = &backing, .bpf = &prog };
    struct fuse_dentry fd = { 0 };
    struct dentry dentry = { &fd };
    struct file file = { .f_path = { NULL, &dentry } };
    int err;
    prefilter_flags = FUSE_BPF_BACKING | FUSE_BPF_POST_FILTER;
    postfilter_flags = -13;
    err = open_common(&fi.inode, &file, false);
    printf("%d live=%d private=%s puts=%d\n", err, live, file.private_data ? "set" : "null", puts_done);
    return 0;
}
""")
        binary = self.tmp / "open_common"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary)], capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stdout.strip()), (0, "-13 live=0 private=null puts=1"))

class FuseBpfReadIterTests(FuseCode, Scratch):
    """Read from backing.c of the FUSE-BPF patch, run through the patch's fuse_bpf_backing macro, with a backing file
    that can lack direct I/O and an aio request cache that can fail."""
    HEAD = r"""
#define FUSE_READ 15
#define IOCB_DIRECT 4
#define FUSE_BPF_IOCB_MASK 0
#define EIOCBQUEUED 529
struct fuse_read_in { u64 fh; u64 offset; u32 size; u32 read_flags; u64 lock_owner; u32 flags; u32 padding; };
struct fuse_read_iter_out { uint64_t ret; };
struct fuse_file_read_iter_io { struct fuse_read_in fri; struct fuse_read_iter_out frio; };
struct address_space_operations { int (*direct_IO)(void); };
struct address_space { const struct address_space_operations *a_ops; };
struct file { void *private_data; struct address_space *f_mapping; };
struct fuse_file { u64 fh, nodeid; struct file *backing_file; };
struct kiocb { struct file *ki_filp; int ki_flags; loff_t ki_pos; bool sync; void (*ki_complete)(struct kiocb *, long, long); };
struct iov_iter { size_t count; };
struct fuse_bpf_aio_req { struct kiocb iocb; int ref; struct kiocb *iocb_orig; };
static int *fuse_bpf_aio_request_cachep;
static size_t iov_iter_count(struct iov_iter *i) { return i->count; }
static bool is_sync_kiocb(struct kiocb *k) { return k->sync; }
static int iocb_to_rw_flags(int f, int m) { return 0; }
static ssize_t vfs_iter_read(struct file *f, struct iov_iter *to, loff_t *pos, int flags) { *pos += 100; return 100; }
static void *kmem_cache_zalloc(int *cache, int gfp) { return NULL; }
static void kiocb_clone(struct kiocb *k, struct kiocb *o, struct file *f) { }
static void refcount_set(int *r, int v) { *r = v; }
static ssize_t vfs_iocb_iter_read(struct file *f, struct kiocb *k, struct iov_iter *to) { return 100; }
static void fuse_bpf_aio_put(struct fuse_bpf_aio_req *r) { }
static void fuse_bpf_aio_cleanup_handler(struct fuse_bpf_aio_req *r) { }
static void fuse_bpf_aio_rw_complete(struct kiocb *k, long res, long res2) { }
static void fuse_file_accessed(struct file *dst, struct file *src) { }
"""
    MAIN = r"""
int main(int argc, char **argv)
{
    struct bpf_prog prog;
    struct inode backing;
    struct fuse_inode fi = { .backing_inode = &backing, .bpf = &prog };
    static const struct address_space_operations plain = { NULL };
    struct address_space mapping = { &plain };
    struct file backing_file = { .f_mapping = &mapping };
    struct fuse_file ff = { .backing_file = &backing_file };
    struct file file = { .private_data = &ff };
    struct kiocb iocb = { .ki_filp = &file, .sync = argv[1][0] != 'a', .ki_flags = argv[1][0] == 'd' ? IOCB_DIRECT : 0 };
    struct iov_iter to = { 4096 };
    struct fuse_err_ret fer;
    prefilter_flags = FUSE_BPF_BACKING;
    fer = fuse_bpf_backing(&fi.inode, struct fuse_file_read_iter_io, fuse_file_read_iter_initialize,
                           fuse_file_read_iter_backing, fuse_file_read_iter_finalize, &iocb, &to);
    printf("%d %ld\n", fer.ret, PTR_ERR(fer.result));
    return 0;
}
"""

    def read(self, mode):
        source = self.tmp / "read_iter.c"
        source.write_text(FUSE_BPF_SHIM + self.HEAD + self.MACRO()
                          + self.SLICE("int fuse_file_read_iter_initialize(", "int fuse_file_write_iter_initialize(")
                          + self.MAIN)
        binary = self.tmp / "read_iter"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary), mode], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_a_backed_read_returns_what_the_backing_file_read(self):
        self.assertEqual(self.read("sync"), "1 100")

    def test_a_refused_direct_read_returns_its_error(self):
        self.assertEqual(self.read("direct"), "1 -22")

    def test_a_failed_aio_request_allocation_returns_its_error(self):
        self.assertEqual(self.read("aio"), "1 -12")


class FuseBpfCreateOpenTests(FuseCode, Scratch):
    """fuse_create_open_backing from backing.c of the FUSE-BPF patch, against a counting backing directory lock and a
    vfs_create that reports whether the caller holds it."""
    HEAD = r"""
#define I_MUTEX_PARENT 1
typedef unsigned short umode_t;
struct dentry { struct inode *d_inode; struct dentry *d_parent; void *d_fsdata; };
struct path { void *mnt; struct dentry *dentry; };
struct file { int unused; };
struct fuse_dentry { struct path backing_path; struct bpf_prog *bpf; };
struct fuse_create_in { u32 flags; u32 mode; u32 umask; u32 open_flags; };
static struct fuse_dentry *get_fuse_dentry(struct dentry *d) { return d->d_fsdata; }
static int locks, lookup_mode, create_error;
static void inode_lock_nested(struct inode *i, int c) { locks++; }
static void inode_unlock(struct inode *i) { locks--; }
static struct inode existing, created;
static struct dentry looked_up;
static struct dentry *lookup_one_len(const char *name, struct dentry *base, int len)
{
    if (lookup_mode == 2)
        return ERR_PTR(-EIO);
    looked_up.d_inode = lookup_mode == 1 ? &existing : NULL;
    return &looked_up;
}
static bool d_really_is_positive(const struct dentry *d) { return d->d_inode != NULL; }
static int vfs_create(struct inode *dir, struct dentry *d, umode_t mode, bool excl)
{
    printf(locks ? "locked " : "UNLOCKED ");
    if (create_error)
        return create_error;
    d->d_inode = &created;
    return 0;
}
static void path_get(struct path *p) { }
static void path_put(struct path *p) { }
static struct fuse_inode new_fi;
static struct inode *fuse_iget_backing(struct super_block *sb, u64 nodeid, struct inode *backing) { return &new_fi.inode; }
static void bpf_prog_put(struct bpf_prog *p) { }
static struct dentry *d_splice_alias(struct inode *i, struct dentry *d) { return NULL; }
static int fuse_open_file_backing(struct inode *i, struct file *f) { return 0; }
static int finish_open(struct file *f, struct dentry *d, int (*open)(struct inode *, struct file *)) { return 0; }
static void iput(struct inode *i) { }
static void dput(struct dentry *d) { }
"""
    MAIN = r"""
int main(int argc, char **argv)
{
    static struct inode dir_backing;
    static struct fuse_inode dir_fi;
    struct dentry dir_backing_dentry = { &dir_backing };
    struct fuse_dentry dir_fd = { { NULL, &dir_backing_dentry } };
    struct dentry parent = { &dir_fi.inode, NULL, &dir_fd };
    struct fuse_dentry entry_fd = { { NULL, NULL } };
    struct dentry entry = { NULL, &parent, &entry_fd };
    struct fuse_create_in fci = { .mode = 0100644 };
    struct fuse_bpf_args fa = { .in_args[0].value = &fci, .in_args[1].value = "node" };
    struct file file;
    int err;
    dir_fi.backing_inode = &dir_backing;
    lookup_mode = atoi(argv[1]);
    create_error = atoi(argv[2]);
    err = fuse_create_open_backing(&fa, &dir_fi.inode, &entry, &file, 0, 0100644);
    printf("%d locks=%d\n", err, locks);
    return 0;
}
"""

    def create_open(self, lookup_mode, create_error=0):
        source = self.tmp / "create_open.c"
        source.write_text(FUSE_BPF_SHIM + self.HEAD
                          + self.SLICE("int fuse_create_open_backing(", "void *fuse_create_open_finalize(") + self.MAIN)
        binary = self.tmp / "create_open"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary), str(lookup_mode), str(create_error)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_the_backing_file_is_created_under_the_backing_directory_lock(self):
        self.assertEqual(self.create_open(0), "locked 0 locks=0")
        self.assertEqual(self.create_open(0, -13), "locked -13 locks=0")

    def test_a_failed_or_positive_lookup_releases_the_backing_directory_lock(self):
        self.assertEqual(self.create_open(1), "-5 locks=0")
        self.assertEqual(self.create_open(2), "-5 locks=0")


class FuseBpfBackingRenameTests(FuseCode, Scratch):
    """fuse_rename_backing_common from backing.c of the FUSE-BPF patch, against lock helpers that count what is held
    and a vfs_rename that reports a parent the caller did not lock, as may_delete's BUG_ON would."""
    HEAD = r"""
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#define EBADF 9
#define EXDEV 18
#define EINVAL 22
#define ENOTEMPTY 39
#define ENOENT 2
#define I_MUTEX_PARENT 1
struct inode { int id; };
struct path { void *mnt; struct dentry *dentry; };
struct dentry { struct inode *d_inode; struct dentry *d_parent; bool unhashed; struct path *backing; };
struct fuse_inode { struct inode inode; struct inode *backing_inode; };
struct fuse_bpf_args { int unused; };
static struct fuse_inode *get_fuse_inode(struct inode *i) { return (struct fuse_inode *)i; }
static struct inode *d_inode(const struct dentry *d) { return d->d_inode; }
static bool d_unhashed(const struct dentry *d) { return d->unhashed; }
static struct dentry *dget_parent(struct dentry *d) { return d->d_parent; }
static void dput(struct dentry *d) { }
static void d_drop(struct dentry *d) { }
static void path_put(struct path *p) { }
static void get_fuse_backing_path(struct dentry *d, struct path *p)
{ *p = d->backing ? *d->backing : (struct path){ 0 }; }
static void fsstack_copy_attr_all(struct inode *dst, const struct inode *src) { }
static int locks, calls;
static struct dentry *trap, *mover, *move_to;
static void moved_while_waiting(void) { if (mover) { mover->d_parent = move_to; mover = NULL; } }
static struct dentry *lock_rename(struct dentry *p1, struct dentry *p2) { locks++; moved_while_waiting(); return trap; }
static void unlock_rename(struct dentry *p1, struct dentry *p2) { locks--; }
static void inode_lock_nested(struct inode *i, int c) { locks++; moved_while_waiting(); }
static void inode_unlock(struct inode *i) { locks--; }
static void parent_check(const struct dentry *d, const struct inode *dir)
{ if (d->d_parent->d_inode != dir) printf("BUG "); }
static int vfs_rename(struct inode *old_dir, struct dentry *old, struct inode *new_dir, struct dentry *new,
                      struct inode **delegated, unsigned int flags)
{ parent_check(old, old_dir); parent_check(new, new_dir); calls++; return 0; }
static int vfs_rmdir(struct inode *dir, struct dentry *d) { parent_check(d, dir); calls++; return 0; }
static int vfs_unlink(struct inode *dir, struct dentry *d, struct inode **delegated)
{ parent_check(d, dir); calls++; return 0; }
"""
    MAIN = r"""
int main(int argc, char **argv)
{
    static struct inode ia = { 1 }, ib = { 2 }, ic = { 3 }, file = { 4 };
    static struct fuse_inode fuse_old;
    struct dentry dir_a = { &ia }, dir_b = { &ib }, dir_c = { &ic };
    struct dentry old_backing = { &file, &dir_a }, new_backing = { NULL, &dir_b };
    struct path old_path = { &ia, &old_backing }, new_path = { &ia, &new_backing };
    struct dentry old = { &fuse_old.inode, NULL, false, &old_path }, new = { NULL, NULL, false, &new_path };
    struct fuse_bpf_args fa = { 0 };
    int err;
    if (!strcmp(argv[2], "moved")) { mover = &old_backing; move_to = &dir_c; }
    if (!strcmp(argv[2], "moved-new")) { mover = &new_backing; move_to = &dir_c; }
    if (!strcmp(argv[2], "unhashed-old")) old_backing.unhashed = true;
    if (!strcmp(argv[2], "unhashed-new")) new_backing.unhashed = true;
    if (!strcmp(argv[2], "trap-old")) trap = &old_backing;
    if (!strcmp(argv[2], "trap-new")) trap = &new_backing;
    if (!strcmp(argv[1], "rename"))
        err = fuse_rename_backing_common(NULL, &old, NULL, &new, 0);
    else
        err = RMDIR_OR_UNLINK;
    printf("%d locks=%d calls=%d\n", err, locks, calls);
    return 0;
}
"""
    REMOVE = ("int fuse_rmdir_backing(", "void *fuse_rmdir_finalize(", "int fuse_unlink_backing(", "void *fuse_unlink_finalize(")

    def run_op(self, op, mode):
        source = self.tmp / "rename.c"
        code = self.SLICE("static int fuse_rename_backing_common(", "int fuse_rename2_initialize(")
        call = "fuse_rename_backing_common(NULL, &old, NULL, &new, 0)"
        if op != "rename":
            rmdir_start, rmdir_end, unlink_start, unlink_end = self.REMOVE
            code += self.SLICE(rmdir_start, rmdir_end) + self.SLICE(unlink_start, unlink_end)
            call = f"fuse_{op}_backing(&fa, NULL, &old)"
        source.write_text(self.HEAD + code + self.MAIN.replace("RMDIR_OR_UNLINK", call))
        binary = self.tmp / "rename"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary), op, mode], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_a_rename_of_unmoved_backing_entries_renames_once(self):
        self.assertEqual(self.run_op("rename", "plain"), "0 locks=0 calls=1")

    def test_a_backing_ancestor_trap_releases_the_rename_locks(self):
        self.assertEqual(self.run_op("rename", "trap-old"), "-22 locks=0 calls=0")
        self.assertEqual(self.run_op("rename", "trap-new"), "-39 locks=0 calls=0")

    def test_a_backing_entry_moved_before_the_rename_locks_is_not_renamed(self):
        for mode in ("moved", "moved-new"):
            with self.subTest(mode):
                self.assertEqual(self.run_op("rename", mode), "-2 locks=0 calls=0")

    def test_an_unhashed_rename_source_is_not_renamed(self):
        self.assertEqual(self.run_op("rename", "unhashed-old"), "-2 locks=0 calls=0")

    def test_an_unhashed_negative_rename_target_still_renames(self):
        """A casefolded f2fs directory leaves negative dentries unhashed, so the target is never checked for it."""
        self.assertEqual(self.run_op("rename", "unhashed-new"), "0 locks=0 calls=1")

    def test_an_unmoved_backing_entry_is_removed_once(self):
        for op in ("rmdir", "unlink"):
            with self.subTest(op):
                self.assertEqual(self.run_op(op, "plain"), "0 locks=0 calls=1")

    def test_a_backing_entry_moved_or_unhashed_before_the_parent_lock_is_not_removed(self):
        for op in ("rmdir", "unlink"):
            for mode in ("moved", "unhashed-old"):
                with self.subTest(op=op, mode=mode):
                    self.assertEqual(self.run_op(op, mode), "-2 locks=0 calls=0")


def fuse_bpf_post_image(first, last):
    """The new side of the FUSE-BPF patch from the line `first` through the line `last` (both without the diff prefix)."""
    lines = (ROOT / "patches/android12-5.10-fuse-bpf-v1.1-backport.patch").read_text().splitlines()
    start = next(i for i, x in enumerate(lines) if x[:1] in " +" and x[1:] == first)
    out = []
    for line in lines[start:]:
        if line[:1] == "-":
            continue
        out.append(line[1:])
        if line[1:] == last:
            return "\n".join(out) + "\n"
    raise AssertionError(f"{last!r} not found")


class FuseBpfDeviceNumberTests(FuseCode, Scratch):
    """fuse_fill_attr_from_inode and the special-file branch of fuse_init_inode, as the FUSE-BPF patch leaves inode.c."""
    HEAD = r"""
#include <stdio.h>
#include <stdint.h>
typedef uint32_t u32;
#define MINORBITS 20
#define MKDEV(ma, mi) (((ma) << MINORBITS) | (mi))
#define MAJOR(d) ((unsigned)((d) >> MINORBITS))
#define MINOR(d) ((unsigned)((d) & ((1U << MINORBITS) - 1)))
static u32 new_encode_dev(u32 dev)
{ unsigned major = MAJOR(dev), minor = MINOR(dev); return (minor & 0xff) | (major << 8) | ((minor & ~0xff) << 12); }
static u32 new_decode_dev(u32 dev)
{ unsigned major = (dev & 0xfff00) >> 8, minor = (dev & 0xff) | ((dev >> 12) & 0xfff00); return MKDEV(major, minor); }
struct ts { long tv_sec; long tv_nsec; };
struct id { unsigned val; };
struct inode { unsigned i_mode; u32 i_rdev; unsigned long i_ino; long long i_size; unsigned long long i_blocks;
               struct ts i_atime, i_mtime, i_ctime; unsigned i_nlink; struct id i_uid, i_gid; unsigned i_blkbits; };
struct fuse_attr { unsigned long long ino, size, blocks, atime, mtime, ctime; unsigned atimensec, mtimensec, ctimensec,
                   mode, nlink, uid, gid, rdev, blksize, flags; };
#define S_ISCHR(m) (((m) & 0170000) == 0020000)
#define S_ISBLK(m) (((m) & 0170000) == 0060000)
#define S_ISFIFO(m) 0
#define S_ISSOCK(m) 0
#define BUG() ((void)0)
static void fuse_init_common(struct inode *i) { }
static void init_special_inode(struct inode *i, unsigned mode, u32 dev) { i->i_rdev = dev; }
static void special(struct inode *inode, struct fuse_attr *attr)
{
	if (0)
		;
"""
    MAIN = r"""
int main(void)
{
    struct fuse_attr from_daemon = { .mode = 0060600, .rdev = new_encode_dev(MKDEV(259, 300)) };
    struct inode backing = { .i_mode = 0020600, .i_rdev = MKDEV(259, 300) };
    struct fuse_attr from_backing;
    struct inode a = { .i_mode = 0060600 }, b = { .i_mode = 0020600 };
    special(&a, &from_daemon);
    fuse_fill_attr_from_inode(&from_backing, &backing);
    special(&b, &from_backing);
    printf("%u:%u %u:%u\n", MAJOR(a.i_rdev), MINOR(a.i_rdev), MAJOR(b.i_rdev), MINOR(b.i_rdev));
    return 0;
}
"""

    def test_daemon_and_backing_device_numbers_reach_the_inode(self):
        source = self.tmp / "rdev.c"
        source.write_text(self.HEAD
                          + self.POST("\telse if (S_ISCHR(inode->i_mode) || S_ISBLK(inode->i_mode) ||", "}")
                          + self.POST("static void fuse_fill_attr_from_inode(struct fuse_attr *attr,", "}")
                          + self.MAIN)
        binary = self.tmp / "rdev"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary)], capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stdout.strip()), (0, "259:300 259:300"))

class FuseBpfIgetBackingTests(FuseCode, Scratch):
    """fuse_iget_backing as the FUSE-BPF patch leaves inode.c, against recording inode helpers."""
    HEAD = r"""
#include <stdbool.h>
#include <stdio.h>
#include <stdint.h>
typedef uint64_t u64;
#define I_NEW 8
#define S_NOATIME 2
#define S_NOCMTIME 4
#define S_IFMT 0170000
struct ts { long tv_sec; long tv_nsec; };
struct inode { unsigned i_state, i_flags, i_mode; long long i_size; struct ts i_mtime, i_ctime; };
struct fuse_inode { struct inode inode; int lock; unsigned long nlookup; };
struct fuse_conn { bool writeback_cache; };
struct super_block { struct fuse_conn *fc; };
struct fuse_attr { unsigned long long size, mtime, ctime; unsigned mtimensec, ctimensec, mode; };
struct fuse_inode_identifier { u64 nodeid; struct inode *backing_inode; };
static struct fuse_conn *get_fuse_conn_super(struct super_block *sb) { return sb->fc; }
static struct fuse_inode *get_fuse_inode(struct inode *i) { return (struct fuse_inode *)i; }
static void spin_lock(int *l) { }
static void spin_unlock(int *l) { }
static void fuse_fill_attr_from_inode(struct fuse_attr *attr, const struct inode *inode)
{ *attr = (struct fuse_attr){ .size = inode->i_size, .mtime = 70, .ctime = 80, .mode = inode->i_mode }; }
static int fuse_inode_backing_eq(struct inode *i, void *d) { return 0; }
static int fuse_inode_backing_set(struct inode *i, void *d) { return 0; }
static struct fuse_inode cached;
static struct inode *iget5_locked(struct super_block *sb, unsigned long hash, void *eq, void *set, void *data)
{ return &cached.inode; }
static void fuse_init_common(struct inode *i) { printf("common "); }
static void fuse_init_inode(struct inode *i, struct fuse_attr *attr) { i->i_size = attr->size; printf("init "); }
static void unlock_new_inode(struct inode *i) { i->i_state &= ~I_NEW; printf("unlock "); }
"""
    MAIN = r"""
int main(int argc, char **argv)
{
    struct fuse_conn fc = { true };
    struct super_block sb = { &fc };
    struct inode backing = { .i_mode = 0100644, .i_size = 4096 };
    cached.inode.i_state = argv[1][0] == 'n' ? I_NEW : 0;
    cached.inode.i_mode = 0100000;
    fuse_iget_backing(&sb, 0, &backing);
    printf("| size=%lld mtime=%ld nlookup=%lu\n", cached.inode.i_size, cached.inode.i_mtime.tv_sec, cached.nlookup);
    return 0;
}
"""

    def iget(self, state):
        source = self.tmp / "iget.c"
        source.write_text(self.HEAD + self.POST(
            "struct inode *fuse_iget_backing(struct super_block *sb, u64 nodeid,", "}") + self.MAIN)
        binary = self.tmp / "iget"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary), state], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_a_new_inode_is_initialised_before_it_is_unlocked(self):
        self.assertEqual(self.iget("new"), "common init unlock | size=4096 mtime=0 nlookup=1")

    def test_a_cached_inode_only_takes_the_backing_size_and_times(self):
        self.assertEqual(self.iget("cached"), "| size=4096 mtime=70 nlookup=1")

class FuseBpfRevalidateTests(FuseCode, Scratch):
    """The daemon lookup in fuse_dentry_revalidate as the FUSE-BPF patch leaves dir.c, with the real
    backing_data_changed, fuse_handle_backing and fuse_handle_bpf_prog, counting the file references that
    fs/fuse/dev.c takes with fget for a lookup reply."""
    HEAD = r"""
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <errno.h>
#include <stdlib.h>
#define CONFIG_FUSE_BPF 1
#define IS_ERR(p) ((unsigned long)(p) >= (unsigned long)-4095)
#define PTR_ERR(p) ((long)(p))
#define xchg(p, v) __atomic_exchange_n((p), (v), __ATOMIC_SEQ_CST)
typedef uint64_t u64;
enum { FUSE_ACTION_KEEP = 0, FUSE_ACTION_REMOVE = 1, FUSE_ACTION_REPLACE = 2 };
#define FUSE_ATTR_SUBMOUNT 1
#define IS_AUTOMOUNT(i) 0
struct inode { int unused; };
struct dentry { struct inode *d_inode; struct dentry *d_parent; };
struct path { void *mnt; struct dentry *dentry; };
struct file { int refs; struct inode *f_inode; struct path f_path; };
struct bpf_prog { int refs; };
struct fuse_inode { struct inode inode; struct inode *backing_inode; struct bpf_prog *bpf; u64 nodeid; };
struct fuse_dentry { struct path backing_path; };
struct fuse_entry_bpf_out { uint64_t backing_action, backing_fd, bpf_action, bpf_fd; };
struct fuse_entry_bpf { struct fuse_entry_bpf_out out; struct file *backing_file; struct file *bpf_file; };
struct fuse_attr { unsigned flags; };
struct fuse_entry_out { u64 nodeid; struct fuse_attr attr; };
struct fuse_mount { int unused; };
struct fuse_args { int unused; };
static struct fuse_dentry the_fd;
static struct fuse_dentry *get_fuse_dentry(struct dentry *d) { return &the_fd; }
static struct fuse_inode *get_fuse_inode(struct inode *i) { return (struct fuse_inode *)i; }
static u64 get_node_id(struct inode *i) { return get_fuse_inode(i)->nodeid; }
static void get_fuse_backing_path(struct dentry *d, struct path *p) { *p = the_fd.backing_path; }
static void ihold(struct inode *i) { }
static void iput(struct inode *i) { }
static void path_get(struct path *p) { }
static void path_put(struct path *p) { }
static void path_put_init(struct path *p) { }
static bool path_equal(const struct path *a, const struct path *b) { return a->dentry == b->dentry; }
static void fput(struct file *f) { f->refs--; }
static void bpf_prog_inc(struct bpf_prog *p) { p->refs++; }
static void bpf_prog_put(struct bpf_prog *p) { p->refs--; }
static struct bpf_prog loaded;
static struct bpf_prog *fuse_get_bpf_prog(struct file *f) { fput(f); loaded.refs++; return &loaded; }
static int reply;
static int fuse_simple_request(struct fuse_mount *fm, struct fuse_args *a) { return reply; }
"""
    MAIN = r"""
int main(int argc, char **argv)
{
    struct inode backing;
    struct fuse_inode parent = { .nodeid = 1 }, child = { .nodeid = 7 };
    struct dentry parent_dentry = { &parent.inode }, entry = { &child.inode, &parent_dentry };
    struct file backing_file = { 1, &backing }, bpf_file = { 1 };
    int changed;
    if (argv[2][0] == 'b')
        child.backing_inode = &backing;
    reply = sizeof(struct fuse_entry_bpf_out);
    changed = revalidate(&entry, atoi(argv[1]), &backing_file, &bpf_file);
    printf("changed=%d backing_refs=%d bpf_refs=%d\n", changed, backing_file.refs, bpf_file.refs);
    return 0;
}
"""

    def revalidate(self, nodeid, child):
        before = self.POST("\t\tret = fuse_simple_request(fm, &args);",
                                     "\t\t\t    (bool) IS_AUTOMOUNT(inode) != (bool) (outarg.attr.flags & FUSE_ATTR_SUBMOUNT)) {")
        wrapper = ("static int revalidate(struct dentry *entry, u64 nodeid, struct file *bf, struct file *pf)\n{\n"
                   "\tstruct inode *inode = entry->d_inode;\n\tstruct fuse_inode *fi;\n\tstruct fuse_mount *fm = NULL;\n"
                   "\tstruct fuse_args args;\n\tstruct fuse_entry_out outarg = { .nodeid = nodeid };\n"
                   "\tstruct fuse_entry_bpf bpf_arg = { { FUSE_ACTION_REPLACE, 3, FUSE_ACTION_REPLACE, 4 }, bf, pf };\n"
                   "\tbool bpf_changed = false;\n\tint ret;\n\tif (1) {\n"
                   + before.replace("\t\tdput(parent);\n", "") + "\t\t\t\treturn 1;\n\t\t\t}\n\t\t}\n\t}\n\treturn 0;\n}\n")
        handlers = self.SLICE("int fuse_handle_backing(", "struct dentry *fuse_lookup_finalize(")
        changed = self.POST("static bool backing_data_changed(struct fuse_inode *fi, struct dentry *entry,", "}")
        source = self.tmp / "revalidate.c"
        source.write_text(self.HEAD + handlers + changed + wrapper + self.MAIN)
        binary = self.tmp / "revalidate"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary), str(nodeid), child], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_a_changed_node_id_releases_both_reply_files(self):
        self.assertEqual(self.revalidate(8, "backed"), "changed=1 backing_refs=0 bpf_refs=0")

    def test_an_entry_without_a_backing_inode_releases_both_reply_files(self):
        self.assertEqual(self.revalidate(7, "plain"), "changed=0 backing_refs=0 bpf_refs=0")

    def test_a_consumed_program_file_is_released_once(self):
        self.assertEqual(self.revalidate(7, "backed"), "changed=1 backing_refs=0 bpf_refs=0")

    def lookup_finalize(self, backing="&backing_file", splice=None):
        """fuse_lookup_finalize with `backing` as the reply's backing file: on a dentry without a backing entry,
        or, with `splice` set, on a backed dentry whose d_splice_alias returns `splice` and, like the kernel's,
        drops the inode reference when it returns an error."""
        extra = r"""
#define FUSE_LOOKUP 1
#define FUSE_PREFILTER 0x10000
struct fuse_bpf_arg { void *value; };
struct fuse_bpf_args { unsigned opcode; struct fuse_bpf_arg out_args[2]; };
#define container_of(p, t, m) ((t *)((char *)(p) - __builtin_offsetof(t, m)))
#define ERR_PTR(e) ((void *)(long)(e))
static int spliced;
static struct fuse_inode found;
static struct inode *fuse_iget_backing(void *sb, u64 n, struct inode *b) { return b ? &found.inode : NULL; }
static struct dentry *d_splice_alias(struct inode *i, struct dentry *d)
{
    struct dentry *ret = SPLICE;
    spliced++;
    if (IS_ERR(ret))
        iput(i);
    return ret;
}
"""
        finalize = self.SLICE("struct dentry *fuse_lookup_finalize(", "int fuse_revalidate_backing(")
        main = r"""
int main(void)
{
    struct fuse_inode dir = { 0 };
    struct dentry entry = { NULL };
    struct file backing_file = { 1 }, bpf_file = { 1 };
    struct fuse_entry_out feo = { 0 };
    struct fuse_entry_bpf feb = { { FUSE_ACTION_REPLACE, 3, FUSE_ACTION_REPLACE, 4 }, BACKING, &bpf_file };
    struct fuse_bpf_args fa = { FUSE_LOOKUP, { { &feo }, { &feb.out } } };
    struct inode backing_inode;
    struct dentry backing_entry = { &backing_inode };
    struct dentry *ret;
    if (BACKED)
        the_fd.backing_path.dentry = &backing_entry;
    ret = fuse_lookup_finalize(&fa, &dir.inode, &entry, 0);
    printf("ret=%ld spliced=%d backing_refs=%d bpf_refs=%d iputs=%d\n", (long)ret, spliced, backing_file.refs,
           bpf_file.refs, iputs);
    return 0;
}
"""
        handlers = self.SLICE("int fuse_handle_backing(", "struct dentry *fuse_lookup_finalize(")
        source = self.tmp / "finalize.c"
        source.write_text(self.HEAD.replace("struct inode { int unused; };", "struct super_block;\nstruct inode { struct super_block *i_sb; };")
                          .replace("static void iput(struct inode *i) { }",
                                   "static int iputs;\nstatic void iput(struct inode *i) { if (i) iputs++; }")
                          .replace("struct fuse_dentry { struct path backing_path; };",
                                   "struct fuse_dentry { struct path backing_path; struct bpf_prog *bpf; };")
                          + extra.replace("SPLICE", splice or "NULL") + handlers + finalize
                          + main.replace("BACKING", backing).replace("BACKED", "1" if splice else "0"))
        binary = self.tmp / "finalize"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr or f"signal {-run.returncode}")
        return run.stdout.strip()

    def test_a_lookup_without_a_backing_entry_releases_both_reply_files(self):
        """fuse_lookup_finalize leaves early when the dentry has no backing entry; the daemon's files go too."""
        self.assertEqual(self.lookup_finalize(), "ret=-2 spliced=0 backing_refs=0 bpf_refs=0 iputs=0")

    def test_a_failed_splice_drops_the_inode_once(self):
        """d_splice_alias drops the inode on its error returns, so finalize must not put it again."""
        self.assertEqual(self.lookup_finalize(splice="ERR_PTR(-40)"),
                         "ret=-40 spliced=1 backing_refs=0 bpf_refs=0 iputs=1")

    def test_a_spliced_inode_is_kept(self):
        self.assertEqual(self.lookup_finalize(splice="NULL"), "ret=0 spliced=1 backing_refs=0 bpf_refs=0 iputs=0")

class FuseBpfMacroTests(FuseCode, Scratch):
    """The fuse_bpf_backing macro from the FUSE-BPF patch with a probe operation whose finalize, like
    fuse_lseek_finalize, returns the value it finds in its first out argument."""
    PROBE = r"""
struct probe_io { u64 in; u64 out; };
static int finalized;
static int probe_initialize(struct fuse_bpf_args *fa, struct probe_io *io, int unused)
{
    io->in = 7;
    *fa = (struct fuse_bpf_args) {
        .opcode = 40, .in_numargs = 1, .out_numargs = 1,
        .in_args[0] = { .size = sizeof(io->in), .value = &io->in },
        .out_args[0] = { .size = sizeof(io->out), .value = &io->out },
    };
    return 0;
}
static int probe_backing(struct fuse_bpf_args *fa, int unused) { *(u64 *)fa->out_args[0].value = 99; return 0; }
static void *probe_finalize(struct fuse_bpf_args *fa, int unused)
{ finalized++; return ERR_PTR(*(u64 *)fa->out_args[0].value); }
int main(int argc, char **argv)
{
    struct bpf_prog prog;
    struct inode backing;
    struct fuse_inode fi = { .backing_inode = &backing, .bpf = &prog };
    struct fuse_err_ret fer;
    prefilter_flags = atoi(argv[1]);
    request_error = atoi(argv[2]);
    fer = fuse_bpf_backing(&fi.inode, struct probe_io, probe_initialize, probe_backing, probe_finalize, 0);
    printf("ret=%d result=%ld finalized=%d\n", fer.ret, PTR_ERR(fer.result), finalized);
    return 0;
}
"""

    def probe(self, prefilter, request=0):
        source = self.tmp / "probe.c"
        source.write_text(FUSE_BPF_SHIM + self.MACRO() + self.PROBE)
        binary = self.tmp / "probe"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary), str(prefilter), str(request)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_a_backed_operation_is_finalized(self):
        self.assertEqual(self.probe(2), "ret=1 result=99 finalized=1")

    def test_a_denied_operation_returns_the_program_error_unfinalized(self):
        self.assertEqual(self.probe(-1), "ret=1 result=-1 finalized=0")

    def test_a_failed_prefilter_request_returns_its_error_unfinalized(self):
        """fuse_bpf_simple_request keeps the opcode, so FUSE_PREFILTER is still set after a failed request."""
        self.assertEqual(self.probe(1 | 2, -5), "ret=1 result=-5 finalized=0")

FUSE66 = "patches/android15-6.6-fuse-bpf-fixes.patch"


def patch_hunks(patch):
    """(path, old text, new text) of every hunk of `patch`, read by the counts of its @@ lines."""
    lines = (ROOT / patch).read_text().split("\n")
    hunks, path, i = [], None, 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if line.startswith("+++ b/"):
            path = line[6:]
            continue
        counts = re.match(r"@@ -\d+,(\d+) \+\d+,(\d+) @@", line)
        if not counts or path is None:
            continue
        old_left, new_left = int(counts[1]), int(counts[2])
        old, new = [], []
        while old_left or new_left:
            tag, text = lines[i][:1], lines[i][1:]
            i += 1
            if tag in " -":
                old.append(text)
                old_left -= 1
            if tag in " +":
                new.append(text)
                new_left -= 1
        hunks.append((path, "\n".join(old) + "\n", "\n".join(new) + "\n"))
    return hunks


def fuse66_hunk(marker):
    """New side of the one hunk of the 6.6 FUSE-BPF patch that holds `marker`."""
    found = [new for _, _, new in patch_hunks(FUSE66) if marker in new]
    if len(found) != 1:
        raise AssertionError(f"{marker!r} is in {len(found)} hunks")
    return found[0]


def fuse66_slice(start, end):
    """The 6.6 patch's new code from `start` up to (not including) `end`, or to the end of the hunk."""
    text = fuse66_hunk(start)
    first = text.index(start)
    return text[first:] if end is None else text[first:text.index(end, first)]


def fuse66_lines(first, last):
    """The 6.6 patch's new code from the line `first` through the line `last`."""
    lines = fuse66_hunk(first + "\n").split("\n")
    start = lines.index(first)
    return "\n".join(lines[start:lines.index(last, start) + 1]) + "\n"


class Fuse66Code:
    """The android15-6.6 FUSE-BPF code as patches/android15-6.6-fuse-bpf-fixes.patch leaves it."""
    SLICE = staticmethod(fuse66_slice)
    MACRO = staticmethod(lambda: fuse66_lines("#define fuse_bpf_backing(inode, io, initialize, backing, finalize,\t\\", "})"))
    POST = staticmethod(fuse66_lines)


class Fuse66ReaddirTests(Fuse66Code, FuseBpfReaddirTests):
    HEAD = FuseBpfReaddirTests.HEAD.replace("typedef int (*filldir_t)", "typedef bool (*filldir_t)")


class Fuse66StatfsTests(Fuse66Code, FuseBpfStatfsTests):
    def test_a_daemon_postfilter_answer_reaches_the_caller(self):
        source = self.tmp / "statfs.c"
        source.write_text(FUSE_BPF_SHIM + self.HEAD + self.MACRO()
                          + self.SLICE("int fuse_statfs_initialize(", "void *fuse_statfs_finalize(")
                          + self.POST("void *fuse_statfs_finalize(", "}") + self.MAIN)
        binary = self.tmp / "statfs"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary)], capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stdout.strip()), (0, "0 42"))


IDMAP = "static int nop_mnt_idmap;\n"


class Fuse66CreateNodeTests(Fuse66Code, FuseBpfCreateNodeTests):
    HEAD = IDMAP + (FuseBpfCreateNodeTests.HEAD
                    .replace("static int vfs_mknod(struct inode *dir", "static int vfs_mknod(int *idmap, struct inode *dir")
                    .replace("static int vfs_symlink(struct inode *dir", "static int vfs_symlink(int *idmap, struct inode *dir")
                    .replace("static int vfs_mkdir(struct inode *dir", "static int vfs_mkdir(int *idmap, struct inode *dir")
                    .replace("static int vfs_link(struct dentry *old, struct inode *dir",
                             "static int vfs_link(struct dentry *old, int *idmap, struct inode *dir"))


class Fuse66OpenTests(Fuse66Code, FuseBpfOpenTests):
    HEAD = IDMAP + FuseBpfOpenTests.HEAD.replace("static int inode_permission(struct inode *i, int mask)",
                                                 "static int inode_permission(int *idmap, struct inode *i, int mask)")


class Fuse66DeviceNumberTests(Fuse66Code, Scratch):
    """fuse_fill_attr_from_inode and the special-file branch of fuse_init_inode, as the 6.6 patch leaves inode.c."""
    HEAD = (FuseBpfDeviceNumberTests.HEAD.split("struct ts {")[0] + r"""
struct timespec64 { long tv_sec; long tv_nsec; };
struct id { unsigned val; };
struct inode { unsigned i_mode; u32 i_rdev; unsigned long i_ino; long long i_size; unsigned long long i_blocks;
               struct timespec64 t; unsigned i_nlink; struct id i_uid, i_gid; unsigned i_blkbits; };
struct fuse_inode { struct inode inode; };
static struct timespec64 inode_get_atime(const struct inode *i) { return i->t; }
static struct timespec64 inode_get_mtime(const struct inode *i) { return i->t; }
static struct timespec64 inode_get_ctime(const struct inode *i) { return i->t; }
""" + "struct fuse_attr {" + FuseBpfDeviceNumberTests.HEAD.split("struct fuse_attr {")[1])
    MAIN = FuseBpfDeviceNumberTests.MAIN.replace(
        "    fuse_fill_attr_from_inode(&from_backing, &backing);",
        "    fuse_fill_attr_from_inode(&from_backing, (struct fuse_inode *)&backing);")

    def test_daemon_and_backing_device_numbers_reach_the_inode(self):
        source = self.tmp / "rdev.c"
        source.write_text(self.HEAD
                          + self.POST("\telse if (S_ISCHR(inode->i_mode) || S_ISBLK(inode->i_mode) ||", "\t\tBUG();")
                          + "}\n"
                          + self.POST("static void fuse_fill_attr_from_inode(struct fuse_attr *attr,", "}")
                          + self.MAIN)
        binary = self.tmp / "rdev"
        built = subprocess.run(["cc", "-std=gnu11", "-O0", "-w", "-o", str(binary), str(source)],
                               capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, built.stderr)
        run = subprocess.run([str(binary)], capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stdout.strip()), (0, "259:300 259:300"))


class Fuse66ReadIterTests(Fuse66Code, FuseBpfReadIterTests):
    HEAD = FuseBpfReadIterTests.HEAD.replace(
        "static void fuse_bpf_aio_rw_complete(struct kiocb *k, long res, long res2) { }",
        "static void fuse_bpf_aio_rw_complete(struct kiocb *k, long res) { }").replace(
        "void (*ki_complete)(struct kiocb *, long, long);", "void (*ki_complete)(struct kiocb *, long);")


class Fuse66BackingRenameTests(Fuse66Code, FuseBpfBackingRenameTests):
    HEAD = IDMAP + FuseBpfBackingRenameTests.HEAD.replace(
        "static int vfs_rename(struct inode *old_dir, struct dentry *old, struct inode *new_dir, struct dentry *new,\n"
        "                      struct inode **delegated, unsigned int flags)\n"
        "{ parent_check(old, old_dir); parent_check(new, new_dir); calls++; return 0; }",
        "struct renamedata { int *old_mnt_idmap; struct inode *old_dir; struct dentry *old_dentry; int *new_mnt_idmap;\n"
        "                    struct inode *new_dir; struct dentry *new_dentry; struct inode **delegated_inode;\n"
        "                    unsigned int flags; };\n"
        "static int vfs_rename(struct renamedata *rd)\n"
        "{ parent_check(rd->old_dentry, rd->old_dir); parent_check(rd->new_dentry, rd->new_dir); calls++; return 0; }")
    # android15-6.6 revalidates the rmdir and unlink victims under the parent lock itself since 6.6.164.
    test_an_unmoved_backing_entry_is_removed_once = None
    test_a_backing_entry_moved_or_unhashed_before_the_parent_lock_is_not_removed = None


class Fuse66MacroTests(Fuse66Code, FuseBpfMacroTests):
    pass


class FuseBpfBackportTests(unittest.TestCase):
    PATCH = ROOT / "patches/android12-5.10-fuse-bpf-v1.1-backport.patch"

    def test_dentry_revalidate_keeps_every_lookup_flag_of_the_base(self):
        """The hunk that moves the revalidate condition under FUSE-BPF must not drop a flag the base checks."""
        hunks = self.PATCH.read_text().split("\n@@ ")
        hunk = next(h for h in hunks if "static int fuse_dentry_revalidate(" in h.splitlines()[0]
                    and "LOOKUP_EXCL" in h)
        flags = {}
        for sign in "-+":
            line = next(x for x in hunk.splitlines() if x.startswith(sign) and "(flags & (LOOKUP_EXCL" in x)
            flags[sign] = set(line.split("(flags & (", 1)[1].split(")", 1)[0].replace(" ", "").split("|"))
        self.assertIn("LOOKUP_RENAME_TARGET", flags["-"])
        self.assertEqual(flags["+"], flags["-"])


def load_tests(loader, tests, pattern):
    """Run the export tests of the private builder with these; the public copy has no such file."""
    path = ROOT / "tests" / "test_export_public.py"
    if path.is_file():
        import importlib.util
        spec = importlib.util.spec_from_file_location("test_export_public", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        tests.addTests(loader.loadTestsFromModule(module))
    return tests


if __name__ == "__main__":
    unittest.main()
