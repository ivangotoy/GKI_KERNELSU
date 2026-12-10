#!/usr/bin/env python3
"""Fail-closed Android 15/6.6 component refresh and calibration freezer."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
from collections import OrderedDict
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

if __package__:
    from . import kernel_patches_semantic_freshness as kernel_patches_freshness
    from . import bakasu_contract
    from . import bakasu_source
    from . import nomount_contract
    from . import nomount_refresh
    from . import susfs_patch_contract
    from . import refresh_source_contract
else:
    import kernel_patches_semantic_freshness as kernel_patches_freshness
    import bakasu_contract
    import bakasu_source
    import nomount_contract
    import nomount_refresh
    import susfs_patch_contract
    import refresh_source_contract
import copy
import tempfile

HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
ZERO_SHA256 = "0" * 64
BUILD_CONTRACT_RECALIBRATION_REQUEST = "android15-6.6-nomount-restored-v1"
PIDS_REPAIR_BASELINE = "a5d8d236fb8ffd4bc927082c4db134f6e68aa188"
NOMOUNT_CONTRACT = pathlib.Path(__file__).resolve().parents[1] / ".github/config/nomount.json"
def nomount_identity():
    return nomount_contract.load_contract(NOMOUNT_CONTRACT)
SUSFS_PATCH_IDENTITY = susfs_patch_contract.load_contract(pathlib.Path(__file__).resolve().parents[1])
MAX_SOURCE_FORWARD_COMMITS = 512
COMMON_URL = "https://android.googlesource.com/kernel/common.git"
MANIFEST_URL = "https://android.googlesource.com/kernel/manifest.git"
RAM_FS = {"tmpfs", "ramfs", "devtmpfs"}
COMPONENTS = OrderedDict([
    ("susfs", {"name": "SUSFS", "url": "https://gitlab.com/simonpunk/susfs4ksu.git", "ref": "refs/heads/gki-android15-6.6"}),
    ("kernel_patches", {"name": "WildKernels kernel_patches", "url": "https://github.com/WildKernels/kernel_patches.git", "ref": "refs/heads/main"}),
    ("anykernel3", {"name": "AnyKernel3", "url": "https://github.com/WildKernels/AnyKernel3.git", "ref": "refs/heads/gki-2.0"}),
    ("baseband_guard", {"name": "Baseband-guard", "url": "https://github.com/vc-teahouse/Baseband-guard.git", "ref": "refs/heads/main"}),
    ("droidspaces", {"name": "DroidSpaces", "url": "https://github.com/ravindu644/Droidspaces-OSS.git", "ref": "refs/heads/main"}),
])
ROOT_COMPONENT = "bakasu"
PLAN_SCHEMA = 3
# Upper bound for one git invocation; a stalled transfer becomes a retryable failure.
COMMAND_TIMEOUT = 1800
class RefreshError(RuntimeError): pass


class NonForwardRelationError(RefreshError): pass


def require_susfs_patch_plan(plan, *, historical=False):
    try:
        susfs_patch_contract.validate_plan_identity(plan, pathlib.Path(__file__).resolve().parents[1], historical=historical)
    except (susfs_patch_contract.ContractError, ValueError) as error:
        raise RefreshError(str(error)) from error


def derived_build_identity(data: dict) -> dict:
    source_short = str(data.get("selected_head_commit", ""))[:7]
    kernel_version = str(data.get("kernel_version", ""))
    return {
        "profile": "daily-driver",
        "label": "gki-android15-6.6-lts-daily",
        "source_short": source_short,
        "kernel_release": f"{kernel_version}-android15-Wild",
        "artifact_stem": f"gki-a15-{kernel_version}",
    }


def run(command: list[str], *, cwd: pathlib.Path | None = None, input_bytes: bytes | None = None):
    clean_env = {
        "PATH": os.environ.get("PATH", "/usr/local/sbin:/usr/local/bin:/usr/bin:/bin"),
        "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "HOME": "/nonexistent",
        "TMPDIR": os.environ.get("TMPDIR", "/nonexistent"),
        "PYTHONDONTWRITEBYTECODE": os.environ.get("PYTHONDONTWRITEBYTECODE", "1"),
        "PYTHONPYCACHEPREFIX": os.environ.get("PYTHONPYCACHEPREFIX", "/nonexistent"),
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0", "GITHUB_TOKEN": "", "FORGEJO_TOKEN": "",
    }
    attempts = 5 if command[:2] == ["git", "ls-remote"] else 1
    for attempt in range(1, attempts + 1):
        try:
            return subprocess.run(command, cwd=cwd, input=input_bytes, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, check=True, env=clean_env,
                                  timeout=COMMAND_TIMEOUT)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            if attempt == attempts:
                command_text = " ".join(command)
                detail = (f"timed out after {COMMAND_TIMEOUT}s" if isinstance(error, subprocess.TimeoutExpired)
                          else error.stderr.decode(errors="replace").strip())
                raise RefreshError(
                    f"command failed ({command_text}): {detail}"
                ) from error
            time.sleep(30)
    raise AssertionError("unreachable retry state")


def sha256_bytes(value: bytes) -> str: return hashlib.sha256(value).hexdigest()


def sha256_lines(lines: list[str]) -> str:
    return sha256_bytes(("\n".join(lines) + "\n").encode())


def load_bound_plan(plan_path: pathlib.Path, expected: str) -> dict:
    """Decode the exact plan bytes hashed by this refresh run."""
    plan_bytes = plan_path.read_bytes()
    if (not HEX64.fullmatch(str(expected))
            or not hmac.compare_digest(sha256_bytes(plan_bytes), expected)):
        raise RefreshError("exact generated plan SHA-256 is required before apply")
    plan = json.loads(plan_bytes)
    if not isinstance(plan, dict):
        raise RefreshError("generated plan must be a JSON object")
    return plan


def atomic_write(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    candidate = path.with_name(path.name + ".refresh-new")
    if candidate.exists() or candidate.is_symlink():
        raise RefreshError(f"refusing pre-existing write candidate: {candidate}")
    mode = path.stat().st_mode & 0o7777 if path.exists() else None
    try:
        with candidate.open("xb") as stream:
            stream.write(data)
            if mode is not None:
                os.fchmod(stream.fileno(), mode)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(candidate, path)
    finally:
        candidate.unlink(missing_ok=True)


def transactional_write(updates: dict[pathlib.Path, bytes | None]) -> None:
    """Grouped in-process rollback; deliberately not claimed crash-atomic."""
    originals = {path: path.read_bytes() if path.exists() else None for path in updates}
    modes = {path: path.stat().st_mode & 0o7777 for path in originals if originals[path] is not None}
    written = []
    try:
        for path, data in updates.items():
            if data is None:
                path.unlink()
            else:
                atomic_write(path, data)
            written.append(path)
    except Exception as error:
        try:
            for path in reversed(written):
                if originals[path] is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write(path, originals[path])
                    os.chmod(path, modes[path])
        except Exception as rollback_error:
            raise RefreshError(f"multi-file write failed and rollback also failed: {rollback_error}") from error
        raise


def selected_source_identity(data: dict) -> dict:
    return {
        "source_mode": data["source_mode"],
        "branch_ref": data["source_branch_ref"],
        "selected_head_commit": data["selected_head_commit"],
        "source_date_epoch": data["source_date_epoch"],
        "source_date_iso8601": data["source_date_iso8601"],
        "kernel_version": data["kernel_version"],
        "manifest_branch": data["manifest_branch"],
        "manifest_head": data["manifest_head"],
        "patchlevel_baseline": data["patchlevel_baseline"],
    }


def _resolved_manifest_projects(raw: bytes) -> dict[tuple[str, str], ET.Element]:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as error:
        raise RefreshError("resolved manifest XML is malformed") from error
    if root.tag != "manifest":
        raise RefreshError("resolved manifest root is malformed")
    projects: dict[tuple[str, str], ET.Element] = {}
    for project in root.iter("project"):
        name = str(project.get("name", ""))
        identity = (name, str(project.get("path") or name))
        if not all(identity) or identity in projects:
            raise RefreshError("resolved manifest project identity is malformed or ambiguous")
        projects[identity] = project
    return projects


def _project_inventory_sha256(projects: dict[tuple[str, str], ET.Element]) -> str:
    inventory = [
        {
            "name": identity[0],
            "path": identity[1],
            "attributes": sorted(project.attrib.items()),
            "children": [
                {"tag": child.tag, "attributes": sorted(child.attrib.items())}
                for child in project
            ],
        }
        for identity, project in sorted(projects.items())
    ]
    return sha256_bytes(json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode())


def prove_source_manifest_project_scope(old_manifest: bytes, new_manifest: bytes,
                                        old_head: str, new_head: str,
                                        source_branch_ref: str) -> dict:
    """Prove a resolved-manifest retarget changes only kernel/common revision."""
    old_projects = _resolved_manifest_projects(old_manifest)
    new_projects = _resolved_manifest_projects(new_manifest)
    if (len(old_projects) != 33 or len(new_projects) != 33
            or set(new_projects) != set(old_projects)):
        raise RefreshError("source retarget changed the resolved manifest project set")
    common_identity = ("kernel/common", "common")
    old_common = old_projects.get(common_identity)
    new_common = new_projects.get(common_identity)
    branch = str(source_branch_ref).removeprefix("refs/heads/")
    if (old_common is None or old_common.get("revision") != old_head
            or old_common.get("upstream") != branch
            or old_common.get("dest-branch") != branch):
        raise RefreshError("committed resolved manifest kernel/common identity changed")
    expected_common = dict(old_common.attrib)
    expected_common["revision"] = new_head
    if (new_common is None or dict(new_common.attrib) != expected_common
            or list(map(ET.tostring, old_common)) != list(map(ET.tostring, new_common))):
        raise RefreshError("source retarget changed unexpected kernel/common metadata")

    changed_projects = []
    unchanged_projects = {}
    for identity, old_project in old_projects.items():
        if ET.tostring(old_project) != ET.tostring(new_projects[identity]):
            changed_projects.append(identity[0])
        else:
            unchanged_projects[identity] = new_projects[identity]
    if changed_projects != ["kernel/common"]:
        raise RefreshError("source retarget changed unexpected manifest projects")
    return {
        "changed_projects": changed_projects,
        "unchanged_project_count": len(unchanged_projects),
        "unchanged_projects_sha256": _project_inventory_sha256(unchanged_projects),
    }


def _makefile_kernel_version(makefile: str) -> str:
    values = {}
    for key in ("VERSION", "PATCHLEVEL", "SUBLEVEL", "EXTRAVERSION"):
        matches = re.findall(rf"(?m)^{key}[ \t]*=[ \t]*(.*)$", makefile)
        if len(matches) != 1:
            raise RefreshError(f"selected source Makefile {key} is absent or ambiguous")
        values[key] = matches[0].strip()
    if not all(re.fullmatch(r"[0-9]+", values[key]) for key in ("VERSION", "PATCHLEVEL", "SUBLEVEL")):
        raise RefreshError("selected source kernel version is malformed")
    if values["EXTRAVERSION"]:
        raise RefreshError("selected source kernel EXTRAVERSION drifted")
    return ".".join(values[key] for key in ("VERSION", "PATCHLEVEL", "SUBLEVEL"))


def validated_source_target_boundary(data: dict, reviewed: dict) -> dict:
    boundary = {
        "version": data.get("version"),
        "kmi_generation": data.get("kmi_generation"),
        "page_size_kib": data.get("page_size_kib"),
        "toolchain": data.get("official_toolchain", {}).get("name"),
        "lto_mode": data.get("build_profile", {}).get("lto_mode"),
        "image_payloads": data.get("build_profile", {}).get("image_payloads"),
    }
    expected = {
        "version": "android15-6.6",
        "kmi_generation": 8,
        "page_size_kib": 4,
        "toolchain": "zyc-clang-18.0.0git-20240124",
        "lto_mode": "full",
        "image_payloads": ["Image"],
    }
    old_sublevel = data.get("sublevel")
    new_sublevel = reviewed.get("sublevel")
    if (boundary != expected
            or not isinstance(old_sublevel, int) or isinstance(old_sublevel, bool)
            or not isinstance(new_sublevel, int) or isinstance(new_sublevel, bool)
            or old_sublevel < 142 or new_sublevel < old_sublevel
            or data.get("kernel_version") != f"6.6.{old_sublevel}"
            or reviewed.get("old_kernel_version") != data.get("kernel_version")
            or reviewed.get("kernel_version") != f"6.6.{new_sublevel}"):
        raise RefreshError("version/family/KMI/page/toolchain boundary drifted")
    return {
        **boundary,
        "old_kernel_version": data["kernel_version"],
        "kernel_version": reviewed["kernel_version"],
        "old_sublevel": old_sublevel,
        "sublevel": new_sublevel,
    }


def review_source_head_advance(data: dict, committed_manifest: bytes,
                               repository: pathlib.Path, live_head: str) -> dict:
    """Review one bounded forward live-head advance and its exact manifest rewrite."""
    old_head = str(data.get("selected_head_commit", ""))
    if not HEX40.fullmatch(old_head) or not HEX40.fullmatch(str(live_head)) or live_head == old_head:
        raise RefreshError("selected source-head advance identity is malformed")
    merge_base = git_text(repository, "merge-base", old_head, live_head)
    forward_count = parsed_git_count(
        git_text(repository, "rev-list", "--count", f"{old_head}..{live_head}"),
        "selected source forward relation",
    )
    reverse_count = parsed_git_count(
        git_text(repository, "rev-list", "--count", f"{live_head}..{old_head}"),
        "selected source reverse relation",
    )
    if (merge_base != old_head or not 1 <= forward_count <= MAX_SOURCE_FORWARD_COMMITS
            or reverse_count != 0):
        raise RefreshError("selected source movement is not a bounded forward advance")

    kernel_version = _makefile_kernel_version(
        git_text(repository, "show", f"{live_head}:Makefile")
    )
    old_kernel_version = str(data.get("kernel_version", ""))
    old_sublevel = data.get("sublevel")
    version_match = re.fullmatch(r"6\.6\.([0-9]+)", kernel_version)
    if (not isinstance(old_sublevel, int) or isinstance(old_sublevel, bool)
            or old_kernel_version != f"6.6.{old_sublevel}"
            or version_match is None or int(version_match.group(1)) < old_sublevel
            or data.get("version") != "android15-6.6"):
        raise RefreshError("selected source version/family drifted")
    sublevel = int(version_match.group(1))
    epoch_text = git_text(repository, "show", "-s", "--format=%ct", live_head)
    iso8601 = git_text(repository, "show", "-s", "--format=%cI", live_head)
    if re.fullmatch(r"[1-9][0-9]{8,11}", epoch_text) is None:
        raise RefreshError("selected source commit epoch is malformed")
    try:
        parsed_time = datetime.fromisoformat(iso8601.replace("Z", "+00:00"))
    except ValueError as error:
        raise RefreshError("selected source commit timestamp is malformed") from error
    epoch = int(epoch_text)
    if parsed_time.tzinfo is None or int(parsed_time.timestamp()) != epoch:
        raise RefreshError("selected source commit timestamp is inconsistent")
    iso8601 = parsed_time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    manifest_identity = data.get("resolved_manifest", {})
    if (sha256_bytes(committed_manifest) != manifest_identity.get("sha256")
            or manifest_identity.get("project_count") != 33):
        raise RefreshError("committed resolved manifest identity changed")
    old_projects = _resolved_manifest_projects(committed_manifest)
    if len(old_projects) != 33:
        raise RefreshError("committed resolved manifest project count changed")
    common_identity = ("kernel/common", "common")
    common = old_projects.get(common_identity)
    branch = str(data.get("source_branch_ref", "")).removeprefix("refs/heads/")
    if (common is None or common.get("revision") != old_head
            or common.get("upstream") != branch or common.get("dest-branch") != branch):
        raise RefreshError("committed resolved manifest kernel/common identity changed")
    if committed_manifest.count(old_head.encode()) != 1:
        raise RefreshError("selected source revision is absent or ambiguous in resolved manifest")
    new_manifest = committed_manifest.replace(old_head.encode(), live_head.encode(), 1)
    manifest_scope = prove_source_manifest_project_scope(
        committed_manifest, new_manifest, old_head, live_head,
        str(data.get("source_branch_ref", "")),
    )

    new_sha256 = sha256_bytes(new_manifest)
    old_manifest_path = str(manifest_identity.get("path", ""))
    if old_manifest_path.count(old_kernel_version) != 1:
        raise RefreshError("resolved manifest path does not bind the kernel version")
    new_manifest_path = old_manifest_path.replace(
        old_kernel_version, kernel_version, 1
    )
    reviewed = {
        "relation": "forward",
        "old_head": old_head,
        "new_head": live_head,
        "merge_base": merge_base,
        "forward_commit_count": forward_count,
        "reverse_commit_count": reverse_count,
        "old_kernel_version": old_kernel_version,
        "kernel_version": kernel_version,
        "old_sublevel": old_sublevel,
        "sublevel": sublevel,
        "source_date_epoch": epoch,
        "source_date_iso8601": iso8601,
        "old_source_date_epoch": data["source_date_epoch"],
        "old_source_date_iso8601": data["source_date_iso8601"],
        "manifest_transition": {
            "old_path": old_manifest_path,
            "new_path": new_manifest_path,
            "old_sha256": manifest_identity["sha256"],
            "new_sha256": new_sha256,
            **manifest_scope,
        },
        "resolved_manifest": {
            "path": new_manifest_path,
            "sha256": new_sha256,
            "project_count": 33,
        },
        "resolved_manifest_xml": new_manifest.decode("utf-8"),
    }
    reviewed["target_boundary"] = validated_source_target_boundary(data, reviewed)
    candidate = json.loads(json.dumps(data))
    candidate.update(
        selected_head_commit=live_head,
        kernel_version=kernel_version,
        sublevel=sublevel,
        source_date_epoch=epoch,
        source_date_iso8601=iso8601,
        resolved_manifest=reviewed["resolved_manifest"],
    )
    reviewed["build_identity"] = derived_build_identity(candidate)
    return reviewed


def discover_source_head_transition(data: dict, committed_manifest: bytes,
                                    audit_repository: pathlib.Path) -> dict | None:
    """Resolve and race-check a possible selected live source-head advance."""
    ref = str(data.get("source_branch_ref", ""))
    live_head = ls_remote(COMMON_URL, ref)
    if live_head == data.get("selected_head_commit"):
        return None
    fetch_source_audit_repository(
        audit_repository, COMMON_URL, ref,
        str(data.get("selected_head_commit", "")), live_head,
    )
    reviewed = review_source_head_advance(
        data, committed_manifest, audit_repository, live_head
    )
    if ls_remote(COMMON_URL, ref) != live_head:
        raise RefreshError("selected source branch moved during source retarget review")
    return reviewed


def validate_source_transition(transition: dict, data: dict, *, applied: bool) -> dict:
    expected_keys = {
        "relation", "old_head", "new_head", "merge_base",
        "forward_commit_count", "reverse_commit_count",
        "old_kernel_version", "kernel_version", "old_sublevel", "sublevel",
        "source_date_epoch", "source_date_iso8601",
        "old_source_date_epoch", "old_source_date_iso8601",
        "manifest_transition", "resolved_manifest", "resolved_manifest_xml",
        "target_boundary", "build_identity",
    }
    if not isinstance(transition, dict) or set(transition) != expected_keys:
        raise RefreshError("source transition evidence schema is malformed")
    old_head = transition.get("old_head")
    new_head = transition.get("new_head")
    if (transition.get("relation") != "forward"
            or not HEX40.fullmatch(str(old_head)) or not HEX40.fullmatch(str(new_head))
            or old_head == new_head or transition.get("merge_base") != old_head
            or not isinstance(transition.get("forward_commit_count"), int)
            or isinstance(transition.get("forward_commit_count"), bool)
            or not 1 <= transition["forward_commit_count"] <= MAX_SOURCE_FORWARD_COMMITS
            or transition.get("reverse_commit_count") != 0):
        raise RefreshError("source transition is not a bounded forward advance")
    old_sublevel = transition.get("old_sublevel")
    new_sublevel = transition.get("sublevel")
    if (not isinstance(old_sublevel, int) or isinstance(old_sublevel, bool)
            or not isinstance(new_sublevel, int) or isinstance(new_sublevel, bool)
            or old_sublevel < 142 or new_sublevel < old_sublevel
            or transition.get("old_kernel_version") != f"6.6.{old_sublevel}"
            or transition.get("kernel_version") != f"6.6.{new_sublevel}"):
        raise RefreshError("source transition kernel version drifted")
    if (not isinstance(transition.get("source_date_epoch"), int)
            or transition["source_date_epoch"] <= 0
            or not isinstance(transition.get("old_source_date_epoch"), int)
            or transition["old_source_date_epoch"] <= 0):
        raise RefreshError("source transition timestamps are malformed")
    for key in ("source_date_iso8601", "old_source_date_iso8601"):
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                        str(transition.get(key, ""))) is None:
            raise RefreshError("source transition timestamps are malformed")

    expected_current = {
        "selected_head_commit": new_head if applied else old_head,
        "kernel_version": (transition["kernel_version"] if applied
                           else transition["old_kernel_version"]),
        "sublevel": new_sublevel if applied else old_sublevel,
        "source_date_epoch": (transition["source_date_epoch"] if applied
                              else transition["old_source_date_epoch"]),
        "source_date_iso8601": (transition["source_date_iso8601"] if applied
                                else transition["old_source_date_iso8601"]),
        "resolved_manifest": transition["resolved_manifest"] if applied else {
            "path": transition.get("manifest_transition", {}).get("old_path"),
            "sha256": transition.get("manifest_transition", {}).get("old_sha256"),
            "project_count": 33,
        },
    }
    if any(data.get(key) != value for key, value in expected_current.items()):
        raise RefreshError("source transition is stale for the candidate state")

    manifest_xml = transition.get("resolved_manifest_xml")
    if not isinstance(manifest_xml, str):
        raise RefreshError("source transition resolved manifest is malformed")
    new_manifest = manifest_xml.encode()
    manifest = transition.get("resolved_manifest")
    manifest_evidence = transition.get("manifest_transition")
    if (not isinstance(manifest, dict)
            or set(manifest) != {"path", "sha256", "project_count"}
            or manifest.get("project_count") != 33
            or manifest.get("sha256") != sha256_bytes(new_manifest)
            or not isinstance(manifest_evidence, dict)
            or set(manifest_evidence) != {
                "old_path", "new_path", "old_sha256", "new_sha256", "changed_projects",
                "unchanged_project_count", "unchanged_projects_sha256"}
            or manifest_evidence.get("new_path") != manifest.get("path")
            or manifest_evidence.get("old_path", "").count(transition["old_kernel_version"]) != 1
            or manifest_evidence.get("new_path") != manifest_evidence["old_path"].replace(
                transition["old_kernel_version"], transition["kernel_version"], 1
            )
            or manifest_evidence.get("new_sha256") != manifest["sha256"]):
        raise RefreshError("source transition resolved manifest evidence is malformed")
    if new_manifest.count(str(new_head).encode()) != 1:
        raise RefreshError("new source revision is absent or ambiguous in resolved manifest")
    old_manifest = new_manifest.replace(str(new_head).encode(), str(old_head).encode(), 1)
    if sha256_bytes(old_manifest) != manifest_evidence.get("old_sha256"):
        raise RefreshError("source transition old resolved manifest hash is inconsistent")
    scope = prove_source_manifest_project_scope(
        old_manifest, new_manifest, str(old_head), str(new_head),
        str(data.get("source_branch_ref", "")),
    )
    if any(manifest_evidence.get(key) != value for key, value in scope.items()):
        raise RefreshError("source transition manifest project evidence is inconsistent")

    candidate = json.loads(json.dumps(data))
    candidate.update(
        selected_head_commit=new_head,
        kernel_version=transition["kernel_version"],
        sublevel=new_sublevel,
        source_date_epoch=transition["source_date_epoch"],
        source_date_iso8601=transition["source_date_iso8601"],
        resolved_manifest=manifest,
    )
    boundary_source = json.loads(json.dumps(data))
    boundary_source.update(
        kernel_version=transition["old_kernel_version"],
        sublevel=old_sublevel,
    )
    if transition.get("target_boundary") != validated_source_target_boundary(
        boundary_source, transition
    ):
        raise RefreshError("source transition target boundary is inconsistent")
    candidate["build_identity"] = derived_build_identity(candidate)
    if transition.get("build_identity") != candidate["build_identity"]:
        raise RefreshError("source transition build identity is inconsistent")
    return candidate


def git_text(repository: pathlib.Path, *args: str) -> str:
    return run(["git", f"--git-dir={repository}", *args]).stdout.decode().strip()


def ls_remote(url: str, ref: str) -> str:
    lines = run(["git", "ls-remote", "--refs", url, ref]).stdout.decode().splitlines()
    if len(lines) != 1 or lines[0].split()[1:] != [ref] or not HEX40.fullmatch(lines[0].split()[0]):
        raise RefreshError(f"live ref absent or ambiguous: {url} {ref}")
    return lines[0].split()[0]


def ensure_disk_backed(path: pathlib.Path) -> None:
    parent = path if path.exists() else path.parent
    fields = run(["df", "-P", "-T", str(parent)]).stdout.decode().splitlines()
    if len(fields) != 2 or len(fields[1].split()) < 2 or fields[1].split()[1] in RAM_FS:
        raise RefreshError("refresh audit path is RAM-backed or unknown")


def fetch_audit_repository(path, url, ref, old, new):
    path.mkdir(mode=0o700); run(["git", "init", "--bare", str(path)])
    run(["git", f"--git-dir={path}", "fetch", "--force", "--no-tags", url, f"+{ref}:refs/audit/live"])
    if git_text(path, "rev-parse", "refs/audit/live") != new: raise RefreshError("ref moved during fetch")
    try: run(["git", f"--git-dir={path}", "cat-file", "-e", f"{old}^{{commit}}"])
    except RefreshError: run(["git", f"--git-dir={path}", "fetch", "--force", "--no-tags", url, old])


def fetch_source_audit_repository(path, url, ref, old, new):
    path.mkdir(mode=0o700)
    run(["git", "init", "--bare", str(path)])
    run([
        "git", f"--git-dir={path}", "fetch", "--force", "--no-tags",
        f"--depth={MAX_SOURCE_FORWARD_COMMITS + 1}", url,
        f"+{ref}:refs/audit/live",
    ])
    if git_text(path, "rev-parse", "refs/audit/live") != new:
        raise RefreshError("selected source ref moved during bounded fetch")
    try:
        run(["git", f"--git-dir={path}", "cat-file", "-e", f"{old}^{{commit}}"])
    except RefreshError as error:
        raise RefreshError("selected source advance exceeds the bounded audit history") from error


def retain_kernel_patches_pin_if_semantically_current(repository, url, pinned, live, workspace):
    if live == pinned:
        return pinned
    for required in set(kernel_patches_freshness.pinned_commits(workspace).values()):
        try:
            run(["git", f"--git-dir={repository}", "cat-file", "-e", f"{required}^{{commit}}"])
        except RefreshError:
            run(["git", f"--git-dir={repository}", "fetch", "--force", "--no-tags", url, required])
    try:
        return kernel_patches_freshness.select_refresh_pin(repository, live, workspace, "android15-6.6")
    except kernel_patches_freshness.SemanticFreshnessError as error:
        raise RefreshError(str(error)) from error


def parsed_git_count(value: str, label: str) -> int:
    if re.fullmatch(r"[0-9]+", value) is None:
        raise RefreshError(f"{label} count is malformed")
    return int(value)


def relation_for(repository, old, new):
    old_tree = git_text(repository, "rev-parse", f"{old}^{{tree}}")
    new_tree = git_text(repository, "rev-parse", f"{new}^{{tree}}")
    evidence = {"old_tree": old_tree, "new_tree": new_tree,
                "new_subject": git_text(repository, "log", "-1", "--format=%s", new),
                "changed_paths": git_text(repository, "diff", "--name-status", old, new).splitlines()}
    if old == new:
        evidence.update(forward_commit_count=0, reverse_commit_count=0); return "unchanged", evidence
    forward_count = int(git_text(repository, "rev-list", "--count", f"{old}..{new}"))
    reverse_count = int(git_text(repository, "rev-list", "--count", f"{new}..{old}"))
    evidence.update(forward_commit_count=forward_count, reverse_commit_count=reverse_count)
    if old_tree == new_tree: return "equivalent-tree", evidence
    ancestor = subprocess.run(["git", f"--git-dir={repository}", "merge-base", "--is-ancestor", old, new], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    if ancestor == 0:
        return "forward", evidence
    raise NonForwardRelationError(
        f"non-forward component rewrite changes consumed content: {old} -> {new}"
    )


def calibration_required_for_components(components):
    return any(item["old"] != item["new"] for item in components.values())


def correlate_child_run(runs, *, before_run_id, final_sha, ready_branch, parent_run_id, plan_sha256,
                        refresh_changed, calibration_performed="false"):
    if not re.fullmatch(r"automation/android15-6\.6-ready-[0-9]+-[0-9]+", ready_branch): raise RefreshError("child branch malformed")
    expected = {"expected_commit": final_sha, "parent_run_id": parent_run_id,
                "refresh_plan_sha256": plan_sha256, "refresh_changed": refresh_changed,
                "calibration_performed": calibration_performed}
    matches = []
    for item in runs:
        if not isinstance(item, dict) or not isinstance(item.get("id"), int) or isinstance(item["id"], bool) or item["id"] <= 0 or item["id"] <= before_run_id or item.get("workflow_id") != "build-gki-6.6.yml" or item.get("commit_sha") != final_sha or item.get("prettyref") != ready_branch: continue
        try: payload = json.loads(item["event_payload"])
        except (KeyError, TypeError, json.JSONDecodeError) as error: raise RefreshError("child payload malformed") from error
        if payload.get("ref") != "refs/heads/" + ready_branch or payload.get("inputs") != expected: raise RefreshError("child payload is not exactly correlated")
        matches.append(item)
    if len(matches) > 1: raise RefreshError("ambiguous child run")
    return matches[0] if matches else None

def validate_config(data: dict, nomount=None) -> None:
    bakasu_contract.validate_profile(data)
    if "android_userspace" in data:
        raise RefreshError("generic GKI must not declare android_userspace")
    deps = data.get("dependencies")
    if not isinstance(deps, dict) or set(deps) != set(COMPONENTS) | {ROOT_COMPONENT}:
        raise RefreshError("Android15 JSON dependency set is not exact")
    for name in COMPONENTS:
        if not HEX40.fullmatch(str(deps[name])): raise RefreshError(f"malformed pin: {name}")
    if data.get("droidspaces_contract", {}).get("source_commit") != deps["droidspaces"]:
        raise RefreshError("DroidSpaces contract/source pin diverged")
    try:
        refresh_source_contract.gki.validate_document_identity(data['droidspaces_contract'].get('document'))
    except refresh_source_contract.gki.ContractError as error:
        raise RefreshError(str(error)) from error
    contract = data['droidspaces_contract']
    gki = refresh_source_contract.gki
    fixed = dict(kmi_patch=gki.EXPECTED_PATCH, policy=gki.EXPECTED_POLICY,
                 source_capabilities=gki.EXPECTED_SOURCE_CAPABILITIES,
                 symbol_mappings=gki.EXPECTED_SYMBOL_MAPPINGS)
    if set(contract) != set(fixed) | {'document', 'source_commit', 'config_groups'} or any(contract[key] != value for key, value in fixed.items()):
        raise RefreshError('DroidSpaces reviewed contract identity changed')
    if contract["config_groups"] not in (gki.EXPECTED_GROUPS, gki.NAT6_GROUPS, gki.MACVLAN_GROUPS):
        raise RefreshError("DroidSpaces reviewed contract groups changed")
    expected_scalars = {
        "version": "android15-6.6",
        "source_mode": "pinned-live-lts-head",
        "source_branch_ref": "refs/heads/android15-6.6-lts",
        "manifest_branch": "common-android15-6.6-lts",
        "manifest_head": "a669ea9178b4538fd7e701fee316c6531e5d6804",
        "kmi_generation": 8, "page_size_kib": 4,
    }
    if any(data.get(key) != value for key, value in expected_scalars.items()):
        raise RefreshError("fixed Android15/6.6 live LTS head boundary changed")
    sublevel = data.get("sublevel")
    if (not isinstance(sublevel, int) or isinstance(sublevel, bool) or sublevel < 142
            or data.get("kernel_version") != f"6.6.{sublevel}"):
        raise RefreshError("Android15/6.6 dynamic sublevel identity is malformed")
    if (not HEX40.fullmatch(str(data.get("selected_head_commit", "")))
            or not isinstance(data.get("source_date_epoch"), int)
            or data["source_date_epoch"] <= 0
            or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                            str(data.get("source_date_iso8601", ""))) is None):
        raise RefreshError("selected Android15/6.6 live LTS source identity is malformed")
    if data.get("patchlevel_baseline") != {
            "tag": "android15-6.6.142_r00",
            "tag_ref": "refs/tags/android15-6.6.142_r00",
            "tag_object": "28753897204dc59c4c79f00e7dfc3f3d5e2068d6",
            "peeled_commit": "1782065b5f3dad41d3785247e50820553c3473e6"}:
        raise RefreshError("Android15 6.6.142 patchlevel baseline changed")
    manifest = data.get("resolved_manifest")
    if (not isinstance(manifest, dict)
            or manifest.get("path") != (
                f".github/config/manifests/android15-6.6.{sublevel}-lts-head.xml"
            )
            or not HEX64.fullmatch(str(manifest.get("sha256", "")))
            or manifest.get("project_count") != 33):
        raise RefreshError("resolved 33-project manifest identity changed")
    toolchain = data.get("official_toolchain")
    if __package__:
        from .zyc18_toolchain import EXPECTED as expected_toolchain
    else:
        from zyc18_toolchain import EXPECTED as expected_toolchain
    if (toolchain != expected_toolchain
            or data.get("build_profile", {}).get("lto_mode") != "full"):
        raise RefreshError("fixed ZyC Clang 18 Full LTO boundary changed")
    if data.get("build_profile", {}).get("nomount_requested_value") != "y":
        raise RefreshError("Android15 NoMount policy must request y")
    try:
        calibration_state(data, nomount)
    except RefreshError as error:
        raise RefreshError(
            "Android15 compiled-config calibration/evidence boundary changed"
        ) from error
    if data.get("build_profile", {}).get("image_payloads") != ["Image"]:
        raise RefreshError("Android15 single-Image payload boundary changed")
    if data.get("build_identity") != derived_build_identity(data):
        raise RefreshError("Android15 source-derived build identity changed")

def require_preserved_inputs(plan, data, workspace):
    """Recalibrate the recorded Baka baseline without changing any source input."""
    record = json.loads(bakasu_contract.RECORD.read_text())
    expected = copy.deepcopy(record["retained_nonroot_profile"])
    expected.update(bakasu_contract.review_metadata())
    if __package__:
        from .zyc18_toolchain import EXPECTED
    else:
        from zyc18_toolchain import EXPECTED
    expected["official_toolchain"] = copy.deepcopy(EXPECTED)
    expected["dependencies"][ROOT_COMPONENT] = bakasu_source.COMMIT
    expected.update(root_implementation="bakasu", kernelsu_identity=record["identity"])
    if {key: value for key, value in data.items() if key != "candidate_calibration"} != expected:
        raise RefreshError("preserve-inputs profile inputs changed")
    try:
        if "source_transition" in plan:
            raise RefreshError("source transition is forbidden")
        for name, item in plan["components"].items():
            if item["old"] != item["new"] or item["new"] != data["dependencies"][name]:
                raise RefreshError(f"{name} source changed")
        if plan["nomount"]["old"] != plan["nomount"]["new"]:
            raise RefreshError("NoMount source changed")
        validate_plan(plan, data, workspace=workspace)
        manifest = workspace / data["resolved_manifest"]["path"]
        if not manifest.is_file() or sha256_bytes(manifest.read_bytes()) != data["resolved_manifest"]["sha256"]:
            raise RefreshError("resolved manifest bytes changed")
        nomount_contract.cached_asset(plan["nomount"]["new"])
        patch_contract = json.loads((workspace / susfs_patch_contract.CONTRACT_PATH).read_bytes())
        susfs_patch_contract.validate_contract(patch_contract, workspace)
        susfs_patch_contract.validate_plan_identity(plan, workspace)
    except (KeyError, TypeError, ValueError, RuntimeError, OSError) as error:
        raise RefreshError(f"preserve-inputs: {error}") from error


def require_compiler_only_inputs(plan, data, workspace):
    """Keep the delivered run833 sources/addons while recalibrating ZyC18."""
    expected = json.loads((pathlib.Path(__file__).resolve().parents[1] /
        'reproducibility/android15-6.6-zyc18-inputs.json').read_text())
    if {key: value for key, value in data.items() if key != 'candidate_calibration'} != expected['profile']:
        raise RefreshError('compiler-only profile differs from delivered run833 inputs')
    if ('source_transition' in plan
            or plan['nomount']['old'] != expected['nomount']
            or plan['nomount']['new'] != expected['nomount']
            or any(item['old'] != item['new'] for item in plan['components'].values())):
        raise RefreshError('compiler-only refresh refuses source/addon changes')
    validate_plan(plan, data, workspace=workspace)


def apply_plan(config_path: pathlib.Path, report_path: pathlib.Path, plan: dict, *, asset_dir=None, preserve_inputs=False, compiler_only=False) -> bool:
    if plan.get("schema_version") != PLAN_SCHEMA:
        raise RefreshError("new refresh applications require a NoMount-bound plan")
    require_susfs_patch_plan(plan)
    original = json.loads(config_path.read_text())
    bakasu_contract.workspace_profile(config_path.resolve().parents[2], "android15")
    if compiler_only:
        require_compiler_only_inputs(plan, original, config_path.resolve().parents[2])
    if preserve_inputs:
        require_preserved_inputs(plan, original, config_path.resolve().parents[2])
    validate_plan(plan, original)
    nomount_refresh.reprove_snapshot(plan["nomount"], ls_remote)
    refresh_source_contract.validate_droidspaces_evidence(plan, original['droidspaces_contract'], require=True)
    refresh_source_contract.reprove_droidspaces(plan)
    reprove_root_source(config_path.resolve().parents[2], selection=plan.get("root_selection"))
    if not plan["changes_detected"] and not plan["calibration_required"]: return False
    updated = json.loads(json.dumps(original))
    updated["kernelsu_identity"] = plan["kernelsu"]
    for name, item in plan["components"].items(): updated["dependencies"][name] = item["new"]
    updated["droidspaces_contract"]["source_commit"] = plan["components"]["droidspaces"]["new"]
    updated['droidspaces_contract']['document'] = {
        key: plan[refresh_source_contract.DROIDSPACES_FIELD]['new']['document'][key]
        for key in ('path', 'sha256')}
    updated["droidspaces_contract"]["config_groups"] = plan[
        refresh_source_contract.DROIDSPACES_FIELD]["new"]["projection"]["config_groups"]
    writes = {}
    candidate_nomount = nomount_identity()
    if plan["schema_version"] == PLAN_SCHEMA:
        candidate_nomount = plan["nomount"]["new"]
        if plan["nomount"]["old"] != candidate_nomount:
            if asset_dir is None:
                raise RefreshError("NoMount reviewed asset directory is required")
            workspace = config_path.resolve().parents[2]
            nomount_refresh.asset_bytes(plan["nomount"], pathlib.Path(asset_dir))
            writes[workspace / ".github/config/nomount.json"] = (json.dumps(candidate_nomount, indent=2) + "\n").encode()
    source_transition = plan.get("source_transition")
    if source_transition is not None:
        source_candidate = validate_source_transition(source_transition, original, applied=False)
        updated.update(
            selected_head_commit=source_candidate["selected_head_commit"],
            kernel_version=source_candidate["kernel_version"],
            sublevel=source_candidate["sublevel"],
            source_date_epoch=source_candidate["source_date_epoch"],
            source_date_iso8601=source_candidate["source_date_iso8601"],
            resolved_manifest=source_candidate["resolved_manifest"],
            build_identity=source_transition["build_identity"],
        )
        old_manifest_path = (
            config_path.resolve().parents[2]
            / source_transition["manifest_transition"]["old_path"]
        )
        new_manifest_path = (
            config_path.resolve().parents[2]
            / source_transition["manifest_transition"]["new_path"]
        )
        old_manifest = old_manifest_path.read_bytes()
        if sha256_bytes(old_manifest) != source_transition["manifest_transition"]["old_sha256"]:
            raise RefreshError("committed resolved manifest moved before source retarget apply")
        new_manifest = source_transition["resolved_manifest_xml"].encode()
        prove_source_manifest_project_scope(
            old_manifest, new_manifest,
            source_transition["old_head"], source_transition["new_head"],
            updated["source_branch_ref"],
        )
        if old_manifest_path != new_manifest_path:
            if new_manifest_path.exists() or new_manifest_path.is_symlink():
                raise RefreshError("new resolved manifest path already exists")
            writes[old_manifest_path] = None
        writes[new_manifest_path] = new_manifest
    # Android15 freezes only normalized compiled config. The Image hash is evidence only.
    if plan["calibration_required"]:
        updated["candidate_calibration"] = pending_calibration()
    # Validate the post-apply pair before replacing either committed contract.
    # Production consumers derive the moving tuple from this reviewed report.
    committed_component_contract(plan, updated, nomount=candidate_nomount)
    writes.update({config_path: (json.dumps(updated, indent=2) + "\n").encode(),
                   report_path: (json.dumps(plan, indent=2, sort_keys=True) + "\n").encode()})
    approval_path = report_path.with_name("android15-6.6-component-refresh-approval.json")
    plan_bytes = writes[report_path]
    if plan["calibration_required"]:
        approval = {
            "schema_version": 1,
            "status": "component-refresh-awaiting-approved-calibration",
            "base_repository_commit": plan["base_repository_commit"],
            "refresh_plan_sha256": sha256_bytes(plan_bytes),
            "selected_source": plan["selected_source"],
            "resolved_manifest": plan["resolved_manifest"],
        }
        writes[approval_path] = (json.dumps(approval, indent=2, sort_keys=True) + "\n").encode()
    else:
        previous = json.loads(approval_path.read_text())
        approval = {
            "schema_version": 1,
            "status": "calibration-carried-forward-unconsumed-kernel-patches",
            "approving_actor": previous.get("approving_actor"),
            "refresh_plan_sha256": sha256_bytes(plan_bytes),
            "prior_refresh_plan_sha256": sha256_bytes(report_path.read_bytes()),
            "calibration_sha256": previous.get("calibration_sha256"),
            "calibration_source": updated["candidate_calibration"]["source"],
            "selected_source": plan["selected_source"],
        }
        if plan["schema_version"] == PLAN_SCHEMA:
            approval["nomount"] = candidate_nomount
        writes[approval_path] = (json.dumps(approval, indent=2, sort_keys=True) + "\n").encode()
    transactional_write(writes)
    return True

def parse_calibration(path, plan_path, repository_commit, run_id, run_attempt, config, config_sha256):
    result = json.loads(path.read_text()); plan_data = json.loads(plan_path.read_text())
    fields = {"schema_version", "kind", "root_implementation", "candidate_repository_commit",
              "base_repository_commit", "candidate_config_sha256", "refresh_plan_sha256",
              "forgejo_run_id", "forgejo_run_attempt", "freshness", "root_pin_integrity",
              "bakasu_source", "susfs_patches", "terminal_reason", "publishable", "components",
              "selected_source", "resolved_manifest", "droidspaces_contract", "build_identity",
              "observed_build_identity", "nomount_requested_value", "nomount", "kernelsu",
              "toolchain", "hashes"}
    if not isinstance(result, dict) or set(result) != fields:
        raise RefreshError("Baka calibration schema mismatch")
    validate_plan(plan_data, config, applied=True)
    if not re.fullmatch(r"[1-9][0-9]*", run_id) or not re.fullmatch(r"[1-9][0-9]*", run_attempt):
        raise RefreshError("calibration run identity malformed")
    bakasu_contract.validate_phases(result.get("root_pin_integrity"), config)
    if (result.get("root_implementation") != "bakasu"
            or result.get("bakasu_source") != plan_data["bakasu_source"]
            or result.get("susfs_patches") != plan_data["susfs_patches"]
            or "kernelsu_official_sync" in result):
        raise RefreshError("calibration BakaSU source identity mismatch")
    if result.get("schema_version") != 1 or result.get("kind") != "android15-6.6-calibration": raise RefreshError("calibration kind is invalid")
    if result.get("candidate_repository_commit") != repository_commit or result.get("base_repository_commit") != plan_data.get("base_repository_commit"): raise RefreshError("calibration candidate/base mismatch")
    if result.get("candidate_config_sha256") != config_sha256:
        raise RefreshError("calibration candidate config mismatch")
    if result.get("refresh_plan_sha256") != sha256_bytes(plan_path.read_bytes()): raise RefreshError("calibration plan hash mismatch")
    if str(result.get("forgejo_run_id")) != run_id or str(result.get("forgejo_run_attempt")) != run_attempt: raise RefreshError("calibration run identity mismatch")
    if result.get("freshness") != {"pre_build": "passed", "post_compile": "passed", "pre_package": "passed"}: raise RefreshError("freshness gates failed")
    if result.get("terminal_reason") != "calibration-sentinel" or result.get("publishable") is not False: raise RefreshError("calibration sentinel is invalid")
    expected_components = {name: item["new"] for name, item in plan_data["components"].items()}
    if result.get("components") != expected_components or expected_components != config["dependencies"]:
        raise RefreshError("calibration component identities mismatch")
    if (result.get("selected_source") != plan_data["selected_source"]
            or result.get("selected_source") != selected_source_identity(config)):
        raise RefreshError("calibration selected live LTS source mismatch")
    if result.get("resolved_manifest") != plan_data["resolved_manifest"] or result.get("resolved_manifest") != config["resolved_manifest"]:
        raise RefreshError("calibration resolved manifest mismatch")
    if result.get("droidspaces_contract") != config["droidspaces_contract"]:
        raise RefreshError("calibration DroidSpaces contract identity mismatch")
    if result.get("build_identity") != config["build_identity"]:
        raise RefreshError("calibration build identity mismatch")
    observed_identity = result.get("observed_build_identity", {})
    try:
        refresh_source_contract.gki.validate_observed_build_identity(config, observed_identity)
    except (ValueError, RuntimeError) as error:
        raise RefreshError(f"calibration observed build identity mismatch: {error}") from error
    if observed_identity.get("repository_commit") != repository_commit:
        raise RefreshError("calibration observed repository identity mismatch")
    require_susfs_patch_plan(plan_data)
    if result.get("nomount_requested_value") != config["build_profile"]["nomount_requested_value"]:
        raise RefreshError("calibration NoMount requested value mismatch")
    if result.get("nomount") != nomount_identity():
        raise RefreshError("calibration NoMount source/module identity mismatch")
    if plan_data.get("schema_version") == PLAN_SCHEMA:
        nomount_refresh.validate_transition(plan_data.get("nomount"), nomount_identity(), applied=True)
        nomount_refresh.reprove_snapshot(plan_data["nomount"], ls_remote)
    ksu, expected = result.get("kernelsu"), plan_data["kernelsu"]
    if ksu != expected: raise RefreshError("calibration BakaSU identity mismatch")
    tc = result.get("toolchain")
    if tc != config["official_toolchain"] or tc != plan_data["official_toolchain"]:
        raise RefreshError("immutable toolchain mismatch")
    hashes = result.get("hashes")
    if not isinstance(hashes, dict) or set(hashes) != {"normal_image_sha256", "normalized_config_sha256"}: raise RefreshError("calibration hashes incomplete")
    if not all(isinstance(x, str) and HEX64.fullmatch(x) and x != ZERO_SHA256 for x in hashes.values()): raise RefreshError("invalid calibration hash")
    return hashes

def freeze_calibration(config_path, result_path, plan_path, approval_path, repository_commit,
                       run_id, run_attempt, approving_actor, expected_plan_sha256):
    actual = sha256_bytes(plan_path.read_bytes())
    if not hmac.compare_digest(actual, expected_plan_sha256): raise RefreshError("reviewed plan hash mismatch")
    if not HEX40.fullmatch(repository_commit) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", approving_actor): raise RefreshError("candidate or actor malformed")
    data = json.loads(config_path.read_text())
    plan_data = json.loads(plan_path.read_text())
    validate_plan(plan_data, data, applied=True)
    reprove_root_source(config_path.resolve().parents[2], selection=plan_data.get("root_selection"), applied=True)
    refresh_source_contract.reprove_droidspaces(plan_data)
    nomount_contract.cached_asset(nomount_identity())
    if calibration_state(data) != "pending": raise RefreshError("candidate is not calibration-pending")
    hashes = parse_calibration(result_path, plan_path, repository_commit, run_id, run_attempt,
                               data, sha256_bytes(config_path.read_bytes()))
    data["candidate_calibration"]["expected_compiled_config_sha256"] = hashes["normalized_config_sha256"]
    data["candidate_calibration"]["observed_normal_image_sha256"] = hashes["normal_image_sha256"]
    data["candidate_calibration"]["source"] = f"forgejo-refresh-run-{run_id}-commit-{repository_commit}"
    data["candidate_calibration"]["build_epoch"] = json.loads(result_path.read_text())["observed_build_identity"]["build_epoch"]
    data["candidate_calibration"]["status"] = "frozen"
    validate_config(data)
    approval = {"schema_version": 1, "approving_actor": approving_actor, "forgejo_run_id": int(run_id),
                "forgejo_run_attempt": int(run_attempt), "candidate_repository_commit": repository_commit,
                "refresh_plan_sha256": expected_plan_sha256, "calibration_sha256": sha256_bytes(result_path.read_bytes()),
                "selected_source": selected_source_identity(data)}
    if plan_data.get("schema_version") == PLAN_SCHEMA:
        approval["nomount"] = nomount_identity()
    transactional_write({config_path: (json.dumps(data, indent=2) + "\n").encode(),
                         approval_path: (json.dumps(approval, indent=2, sort_keys=True) + "\n").encode()})

def discover(config_path: pathlib.Path, audit_root: pathlib.Path, output_path: pathlib.Path) -> dict:
    """Review a refresh; a failed review removes a NoMount ZIP it downloaded beside the plan."""
    existing = set(output_path.parent.glob("*.zip"))
    try:
        return _discover(config_path, audit_root, output_path)
    except BaseException:
        for asset in set(output_path.parent.glob("*.zip")) - existing:
            asset.unlink(missing_ok=True)
        raise


def _discover(config_path: pathlib.Path, audit_root: pathlib.Path, output_path: pathlib.Path) -> dict:
    workspace = config_path.resolve().parents[2]
    ensure_disk_backed(audit_root)
    if audit_root.exists() or audit_root.is_symlink(): raise RefreshError("audit directory already exists")
    audit_root.mkdir(parents=True, mode=0o700)
    data = json.loads(config_path.read_text()); validate_config(data)
    nomount = nomount_refresh.discover(workspace, output_path.parent, ls_remote)
    nomount_changed = nomount["old"] != nomount["new"]
    patch_identity = susfs_patch_contract.load_contract(workspace)
    manifest_path = workspace / data["resolved_manifest"]["path"]
    if not manifest_path.is_file() or sha256_bytes(manifest_path.read_bytes()) != data["resolved_manifest"]["sha256"]:
        raise RefreshError("committed resolved manifest hash changed")
    committed_manifest = manifest_path.read_bytes()
    manifest_ref = f"refs/heads/{data['manifest_branch']}"
    manifest_live_head = ls_remote(MANIFEST_URL, manifest_ref)
    if manifest_live_head != data["manifest_head"]:
        raise RefreshError("kernel manifest branch moved outside the selected source retarget")
    source_transition = discover_source_head_transition(
        data, committed_manifest, audit_root / "source-common.git"
    )
    live = {
        name: ls_remote(meta["url"], meta["ref"])
        for name, meta in COMPONENTS.items()
    }
    # Selected synchronization pins may differ from the observed branch tips.
    observed_heads = dict(live)
    parts, repositories = {}, {}
    for index, (name, meta) in enumerate(COMPONENTS.items()):
        old, new = data["dependencies"][name], live[name]
        repo = audit_root / f"{index:02d}-{name}.git"
        fetch_audit_repository(repo, meta["url"], meta["ref"], old, new)
        if name == "kernel_patches":
            new = retain_kernel_patches_pin_if_semantically_current(repo, meta["url"], old, new, workspace)
        if name == "kernel_patches" and old != new and not kernel_patches_freshness.forward_relation(repo, old, new):
            relation, evidence = kernel_patches_freshness.bridge_component_relation(repo, old, new, workspace, "android15-6.6")
            evidence["reverse_commit_count"] = None
        else:
            relation, evidence = relation_for(repo, old, new)
        repositories[name] = repo
        parts[name] = {**meta, "old": old, "new": new, "relation": relation, **evidence}
    bakasu_contract.workspace_profile(workspace, 'android15')
    root_selection = discover_root_source(workspace, audit_root)
    parts[ROOT_COMPONENT] = root_selection['component']
    source_inputs = refresh_source_contract.audit(workspace, repositories, parts, "android15-6.6", audit_root)
    atomic_write(audit_root / "source-input-contracts.json",
                 (json.dumps(source_inputs, indent=2, sort_keys=True) + "\n").encode())
    for name, meta in COMPONENTS.items():
        if ls_remote(meta["url"], meta["ref"]) != observed_heads[name]:
            raise RefreshError(f"ref moved during review: {name}")
    expected_source_head = (
        source_transition["new_head"] if source_transition is not None
        else data["selected_head_commit"]
    )
    if ls_remote(COMMON_URL, data["source_branch_ref"]) != expected_source_head:
        raise RefreshError("selected source branch moved during deterministic review")
    if ls_remote(MANIFEST_URL, manifest_ref) != manifest_live_head:
        raise RefreshError("kernel manifest branch moved during deterministic review")
    calibration = calibration_state(data, current_epoch=refresh_source_contract.gki.wild_build_epoch(data))
    recalibration_requested = calibration in {"pending", "stale"}
    changed = (nomount_changed or recalibration_requested or source_transition is not None or
               any(x["old"] != x["new"] for x in parts.values()))
    head = run(["git", "-C", str(workspace), "rev-parse", "HEAD"]).stdout.decode().strip()
    calibration_required = changed
    source_candidate = data
    if source_transition is not None:
        source_candidate = json.loads(json.dumps(data))
        source_candidate.update(
            selected_head_commit=source_transition["new_head"],
            kernel_version=source_transition["kernel_version"],
            sublevel=source_transition["sublevel"],
            source_date_epoch=source_transition["source_date_epoch"],
            source_date_iso8601=source_transition["source_date_iso8601"],
            resolved_manifest=source_transition["resolved_manifest"],
            build_identity=source_transition["build_identity"],
        )
    plan = {"schema_version": PLAN_SCHEMA, "family": "android15-6.6", "root_implementation": "bakasu", "base_repository_commit": head, "nomount": nomount,
            "calibration_required": calibration_required, "changes_detected": changed,
            "policy": {"selected_source": (
                           "pinned-live-lts-head-bounded-forward-retarget"
                           if source_transition is not None
                           else "pinned-live-lts-head-fail-if-branch-advances"),
                       "toolchain": "immutable-experimental-zyc-clang-18.0.0git-20240124-fulllto", "rewrites": "fail-closed"},
            "components": parts,
            refresh_source_contract.DROIDSPACES_FIELD: source_inputs[refresh_source_contract.DROIDSPACES_FIELD],
            "susfs_patches": bakasu_contract.patches(root_selection["identity"]),
            "kernelsu": root_selection["identity"], "bakasu_source": source_proof(root_selection),
            "root_selection": root_selection,
            "selected_source": selected_source_identity(source_candidate),
            "resolved_manifest": source_candidate["resolved_manifest"], "official_toolchain": data["official_toolchain"],
            **({"recalibration_requested": True} if recalibration_requested else {}),
            **({"source_transition": source_transition} if source_transition is not None else {})}
    if susfs_patch_contract.load_contract(workspace) != patch_identity:
        raise RefreshError("SUSFS auxiliary contract moved during review")
    nomount_refresh.assert_transition_live(nomount, ls_remote)
    validate_plan(plan, data, workspace=workspace)
    atomic_write(output_path, (json.dumps(plan, indent=2, sort_keys=True) + "\n").encode()); return plan

def main() -> int:
    parser = argparse.ArgumentParser(); parser.add_argument("--root", type=pathlib.Path, default=pathlib.Path.cwd())
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("discover"); d.add_argument("--audit-dir", type=pathlib.Path, required=True); d.add_argument("--output", type=pathlib.Path, required=True)
    a = sub.add_parser("apply"); a.add_argument("--plan", type=pathlib.Path, required=True); a.add_argument("--expected-plan-sha256", required=True)
    a.add_argument("--preserve-inputs", action="store_true")
    a.add_argument("--compiler-only", action="store_true")
    state_parser = sub.add_parser("calibration-state")
    state_parser.add_argument("--build-epoch", type=int)
    v = sub.add_parser("validate-plan"); v.add_argument("--plan", type=pathlib.Path, required=True)
    f = sub.add_parser("freeze"); f.add_argument("--result", type=pathlib.Path, required=True); f.add_argument("--plan", type=pathlib.Path, required=True); f.add_argument("--expected-plan-sha256", required=True); f.add_argument("--approving-actor", required=True)
    c = sub.add_parser("correlate-child"); c.add_argument("--runs", type=pathlib.Path, required=True); c.add_argument("--before-run-id", type=int, required=True); c.add_argument("--final-sha", required=True); c.add_argument("--ready-branch", required=True); c.add_argument("--parent-run-id", required=True); c.add_argument("--plan-sha256", required=True); c.add_argument("--refresh-changed", required=True); c.add_argument("--calibration-performed", required=True)
    args = parser.parse_args(); root = args.root.resolve(); cfg = root / ".github/config/android15-6.6.json"
    try:
        if pathlib.Path(run(["git", "-C", str(root), "rev-parse", "--show-toplevel"]).stdout.decode().strip()).resolve() != root: raise RefreshError("--root must be exact repository root")
        head = run(["git", "-C", str(root), "rev-parse", "HEAD"]).stdout.decode().strip()
        if args.command == "discover":
            discover(cfg, args.audit_dir.resolve(), args.output.resolve())
        elif args.command == "apply":
            plan_data = load_bound_plan(args.plan, args.expected_plan_sha256)
            if plan_data.get("base_repository_commit") != head: raise RefreshError("plan is not candidate-bound")
            if plan_data.get("schema_version") != PLAN_SCHEMA:
                raise RefreshError("new refresh applications require a NoMount-bound plan")
            print("changed" if apply_plan(cfg, root / "reproducibility/android15-6.6-component-refresh.json", plan_data, asset_dir=args.plan.parent, preserve_inputs=args.preserve_inputs, compiler_only=args.compiler_only) else "unchanged")
        elif args.command == "calibration-state":
            data = json.loads(cfg.read_text())
            print(calibration_state(data, current_epoch=(args.build_epoch if args.build_epoch is not None
                  else refresh_source_contract.gki.wild_build_epoch(data))))
        elif args.command == "validate-plan":
            validate_plan(json.loads(args.plan.read_text()), json.loads(cfg.read_text()), applied=True)
            reprove_root_source(root, selection=json.loads(args.plan.read_text()).get("root_selection"), applied=True)
            print("valid")
        elif args.command == "freeze":
            freeze_calibration(cfg, args.result, args.plan, root / "reproducibility/android15-6.6-component-refresh-approval.json", head, os.environ["GITHUB_RUN_ID"], os.environ.get("GITHUB_RUN_ATTEMPT", "1"), args.approving_actor, args.expected_plan_sha256)
        else:
            response = json.loads(args.runs.read_text()); match = correlate_child_run(response["workflow_runs"], before_run_id=args.before_run_id, final_sha=args.final_sha, ready_branch=args.ready_branch, parent_run_id=args.parent_run_id, plan_sha256=args.plan_sha256, refresh_changed=args.refresh_changed, calibration_performed=args.calibration_performed)
            if match: print(match["id"])
    except (OSError, KeyError, ValueError, json.JSONDecodeError, RefreshError, nomount_contract.ContractError, susfs_patch_contract.ContractError, refresh_source_contract.ContractError, kernel_patches_freshness.SemanticFreshnessError) as error:
        print(f"ERROR: {error}", file=sys.stderr); return 1
    return 0


def pending_calibration():
    return json.loads(bakasu_contract.RECORD.read_text())["calibration"]


def source_proof(selection=None):
    return bakasu_contract.source_proof(selection)


def pending_calibration_source(data, nomount=None):
    return pending_calibration()["source"]


def calibration_state(data, nomount=None, *, current_epoch=None):
    try:
        state = bakasu_contract.calibration_state(data, current_epoch=current_epoch)
    except ValueError as error:
        raise RefreshError(str(error)) from error
    if nomount is None:
        report = NOMOUNT_CONTRACT.resolve().parents[2] / "reproducibility/android15-6.6-component-refresh.json"
        if report.is_file():
            plan = json.loads(report.read_text())
            if plan.get("schema_version") == PLAN_SCHEMA and reviewed_nomount(plan) != nomount_identity():
                return "stale"
    return state


def reviewed_nomount(plan):
    if plan.get("schema_version") != PLAN_SCHEMA or plan.get("family") != "android15-6.6":
        raise RefreshError("Android15 Baka plan required")
    pair = plan["nomount"]["new"]
    nomount_refresh.validate_transition(plan["nomount"], pair, applied=True)
    return pair


def committed_nomount():
    return reviewed_nomount(json.loads((NOMOUNT_CONTRACT.resolve().parents[2] /
        "reproducibility/android15-6.6-component-refresh.json").read_text()))


def pinned_root_component():
    return {"name": "BakaSU", "url": bakasu_contract.identity()["repository"],
            "ref": bakasu_source.COMMIT, "old": bakasu_source.COMMIT,
            "new": bakasu_source.COMMIT, "relation": "pinned-boot-tested"}


def discover_root_source(workspace, audit_root):
    """Audit main against this family's committed root, without applying it."""
    ensure_disk_backed(audit_root)
    old = json.loads((workspace / '.github/config/android15-6.6.json').read_text())['dependencies']['bakasu']
    return refresh_source_contract.discover_bakasu(
        old, 'android15-6.6', audit_root, ls_remote, fetch_audit_repository, git_text,
        lambda repository: run(
            ['git', f'--git-dir={repository}', 'fetch', '--force', '--no-tags',
             refresh_source_contract.BAKASU_URL, '+refs/tags/*:refs/tags/*']))


