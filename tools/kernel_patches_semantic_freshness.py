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
# Historical deleted bytes, not authority to apply auxiliary patches to Baka.
MIGRATED_SUSFS_PATCH_IDS = (
    "463892f402ea5c4d1252300f464bcc664f3526e0",
    "8efc2020026f96be2be28330d14d8f9f2ecfc826",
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
    target: str | None = None,
) -> dict[str, object]:
    if HEX40.fullmatch(live) is None:
        raise SemanticFreshnessError("live kernel_patches tip is malformed")
    changed_paths = git_text(
        repository, "diff-tree", "--no-commit-id", "--name-only", "-r",
        SEMANTIC_PARENT, live, "--",
    ).splitlines()
    migrated = changed_paths == sorted([SEMANTIC_CHANGED_PATH, *MIGRATED_SUSFS_PATHS])
    if migrated:
        # Baka uses no auxiliary patches; retain exact deleted-byte evidence.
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
            if patch_id != MIGRATED_SUSFS_PATCH_IDS[index]:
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
    for target in TARGETS if target is None else (target,):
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


MAX_FORWARD_COMMITS = 512


def forward_relation(repository, pinned, live):
    if any(not isinstance(value, str) or HEX40.fullmatch(value) is None for value in (pinned, live)):
        raise SemanticFreshnessError("kernel_patches immutable commit identity is malformed")
    result = subprocess.run(["git", f"--git-dir={repository}", "merge-base", "--is-ancestor", pinned, live],
                            capture_output=True)
    if result.returncode not in (0, 1):
        raise SemanticFreshnessError("kernel_patches ancestry audit failed")
    if result.returncode:
        return False
    count = int(git_text(repository, "rev-list", "--count", f"{pinned}..{live}"))
    if not 0 <= count <= MAX_FORWARD_COMMITS:
        raise SemanticFreshnessError("kernel_patches forward review exceeds bound")
    return True


def target_blobs(repository, pinned, live, workspace, target):
    if target not in TARGETS:
        raise SemanticFreshnessError("unknown kernel_patches target")
    return {path: (_blob_identity(repository, pinned, path), _blob_identity(repository, live, path))
            for path in consumed_paths(workspace)[target]}


def assert_target_current(repository, live, workspace, target):
    pinned = pinned_commits(workspace)[target]
    if not forward_relation(repository, pinned, live):
        # Preserve the exact reviewed force-push boundary and every rejection.
        reviewed_bridge(repository, pinned, live, workspace, target)
    blobs = target_blobs(repository, pinned, live, workspace, target)
    if any(old != new for old, new in blobs.values()):
        raise SemanticFreshnessError("consumed kernel_patches changed; component refresh and calibration required")
    return {"live": live, "parent": pinned, "target": target, "consumed_blobs": blobs}


def select_refresh_pin(repository, live, workspace, target):
    pinned = pinned_commits(workspace)[target]
    if not forward_relation(repository, pinned, live):
        reviewed_bridge(repository, pinned, live, workspace, target)
    blobs = target_blobs(repository, pinned, live, workspace, target)
    # A consumed forward advance uses the ordinary immutable-pin/calibration
    # path. Unconsumed advances keep the compiled inputs and exact provenance.
    return live if any(old != new for old, new in blobs.values()) else pinned


BRIDGE_RELATION = "reviewed-kernel-patches-forward"


def reviewed_bridge(repository, pinned, live, workspace, target):
    """Only the existing exact rewrite exception can anchor a later advance."""
    candidates = git_text(repository, "rev-list", "--first-parent",
                          f"--max-count={MAX_FORWARD_COMMITS + 1}", live).splitlines()
    allowed_paths = ([SEMANTIC_CHANGED_PATH], sorted([SEMANTIC_CHANGED_PATH, *MIGRATED_SUSFS_PATHS]))
    for anchor in candidates:
        paths = git_text(repository, "diff", "--name-only", SEMANTIC_PARENT, anchor).splitlines()
        if paths not in allowed_paths:
            continue
        # Do not suppress a failed exact rewrite review to try an older anchor.
        assert_semantically_current(repository, anchor, workspace, target)
        if not forward_relation(repository, anchor, live):
            raise SemanticFreshnessError("kernel_patches reviewed anchor is not an ancestor")
        commits = git_text(repository, "rev-list", f"{anchor}..{live}").splitlines()
        blobs = target_blobs(repository, pinned, anchor, workspace, target)
        return dict(anchor=anchor, parent=SEMANTIC_PARENT, changed_paths=paths,
                    consumed_blobs={path: list(old) for path, (old, new) in blobs.items()},
                    forward_commits=commits, forward_commit_count=len(commits))
    raise SemanticFreshnessError("kernel_patches rewrite has no exact reviewed anchor in bounded history")


