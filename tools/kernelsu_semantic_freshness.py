#!/usr/bin/env python3
"""Fail-closed freshness for the audited KernelSU manager-only rewrite."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import subprocess
import tempfile
import time


HEX40 = re.compile(r"^[0-9a-f]{40}$")
KERNELSU_URL = "https://github.com/pershoot/KernelSU-Next.git"
LIVE_INTEGRATION_REF = "refs/heads/dev-susfs"
LIVE_BASE_REF = "refs/heads/dev"
RETAINED_INTEGRATION = "1ce76ef55805697fcfa56aa18fb8dacd06b0dafb"
RETAINED_BASE = "234f6e040fcbca18b16d2398e1aa225712ec99ad"
RETAINED_VERSION = 33239
LIVE_INTEGRATION = "af413bf5877ae72f5ced59c54e20d894f8b878d0"
LIVE_INTEGRATION_PARENT = "3dcb4b635241dc89893ac2a28026be9b871347c6"
LIVE_INTEGRATION_TREE = "f2ae2221a3ba6b598e57acbb41b577ae7c1e72fc"
LIVE_BASE = "234f6e040fcbca18b16d2398e1aa225712ec99ad"
CHANGED_PATH = "manager/app/src/main/java/com/rifsxd/ksunext/ui/webui/WebUIActivity.kt"
CHANGED_STATUS = f"M\t{CHANGED_PATH}"
CHANGED_NUMSTAT = f"3\t0\t{CHANGED_PATH}"
CONSUMED_KERNEL_TREE = "a26add0d713316b1f63200588c12c6f31ad69295"
CONSUMED_KERNEL_ENTRIES_SHA256 = "07f21788dd4cd064d291c68467c070a719b28aef4af90f5707d9ae17e165082d"
SETUP_MODE = "100755"
SETUP_BLOB = "94b94d9546f21cadca3bc87ab96b1bc97330911e"
TARGETS = ("android12-5.10", "android15-6.6")
NETWORK_ATTEMPTS = 5


class SemanticFreshnessError(RuntimeError):
    pass


def _run(command: list[str], *, timeout: int = 600) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/sbin:/usr/local/bin:/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GITHUB_TOKEN": "",
    }
    try:
        return subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            timeout=timeout,
            env=env,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        stderr = getattr(error, "stderr", b"") or b""
        detail = stderr.decode(errors="replace").strip()
        raise SemanticFreshnessError(
            f"command failed ({' '.join(command)}): {detail}"
        ) from error


def git_bytes(repository: pathlib.Path, *args: str) -> bytes:
    return _run(["git", f"--git-dir={repository}", *args]).stdout


def git_text(repository: pathlib.Path, *args: str) -> str:
    return git_bytes(repository, *args).decode().strip()


def exact_remote_branch(url: str, ref: str) -> str:
    """Resolve one fully-qualified branch without consulting local Git refs."""
    if re.fullmatch(r"refs/heads/[0-9A-Za-z][0-9A-Za-z._/-]*", ref) is None:
        raise SemanticFreshnessError(f"remote branch ref is not exact: {ref}")
    response = _run(["git", "ls-remote", "--refs", url, ref]).stdout
    try:
        lines = response.decode("utf-8").splitlines()
    except UnicodeDecodeError as error:
        raise SemanticFreshnessError(
            f"exact remote branch response is malformed: {ref}"
        ) from error
    if len(lines) != 1:
        raise SemanticFreshnessError(
            f"exact remote branch response is absent or ambiguous: {ref}"
        )
    fields = lines[0].split()
    if len(fields) != 2 or fields[1] != ref or HEX40.fullmatch(fields[0]) is None:
        raise SemanticFreshnessError(
            f"exact remote branch response is malformed: {ref}"
        )
    return fields[0]


def exact_live_tuple(url: str) -> tuple[str, str]:
    return (
        exact_remote_branch(url, LIVE_INTEGRATION_REF),
        exact_remote_branch(url, LIVE_BASE_REF),
    )


def _one_shell_assignment(text: str, name: str) -> str:
    matches = re.findall(
        rf'^readonly[ \t]+{re.escape(name)}="([0-9a-f]+)"$', text, re.MULTILINE
    )
    if len(matches) != 1:
        raise SemanticFreshnessError(f"unable to derive the Android12 {name} pin")
    return matches[0]


def pinned_tuples(workspace: pathlib.Path) -> dict[str, dict[str, str | int]]:
    build = (workspace / "build-gki-5.10.sh").read_text()
    android12 = {
        "integration": _one_shell_assignment(build, "KERNELSU_COMMIT"),
        "base": _one_shell_assignment(build, "KERNELSU_BASE_COMMIT"),
        "version": int(_one_shell_assignment(build, "EXPECTED_KERNELSU_VERSION")),
    }
    try:
        config = json.loads(
            (workspace / ".github/config/android15-6.6.json").read_text()
        )
        android15 = {
            "integration": config["dependencies"]["kernelsu_next"],
            "base": config["dependencies"]["kernelsu_base"],
            "version": config["kernelsu_identity"]["version"],
        }
        official_sync = config["kernelsu_official_sync"]["commit"]
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise SemanticFreshnessError("unable to derive the Android15 KernelSU tuple") from error
    retained = {
        "integration": RETAINED_INTEGRATION,
        "base": RETAINED_BASE,
        "version": RETAINED_VERSION,
    }
    result = {"android12-5.10": android12, "android15-6.6": android15}
    if android12 != retained:
        raise SemanticFreshnessError(
            "retained Android12 KernelSU integration/base/version tuple moved"
        )
    if (not HEX40.fullmatch(str(android15["integration"]))
            or not HEX40.fullmatch(str(android15["base"]))
            or not isinstance(android15["version"], int)
            or isinstance(android15["version"], bool)
            or android15["version"] < 30000
            or official_sync != android15["base"]):
        raise SemanticFreshnessError(
            "Android15 KernelSU integration/base/version/official-sync tuple is incoherent"
        )
    return result


def _raw_commit_parents(repository: pathlib.Path, commit: str) -> list[str]:
    raw_commit = git_text(repository, "cat-file", "-p", commit)
    headers, separator, _message = raw_commit.partition("\n\n")
    if not separator:
        raise SemanticFreshnessError("live KernelSU integration commit is malformed")
    return [
        line.removeprefix("parent ")
        for line in headers.splitlines()
        if line.startswith("parent ")
    ]


def _tree_entry(repository: pathlib.Path, commit: str, path: str) -> tuple[str, str]:
    record = git_text(repository, "ls-tree", commit, "--", path)
    match = re.fullmatch(r"(100644|100755) blob ([0-9a-f]{40})\t(.+)", record)
    if match is None or match.group(3) != path:
        raise SemanticFreshnessError(f"KernelSU consumed blob is absent: {commit}:{path}")
    return match.group(1), match.group(2)


def assert_semantically_current(
    repository: pathlib.Path,
    live_integration: str,
    live_base: str,
    workspace: pathlib.Path,
) -> dict[str, object]:
    if (live_integration, live_base) != (LIVE_INTEGRATION, LIVE_BASE):
        raise SemanticFreshnessError("live KernelSU tuple is not the exact audited tuple")
    tuples = pinned_tuples(workspace)
    retained = {
        "integration": RETAINED_INTEGRATION,
        "base": RETAINED_BASE,
        "version": RETAINED_VERSION,
    }
    if tuples["android15-6.6"] != retained:
        raise SemanticFreshnessError(
            "manager-only freshness evidence applies only to the retained Android15 tuple"
        )
    if _raw_commit_parents(repository, live_integration) != [LIVE_INTEGRATION_PARENT]:
        raise SemanticFreshnessError(
            "live KernelSU integration does not have the exact audited sole parent"
        )
    if git_text(repository, "rev-parse", f"{live_integration}^{{tree}}") != LIVE_INTEGRATION_TREE:
        raise SemanticFreshnessError("live KernelSU integration tree is not exact")
    if git_text(repository, "cat-file", "-t", live_base) != "commit":
        raise SemanticFreshnessError("live KernelSU base is not a commit")

    changed = git_text(
        repository, "diff", "--name-status", RETAINED_INTEGRATION, live_integration, "--"
    ).splitlines()
    if changed != [CHANGED_STATUS]:
        raise SemanticFreshnessError("KernelSU changed-path set is not exact")
    numstat = git_text(
        repository, "diff", "--numstat", RETAINED_INTEGRATION, live_integration, "--"
    ).splitlines()
    if numstat != [CHANGED_NUMSTAT]:
        raise SemanticFreshnessError("KernelSU manager-only line delta is not exact")

    pinned_tree = git_text(repository, "rev-parse", f"{RETAINED_INTEGRATION}:kernel")
    live_tree = git_text(repository, "rev-parse", f"{live_integration}:kernel")
    if (pinned_tree, live_tree) != (CONSUMED_KERNEL_TREE, CONSUMED_KERNEL_TREE):
        raise SemanticFreshnessError("consumed KernelSU kernel tree identity changed")
    pinned_entries = git_bytes(
        repository, "ls-tree", "-rz", RETAINED_INTEGRATION, "--", "kernel"
    )
    live_entries = git_bytes(
        repository, "ls-tree", "-rz", live_integration, "--", "kernel"
    )
    if not pinned_entries or pinned_entries != live_entries:
        raise SemanticFreshnessError("consumed KernelSU kernel mode/blob inventory changed")
    inventory_sha256 = hashlib.sha256(pinned_entries).hexdigest()
    if inventory_sha256 != CONSUMED_KERNEL_ENTRIES_SHA256:
        raise SemanticFreshnessError("consumed KernelSU kernel inventory digest changed")
    setup = _tree_entry(repository, live_integration, "kernel/setup.sh")
    if setup != (SETUP_MODE, SETUP_BLOB):
        raise SemanticFreshnessError("consumed KernelSU setup.sh mode/blob identity changed")

    return {
        "retained_integration": RETAINED_INTEGRATION,
        "retained_base": RETAINED_BASE,
        "retained_version": RETAINED_VERSION,
        "live_integration": live_integration,
        "live_integration_parent": LIVE_INTEGRATION_PARENT,
        "live_integration_tree": LIVE_INTEGRATION_TREE,
        "live_base": live_base,
        "changed_paths": [CHANGED_STATUS],
        "changed_numstat": [CHANGED_NUMSTAT],
        "consumed_kernel_tree": CONSUMED_KERNEL_TREE,
        "consumed_kernel_entries_sha256": inventory_sha256,
        "setup_mode": SETUP_MODE,
        "setup_blob": SETUP_BLOB,
    }


def _fetch(repository: pathlib.Path, url: str, revision: str, label: str) -> None:
    last_error: SemanticFreshnessError | None = None
    for attempt in range(1, NETWORK_ATTEMPTS + 1):
        try:
            _run([
                "git", f"--git-dir={repository}", "fetch", "--force", "--no-tags",
                "--depth=1", url, revision,
            ])
            return
        except SemanticFreshnessError as error:
            last_error = error
            if attempt < NETWORK_ATTEMPTS:
                time.sleep(5)
    raise SemanticFreshnessError(f"{label} fetch failed: {last_error}")


def verify_remote(
    url: str, live_integration: str, live_base: str, workspace: pathlib.Path
) -> dict[str, object]:
    if exact_live_tuple(url) != (live_integration, live_base):
        raise SemanticFreshnessError(
            "supplied KernelSU tuple differs from exact live branch refs"
        )
    with tempfile.TemporaryDirectory(prefix="kernelsu-semantic-") as temporary:
        repository = pathlib.Path(temporary) / "audit.git"
        _run(["git", "init", "--bare", str(repository)])
        for revision in (RETAINED_INTEGRATION, live_integration, live_base):
            _fetch(repository, url, revision, revision)
        return assert_semantically_current(
            repository, live_integration, live_base, workspace
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", default=KERNELSU_URL)
    parser.add_argument("--live-integration", required=True)
    parser.add_argument("--live-base", required=True)
    parser.add_argument("--workspace", type=pathlib.Path, required=True)
    args = parser.parse_args()
    try:
        evidence = verify_remote(
            args.repository,
            args.live_integration,
            args.live_base,
            args.workspace.resolve(),
        )
    except SemanticFreshnessError as error:
        parser.error(str(error))
    print(
        "semantic KernelSU manager-only rewrite accepted without moving calibrated "
        f"pins: {evidence['live_integration']} / {evidence['live_base']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