def reprove_root_source(workspace, audit_root=None, *, selection=None, applied=False):
    """Reprove a selected main snapshot, or the immutable historical root proof."""
    if audit_root is None:
        scratch = pathlib.Path(os.environ["TMPDIR"])
        ensure_disk_backed(scratch)
        with tempfile.TemporaryDirectory(prefix="baka-proof-", dir=scratch) as directory:
            return reprove_root_source(workspace, pathlib.Path(directory), selection=selection, applied=applied)
    if selection is not None:
        old = json.loads((workspace / '.github/config/android15-6.6.json').read_text())['dependencies']['bakasu']
        if (selection.get('family') != 'android15-6.6'
                or old != selection.get('component', {}).get('new' if applied else 'old')):
            raise RefreshError('BakaSU selected source family/pin mismatch')
        actual = refresh_source_contract.discover_bakasu(
            selection['component']['old'], 'android15-6.6', audit_root,
            ls_remote, fetch_audit_repository, git_text,
            lambda repository: run(
                ['git', f'--git-dir={repository}', 'fetch', '--force', '--no-tags',
                 refresh_source_contract.BAKASU_URL, '+refs/tags/*:refs/tags/*']))
        if actual != selection:
            raise RefreshError('BakaSU selected source proof changed')
        return actual['transformation']
    if bakasu_contract.workspace_profile(workspace, 'android15')['kernelsu_identity'] != bakasu_contract.identity():
        raise RefreshError('historical BakaSU reproof cannot authorize selected active root')
    repository = audit_root / "bakasu.git"
    root = pinned_root_component()
    fetch_audit_repository(repository, root["url"], root["ref"], root["old"], root["new"])
    for path, expected in bakasu_source.IMMUTABLE.items():
        refresh_source_contract.fixed_blob(repository, root["new"], path, expected)
    paths = ("kernel/Kbuild", "kernel/tools/susfs_compat.mk")
    before = [refresh_source_contract.blob(repository, root["new"], path)[0] for path in paths]
    after = bakasu_source.transform(*(raw.decode() for raw in before))
    evidence = {path: {"before_sha256": sha256_bytes(raw), "after_sha256": sha256_bytes(transformed.encode())}
                for path, raw, transformed in zip(paths, before, after)}
    if evidence != source_proof():
        raise RefreshError("Baka source proof mismatch")
    return evidence