def bridge_component_relation(repository, old, new, workspace, target):
    bridge = reviewed_bridge(repository, old, new, workspace, target)
    evidence = dict(old_tree=git_text(repository, "rev-parse", f"{old}^{{tree}}"),
                    new_tree=git_text(repository, "rev-parse", f"{new}^{{tree}}"),
                    new_subject=git_text(repository, "log", "-1", "--format=%s", new),
                    changed_paths=git_text(repository, "diff", "--name-status", old, new).splitlines(),
                    forward_commit_count=None, semantic_bridge=bridge)
    validate_bridge_evidence(dict(evidence, old=old, new=new), workspace, target)
    return BRIDGE_RELATION, evidence


def validate_bridge_evidence(item, workspace, target):
    bridge = item.get("semantic_bridge")
    keys = {"anchor", "parent", "changed_paths", "consumed_blobs", "forward_commits", "forward_commit_count"}
    if not isinstance(bridge, dict) or set(bridge) != keys:
        raise SemanticFreshnessError("kernel_patches semantic bridge schema is malformed")
    paths = bridge["changed_paths"]
    commits = bridge["forward_commits"]
    blobs = bridge["consumed_blobs"]
    if (bridge["parent"] != SEMANTIC_PARENT
            or paths not in ([SEMANTIC_CHANGED_PATH], sorted([SEMANTIC_CHANGED_PATH, *MIGRATED_SUSFS_PATHS]))
            or not all(HEX40.fullmatch(str(item.get(k, ""))) for k in ("old", "new", "old_tree", "new_tree"))
            or not HEX40.fullmatch(str(bridge["anchor"])) or bridge["anchor"] == item["new"]
            or item["old"] == item["new"] or item.get("forward_commit_count") is not None
            or not isinstance(commits, list) or not commits or len(commits) > MAX_FORWARD_COMMITS
            or any(not HEX40.fullmatch(str(commit)) for commit in commits)
            or len(commits) != len(set(commits)) or commits[0] != item["new"] or bridge["anchor"] in commits
            or type(bridge["forward_commit_count"]) is not int or bridge["forward_commit_count"] != len(commits)
            or not isinstance(blobs, dict) or set(blobs) != set(consumed_paths(workspace)[target])
            or any(not isinstance(value, list) or len(value) != 2 or value[0] not in ("100644", "100755")
                   or not HEX40.fullmatch(str(value[1])) for value in blobs.values())):
        raise SemanticFreshnessError("kernel_patches semantic bridge evidence is inconsistent")
    subject = item.get("new_subject")
    if not isinstance(subject, str) or "\n" in subject or "\r" in subject:
        raise SemanticFreshnessError("kernel_patches semantic bridge subject is malformed")
    changed = item.get("changed_paths")
    if (not isinstance(changed, list) or not changed or len(changed) > 500
            or any(not isinstance(path, str) or not path or "\n" in path or "\r" in path for path in changed)
            or item["old_tree"] == item["new_tree"]):
        raise SemanticFreshnessError("kernel_patches semantic bridge changed-path evidence is malformed")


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


def verify_remote(url: str, live: str, workspace: pathlib.Path, target=None) -> dict[str, object]:
    try:
        from . import susfs_patch_contract
    except ImportError:
        import susfs_patch_contract
    with tempfile.TemporaryDirectory(prefix="kernel-patches-semantic-",
                                     dir=susfs_patch_contract.scratch_directory()) as temporary:
        repository = pathlib.Path(temporary) / "audit.git"
        _run(["git", "init", "--bare", str(repository)])
        for revision in sorted(set(pinned_commits(workspace).values())):
            _fetch(repository, url, revision, revision)
        _fetch(repository, url, live, "live semantic tip")
        _fetch(repository, url, SEMANTIC_PARENT, "required semantic parent")
        if target is not None:
            _run(["git", f"--git-dir={repository}", "fetch", "--no-tags",
                  f"--depth={MAX_FORWARD_COMMITS + 1}", url, live])
            return assert_target_current(repository, live, workspace, target)
        return assert_semantically_current(repository, live, workspace)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", default=KERNEL_PATCHES_URL)
    parser.add_argument("--live", required=True)
    parser.add_argument("--workspace", type=pathlib.Path, required=True)
    parser.add_argument("--target", choices=TARGETS)
    args = parser.parse_args()
    try:
        evidence = verify_remote(args.repository, args.live, args.workspace.resolve(), args.target)
    except SemanticFreshnessError as error:
        parser.error(str(error))
    print(
        "semantic kernel_patches tip accepted without moving retained pins: "
        f"{evidence['live']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
