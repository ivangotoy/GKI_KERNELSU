#!/usr/bin/env python3
"""Fail-closed semantic freshness for the force-pushed kernel_patches tip."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import tempfile
import time


HEX40 = re.compile(r"^[0-9a-f]{40}$")
KERNEL_PATCHES_URL = "https://github.com/WildKernels/kernel_patches.git"
SEMANTIC_PARENT = "f569cc9e69d6f03a488c391db4cc00db8ead7a59"
SEMANTIC_CHANGED_PATH = (
    "common/bbrv3/0001-net-tcp-backport-BBRv3-to-android16-6.12.patch"
)
MIGRATED_SUSFS_PATHS = (
    "pershoot/susfs4ksu/0001-pershoot-Allow-core-to-be-built-with-no-features.patch",
    "pershoot/susfs4ksu/0002-pershoot-Implement-SuSFS-and-Toolkit-coexistence.patch",
)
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
        **{key: os.environ[key] for key in
           ("TMPDIR", "PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX") if key in os.environ},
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


def git_text(repository: pathlib.Path, *args: str) -> str:
    return _run(["git", f"--git-dir={repository}", *args]).stdout.decode().strip()


def _one_shell_assignment(text: str, name: str) -> str:
    matches = re.findall(
        rf'^readonly[ \t]+{re.escape(name)}="([0-9a-f]{{40}})"$',
        text,
        re.MULTILINE,
    )
    if len(matches) != 1:
        raise SemanticFreshnessError(f"unable to derive the {name} pin")
    return matches[0]


def pinned_commits(workspace: pathlib.Path) -> dict[str, str]:
    android12 = _one_shell_assignment(
        (workspace / "build-gki-5.10.sh").read_text(), "KERNEL_PATCHES_COMMIT"
    )
    try:
        android15 = json.loads(
            (workspace / ".github/config/android15-6.6.json").read_text()
        )["dependencies"]["kernel_patches"]
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise SemanticFreshnessError("unable to derive the Android15 kernel_patches pin") from error
    if not isinstance(android15, str) or HEX40.fullmatch(android15) is None:
        raise SemanticFreshnessError("Android15 kernel_patches pin is malformed")
    return {"android12-5.10": android12, "android15-6.6": android15}


def _literal_references(text: str, prefix: str) -> tuple[set[str], set[str]]:
    values = re.findall(re.escape(prefix) + r"([^\s\"']+)", text)
    literal = {value for value in values if "$" not in value}
    dynamic = {value for value in values if "$" in value}
    return literal, dynamic


def consumed_paths(workspace: pathlib.Path) -> dict[str, tuple[str, ...]]:
    android12_text = (workspace / "build-gki-5.10.sh").read_text()
    android12, android12_dynamic = _literal_references(
        android12_text, "$KERNEL_PATCHES_DIR/"
    )
    android12.discard(".git")
    if android12_dynamic:
        raise SemanticFreshnessError(
            "unresolved Android12 kernel_patches consumer: "
            + ", ".join(sorted(android12_dynamic))
        )

    android15_text = (workspace / "build-gki-6.6.sh").read_text()
    android15, android15_dynamic = _literal_references(
        android15_text, "$BUILD_ROOT/kernel_patches/"
    )
    expected_dynamic = {"$PREFETCH_PATCH_REL", "$ALIGN_PATCH_REL"}
    if android15_dynamic != expected_dynamic:
        raise SemanticFreshnessError(
            "unresolved Android15 kernel_patches consumers changed: "
            + ", ".join(sorted(android15_dynamic))
        )
    try:
        performance = json.loads(
            (workspace / ".github/config/android15-6.6.json").read_text()
        )["build_profile"]["performance_patches"]
        performance_paths = {item["path"] for item in performance}
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise SemanticFreshnessError(
            "unable to derive Android15 performance patch consumers"
        ) from error
    if (
        not isinstance(performance, list)
        or len(performance) != 2
        or any(not isinstance(path, str) or not path for path in performance_paths)
    ):
        raise SemanticFreshnessError("Android15 performance patch consumers are malformed")
    android15.update(performance_paths)

    result = {
        "android12-5.10": tuple(sorted(android12)),
        "android15-6.6": tuple(sorted(android15)),
    }
    if any(not paths for paths in result.values()):
        raise SemanticFreshnessError("kernel_patches consumed-path set is empty")
    if SEMANTIC_CHANGED_PATH in set().union(*map(set, result.values())):
        raise SemanticFreshnessError("semantic-tip changed path is now consumed")
    return result


def _blob_identity(repository: pathlib.Path, commit: str, path: str) -> tuple[str, str]:
    record = git_text(repository, "ls-tree", commit, "--", path)
    match = re.fullmatch(r"(100644|100755) blob ([0-9a-f]{40})\t(.+)", record)
    if match is None or match.group(3) != path:
        raise SemanticFreshnessError(
            f"consumed kernel_patches path is absent or not a regular blob: {commit}:{path}"
        )
    return match.group(1), match.group(2)


def _raw_commit_parents(repository: pathlib.Path, commit: str) -> list[str]:
    raw_commit = git_text(repository, "cat-file", "-p", commit)
    headers, separator, _message = raw_commit.partition("\n\n")
    if not separator:
        raise SemanticFreshnessError("live kernel_patches commit object is malformed")
    return [
        header.removeprefix("parent ")
        for header in headers.splitlines()
        if header.startswith("parent ")
    ]


def assert_semantically_current(
    repository: pathlib.Path,
    live: str,
    workspace: pathlib.Path,
) -> dict[str, object]:
    if HEX40.fullmatch(live) is None:
        raise SemanticFreshnessError("live kernel_patches tip is malformed")
    changed_paths = git_text(
        repository, "diff-tree", "--no-commit-id", "--name-only", "-r",
        SEMANTIC_PARENT, live, "--",
    ).splitlines()
    migrated = changed_paths == sorted([SEMANTIC_CHANGED_PATH, *MIGRATED_SUSFS_PATHS])
    if migrated:
        # The deleted files have an independently source-bound replacement.
        # Prove both deletion semantics and the remaining consumed blob set.
        try:
            from . import susfs_patch_contract
        except ImportError:
            import susfs_patch_contract
        susfs_patch_contract.load_contract(workspace)
        statuses = git_text(repository, "diff", "--name-status", SEMANTIC_PARENT, live).splitlines()
        if statuses != [f"A\t{SEMANTIC_CHANGED_PATH}", *[f"D\t{p}" for p in MIGRATED_SUSFS_PATHS]]:
            raise SemanticFreshnessError("SUSFS migration changed-path status is not exact")
        for index, path in enumerate(MIGRATED_SUSFS_PATHS):
            raw = _run(["git", f"--git-dir={repository}", "show", f"{SEMANTIC_PARENT}:{path}"]).stdout
            patch_id = subprocess.run(["git", "patch-id", "--stable"], input=raw,
                                      capture_output=True, check=True).stdout.decode().split()[0]
            if patch_id != susfs_patch_contract.PATCH_IDS[index]:
                raise SemanticFreshnessError("removed SUSFS patch semantic identity changed")
    elif _raw_commit_parents(repository, live) != [SEMANTIC_PARENT]:
        raise SemanticFreshnessError(
            "live kernel_patches tip does not have the exact sole semantic parent"
        )
    if not migrated and changed_paths != [SEMANTIC_CHANGED_PATH]:
        raise SemanticFreshnessError("live kernel_patches tip changed-path set is not exact")

    pins = pinned_commits(workspace)
    paths_by_target = consumed_paths(workspace)
    blobs: dict[str, dict[str, str]] = {}
    for target in TARGETS:
        pin = pins[target]
        blobs[target] = {}
        for path in paths_by_target[target]:
            pinned_mode, pinned_blob = _blob_identity(repository, pin, path)
            live_mode, live_blob = _blob_identity(repository, live, path)
            if (live_mode, live_blob) != (pinned_mode, pinned_blob):
                raise SemanticFreshnessError(
                    "consumed kernel_patches mode/blob identity changed for "
                    f"{target}: {path}"
                )
            blobs[target][path] = pinned_blob
    return {
        "live": live,
        "parent": SEMANTIC_PARENT,
        "changed_paths": changed_paths,
        "consumed_blobs": blobs,
    }


def _fetch(repository: pathlib.Path, url: str, revision: str, label: str) -> None:
    last_error: SemanticFreshnessError | None = None
    for attempt in range(1, NETWORK_ATTEMPTS + 1):
        try:
            _run(
                [
                    "git", f"--git-dir={repository}", "fetch", "--force", "--no-tags",
                    "--depth=1", url, revision,
                ]
            )
            return
        except SemanticFreshnessError as error:
            last_error = error
            if attempt < NETWORK_ATTEMPTS:
                time.sleep(5)
    raise SemanticFreshnessError(f"{label} fetch failed: {last_error}")


def verify_remote(url: str, live: str, workspace: pathlib.Path) -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix="kernel-patches-semantic-") as temporary:
        repository = pathlib.Path(temporary) / "audit.git"
        _run(["git", "init", "--bare", str(repository)])
        for revision in sorted(set(pinned_commits(workspace).values())):
            _fetch(repository, url, revision, revision)
        _fetch(repository, url, live, "live semantic tip")
        _fetch(repository, url, SEMANTIC_PARENT, "required semantic parent")
        return assert_semantically_current(repository, live, workspace)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", default=KERNEL_PATCHES_URL)
    parser.add_argument("--live", required=True)
    parser.add_argument("--workspace", type=pathlib.Path, required=True)
    args = parser.parse_args()
    try:
        evidence = verify_remote(args.repository, args.live, args.workspace.resolve())
    except SemanticFreshnessError as error:
        parser.error(str(error))
    print(
        "semantic kernel_patches tip accepted without moving retained pins: "
        f"{evidence['live']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