def validate_plan(plan, data, *, applied=False, nomount=None, workspace=None):
    validate_config(data, nomount)
    required = {"schema_version", "family", "root_implementation", "base_repository_commit",
                "calibration_required", "changes_detected", "policy", "components", "kernelsu",
                "bakasu_source", "selected_source", "resolved_manifest", "official_toolchain",
                "nomount", "susfs_patches", refresh_source_contract.DROIDSPACES_FIELD}
    optional = {"source_transition", "recalibration_requested", "root_selection"}
    if (not isinstance(plan, dict) or set(plan) - optional != required
            or type(plan.get("schema_version")) is not int or plan["schema_version"] != PLAN_SCHEMA
            or plan.get("family") != "android15-6.6" or plan.get("root_implementation") != "bakasu"
            or not HEX40.fullmatch(str(plan.get("base_repository_commit", "")))):
        raise RefreshError("Baka refresh plan header/schema mismatch")
    try:
        selection = bakasu_contract.plan_selection(plan, 'android15', data['dependencies']['bakasu'], applied=applied)
    except ValueError as error:
        raise RefreshError(str(error)) from error
    if (applied and plan['kernelsu'] != data['kernelsu_identity']
            or plan["official_toolchain"] != data["official_toolchain"]):
        raise RefreshError("Baka root/source/toolchain identity mismatch")
    require_susfs_patch_plan(plan)
    pair = nomount if nomount is not None else nomount_identity()
    nomount_changed = nomount_refresh.validate_transition(plan["nomount"], pair, applied=applied)
    transition = plan.get("source_transition")
    policy = {"selected_source": "pinned-live-lts-head-bounded-forward-retarget" if transition is not None
              else "pinned-live-lts-head-fail-if-branch-advances",
              "toolchain": "immutable-experimental-zyc-clang-18.0.0git-20240124-fulllto", "rewrites": "fail-closed"}
    if plan["policy"] != policy:
        raise RefreshError("refresh policy mismatch")
    parts = plan["components"]
    if not isinstance(parts, dict) or set(parts) != set(COMPONENTS) | {ROOT_COMPONENT}:
        raise RefreshError("refresh component set mismatch")
    validate_component_evidence(parts, data, applied=applied, workspace=workspace)
    refresh_source_contract.validate_droidspaces_evidence(plan, data["droidspaces_contract"], applied=applied, require=True)
    candidate = validate_source_transition(transition, data, applied=applied) if transition is not None else data
    if (plan["selected_source"] != selected_source_identity(candidate)
            or plan["resolved_manifest"] != candidate["resolved_manifest"]):
        raise RefreshError("selected source/manifest mismatch")
    state = calibration_state(data, nomount, current_epoch=None if applied else refresh_source_contract.gki.wild_build_epoch(data))
    recalibration = plan.get("recalibration_requested", False)
    if "recalibration_requested" in plan and recalibration is not True:
        raise RefreshError("recalibration request malformed")
    if not applied and recalibration != (state in {"pending", "stale"}):
        raise RefreshError("recalibration request mismatch")
    changed = nomount_changed or recalibration or transition is not None or calibration_required_for_components(parts)
    if plan["changes_detected"] is not changed or plan["calibration_required"] is not changed:
        raise RefreshError("refresh/calibration decision mismatch")
    if applied and plan["calibration_required"] and state not in {"pending", "frozen"}:
        raise RefreshError("applied calibration state mismatch")


def committed_component_contract(plan, data, *, nomount=None):
    pair = reviewed_nomount(plan) if nomount is None else nomount
    validate_plan(plan, data, applied=True, nomount=pair)
    return {"dependencies": data["dependencies"], "kernelsu_identity": data["kernelsu_identity"]}

def validate_component_evidence(parts, data, *, applied, workspace):
    def checked_paths(value, label):
        if not isinstance(value, list) or len(value) != len(set(value)):
            raise RefreshError(f"{label} changed-path evidence is malformed")
        for line in value:
            if not isinstance(line, str) or not line or "\x00" in line:
                raise RefreshError(f"{label} changed-path evidence is malformed")
            fields = line.split("\t")
            for path_text in fields[1:] if len(fields) > 1 else fields:
                path = pathlib.PurePosixPath(path_text)
                if path.is_absolute() or ".." in path.parts:
                    raise RefreshError(f"{label} changed-path evidence is unsafe")

    def checked_standard_evidence(item, relation, label):
        if not HEX40.fullmatch(str(item.get("old_tree", ""))) or not HEX40.fullmatch(str(item.get("new_tree", ""))):
            raise RefreshError(f"{label} tree evidence is malformed")
        checked_paths(item.get("changed_paths"), label)
        forward, reverse = item.get("forward_commit_count"), item.get("reverse_commit_count")
        if not isinstance(forward, int) or isinstance(forward, bool) or forward < 0 or not isinstance(reverse, int) or isinstance(reverse, bool) or reverse < 0:
            raise RefreshError(f"{label} ancestry counts are malformed")
        if relation == "unchanged" and not (item["old"] == item["new"] and item["old_tree"] == item["new_tree"] and not item["changed_paths"] and forward == reverse == 0):
            raise RefreshError(f"{label} unchanged evidence is inconsistent")
        if relation == "forward" and not (item["old"] != item["new"] and item["old_tree"] != item["new_tree"] and item["changed_paths"] and forward > 0 and reverse == 0):
            raise RefreshError(f"{label} forward evidence is inconsistent")
        if relation == "equivalent-tree" and not (item["old"] != item["new"] and item["old_tree"] == item["new_tree"] and not item["changed_paths"]):
            raise RefreshError(f"{label} equivalent-tree evidence is inconsistent")
    for name, meta in COMPONENTS.items():
        item = parts[name]
        if (not isinstance(item, dict) or any(item.get(key) != value for key, value in meta.items())
                or item.get("new" if applied else "old") != data["dependencies"][name]
                or not all(HEX40.fullmatch(str(item.get(key, ""))) for key in ("old", "new"))):
            raise RefreshError(f"stale or malformed component: {name}")
        relation = item.get("relation")
        if name == "kernel_patches" and relation == kernel_patches_freshness.BRIDGE_RELATION:
            kernel_patches_freshness.validate_bridge_evidence(item, workspace or pathlib.Path(__file__).resolve().parents[1], "android15-6.6")
            continue
        keys = {"name", "url", "ref", "old", "new", "relation", "old_tree", "new_tree",
                "new_subject", "changed_paths", "forward_commit_count", "reverse_commit_count"}
        if set(item) != keys or relation not in {"unchanged", "forward", "equivalent-tree"} or not isinstance(item["new_subject"], str):
            raise RefreshError(f"component evidence schema mismatch: {name}")
        checked_standard_evidence(item, relation, name)


if __name__ == "__main__":
    raise SystemExit(main())
