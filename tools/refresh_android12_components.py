#!/usr/bin/env python3
"""Fail-closed Android 12/5.10 component refresh and calibration freezer."""

from __future__ import annotations

import argparse
import ast
import hashlib
import hmac
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from datetime import datetime, timezone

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
NOMOUNT_CONTRACT = pathlib.Path(__file__).resolve().parents[1] / ".github/config/nomount.json"
def nomount_identity():
    return nomount_contract.load_contract(NOMOUNT_CONTRACT)
SUSFS_PATCH_IDENTITY = susfs_patch_contract.load_contract(pathlib.Path(__file__).resolve().parents[1])
RAM_FS = {"tmpfs", "ramfs", "devtmpfs"}
COMMON_URL = "https://android.googlesource.com/kernel/common"
MANIFEST_URL = "https://android.googlesource.com/kernel/manifest"
NETWORK_ATTEMPTS = 5
NETWORK_RETRY_DELAY = 5
# Upper bound for one git invocation; a stalled transfer becomes a retryable failure.
COMMAND_TIMEOUT = 1800
MAX_SOURCE_FORWARD_COMMITS = 1024
CURRENT_TOOLCHAIN_POLICY = (
    "immutable-experimental-zyc-clang-17.0.0-20230725-fulllto"
)
RUN_562_PLAN_SHA256 = (
    "1b3b282fc715ff1b9dd4f88e74efa6c40d9bafb9913bc86e9c4ae9562eda2abc"
)
RUN_562_APPROVAL_SHA256 = (
    "579473628b8fe52e90656c2a28c02b86aacc2759da8e8247106acc2595a6ab8a"
)
RUN_562_CANDIDATE_PARENT = "ab49806c99cd74c77ce880b5dd2230a709f84a6a"
RUN_562_CANDIDATE = "a579e5da9c2b4384030700db895285c33ae165bf"
RUN_562_CLEAN_CCACHE_COMMIT = "587d7e67b70c556cf2d7b555616d09f012c88064"
RUN_562_HISTORICAL_REPOSITORY_COMMIT = "b3570b54a07cfbc7ca254de438ac4f70e4f632db"
RUN_562_CLEAN_CCACHE_CALIBRATION_SOURCE = (
    "clean-ccache-calibration-commit-"
    f"{RUN_562_CLEAN_CCACHE_COMMIT}-refresh-run-562"
)
RUN_562_HISTORICAL_TOOLCHAIN_POLICY = (
    "immutable-experimental-clang-r487747c-fulllto"
)

COMPONENTS: OrderedDict[str, dict[str, str]] = OrderedDict(
    [
        (
            "SUSFS_COMMIT",
            {
                "name": "SUSFS",
                "url": "https://gitlab.com/simonpunk/susfs4ksu.git",
                "ref": "refs/heads/gki-android12-5.10",
            },
        ),
        (
            "KERNEL_PATCHES_COMMIT",
            {
                "name": "kernel_patches",
                "url": "https://github.com/WildKernels/kernel_patches.git",
                "ref": "refs/heads/main",
            },
        ),
        (
            "ANYKERNEL_COMMIT",
            {
                "name": "AnyKernel3",
                "url": "https://github.com/WildKernels/AnyKernel3.git",
                "ref": "refs/heads/gki-2.0",
            },
        ),
        (
            "BASEBAND_GUARD_COMMIT",
            {
                "name": "Baseband-guard",
                "url": "https://github.com/vc-teahouse/Baseband-guard.git",
                "ref": "refs/heads/main",
            },
        ),
        (
            "DROIDSPACES_COMMIT",
            {
                "name": "Droidspaces-OSS",
                "url": "https://github.com/ravindu644/Droidspaces-OSS.git",
                "ref": "refs/heads/main",
            },
        ),
    ]
)

class RefreshError(RuntimeError):
    pass


def run(command: list[str], *, cwd: pathlib.Path | None = None, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            command,
            cwd=cwd,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            timeout=COMMAND_TIMEOUT,
        )
    except subprocess.CalledProcessError as error:
        stderr = error.stderr.decode(errors="replace").strip()
        raise RefreshError(f"command failed ({' '.join(command)}): {stderr}") from error
    except subprocess.TimeoutExpired as error:
        raise RefreshError(f"command timed out after {COMMAND_TIMEOUT}s ({' '.join(command)})") from error


def run_network(
    command: list[str],
    *,
    label: str,
    cwd: pathlib.Path | None = None,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess:
    last_error: RefreshError | None = None
    run_kwargs = {}
    if cwd is not None:
        run_kwargs["cwd"] = cwd
    if input_bytes is not None:
        run_kwargs["input_bytes"] = input_bytes
    for attempt in range(1, NETWORK_ATTEMPTS + 1):
        try:
            return run(command, **run_kwargs)
        except RefreshError as error:
            last_error = error
            if attempt < NETWORK_ATTEMPTS:
                print(
                    f"{label} attempt {attempt}/{NETWORK_ATTEMPTS} failed; "
                    f"retrying in {NETWORK_RETRY_DELAY}s",
                    file=sys.stderr,
                )
                time.sleep(NETWORK_RETRY_DELAY)
    raise RefreshError(
        f"{label} failed after {NETWORK_ATTEMPTS} attempts"
    ) from last_error


def one_assignment(text: str, name: str) -> str:
    matches = re.findall(rf'^readonly {re.escape(name)}="([^"]*)"$', text, re.MULTILINE)
    if len(matches) != 1:
        raise RefreshError(f"expected exactly one readonly assignment for {name}, found {len(matches)}")
    return matches[0]


def one_plain_assignment(text: str, name: str) -> str:
    matches = re.findall(rf'^{re.escape(name)}="([^"]*)"$', text, re.MULTILINE)
    if len(matches) != 1:
        raise RefreshError(
            f"expected exactly one assignment for {name}, found {len(matches)}"
        )
    return matches[0]


def replace_assignment(text: str, name: str, expected: str, replacement: str) -> str:
    old = f'readonly {name}="{expected}"'
    new = f'readonly {name}="{replacement}"'
    if text.count(old) != 1:
        raise RefreshError(f"{name} old assignment is absent or ambiguous")
    return text.replace(old, new, 1)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json_sha256(value: object) -> str:
    return sha256_bytes(
        (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()
    )


def is_exact_run_562_plan(plan: dict) -> bool:
    return canonical_json_sha256(plan) == RUN_562_PLAN_SHA256


def sha256_lines(lines: list[str]) -> str:
    return sha256_bytes(("\n".join(lines) + "\n").encode())


def load_bound_plan(plan_path: pathlib.Path, expected: str) -> dict:
    """Decode the exact plan bytes hashed by this refresh run."""
    plan_bytes = plan_path.read_bytes()
    if (
        not HEX64.fullmatch(str(expected))
        or not hmac.compare_digest(sha256_bytes(plan_bytes), expected)
    ):
        raise RefreshError("exact generated plan SHA-256 is required before apply")
    plan = json.loads(plan_bytes)
    if not isinstance(plan, dict):
        raise RefreshError("generated plan must be a JSON object")
    return plan


def atomic_write(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    candidate = path.with_name(path.name + ".refresh-new")
    if candidate.exists() or candidate.is_symlink():
        raise RefreshError(f"refusing pre-existing atomic-write candidate: {candidate}")
    mode = path.stat().st_mode & 0o7777 if path.exists() else None
    try:
        with candidate.open("xb") as stream:
            stream.write(data)
            if mode is not None:
                os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(candidate, path)
    finally:
        if candidate.exists():
            candidate.unlink()


def transactional_write(
    updates: dict[pathlib.Path, bytes], *, deletions: tuple[pathlib.Path, ...] = ()
) -> None:
    """Apply a group with in-process rollback; this is not crash-atomic across files."""
    if set(updates).intersection(deletions) or len(deletions) != len(set(deletions)):
        raise RefreshError("transactional write targets overlap or are ambiguous")
    originals = {
        path: path.read_bytes() if path.exists() else None
        for path in (*updates, *deletions)
    }
    modes = {path: path.stat().st_mode & 0o7777 for path in originals if originals[path] is not None}
    written: list[pathlib.Path] = []
    try:
        for path, data in updates.items():
            atomic_write(path, data)
            written.append(path)
        for path in deletions:
            if originals[path] is None or not path.is_file() or path.is_symlink():
                raise RefreshError(
                    f"transactional deletion target is not an exact regular file: {path}"
                )
            path.unlink()
            written.append(path)
    except Exception as error:
        try:
            for path in reversed(written):
                original = originals[path]
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write(path, original)
                    os.chmod(path, modes[path])
        except Exception as rollback_error:
            raise RefreshError(
                f"multi-file write failed and rollback also failed: {rollback_error}"
            ) from error
        raise


def sync_integrity_hashes(build_text: str, validator_text: str) -> str:
    new_hash = sha256_bytes(build_text.encode())
    validator_old = one_assignment(validator_text, "EXPECTED_BUILD_SCRIPT_SHA256")
    if not HEX64.fullmatch(validator_old):
        raise RefreshError("validator build-script hash is malformed")
    return replace_assignment(
        validator_text,
        "EXPECTED_BUILD_SCRIPT_SHA256",
        validator_old,
        new_hash,
    )


PREVIOUS_HOST_CONTRACT = {
    "host_clang_sha256":
        "b9eda0461a8f6516702a52ff84e866aa4a5e8ddf4dd87ddb3591fd65d9a98882",
    "host_clangxx_sha256":
        "b9eda0461a8f6516702a52ff84e866aa4a5e8ddf4dd87ddb3591fd65d9a98882",
    "host_lld_sha256":
        "dc2832e840e8f419c9b977c933d098e96ac69cb176865569601a2cf89a04600e",
    "host_clang_version": "clang version 23.1.3",
    "host_lld_version": "LLD 23.1.3 (compatible with GNU linkers)",
    "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
    "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
}

CURRENT_HOST_CONTRACT = {
    "host_clang_sha256":
        "b53890006355553d68159ddeafd47586f74d9bf8febee4132763fa0ec84e3b44",
    "host_clangxx_sha256":
        "b53890006355553d68159ddeafd47586f74d9bf8febee4132763fa0ec84e3b44",
    "host_lld_sha256":
        "7f5f9486c8974579a464deaa8b805b1363ad1208d41fe26361f7e32981cdc568",
    "host_clang_version": "clang version 23.1.4",
    "host_lld_version": "LLD 23.1.4 (compatible with GNU linkers)",
    "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
    "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
}
HISTORICAL_REFRESH_PLAN_SHA256 = "c7b1f79167c539b33a71fd63591f6ee1657faedf71e7ef6ab4f00f29b4829347"
HISTORICAL_REFRESH_APPROVAL_SHA256 = "31e25811bee249079ee15edefaa8cd6d67b9c46adf26f11123227d8b731f5386"
HISTORICAL_HOST_CONTRACT = {
    "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
    "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
    "host_clang_sha256": "f974310b4ccab9484d1f42b6b837e155a4d248367a0f6418dbb915294445130b",
    "host_clangxx_sha256": "955bd814c506adcea90adb82ad5aca6c2271ce60db5519d702e7cd60818b39aa",
    "host_lld_sha256": "aabfecb621bbf23625fffd8d21be00d8a928e60aba60298e1b32b70afd954bcf",
    "host_clang_version": "clang version 22.1.8",
    "host_lld_version": "LLD 22.1.8 (compatible with GNU linkers)",
}


def current_host_contract(build_text: str) -> dict:
    host = {key: one_assignment(build_text, key.upper()) for key in CURRENT_HOST_CONTRACT}
    if host != CURRENT_HOST_CONTRACT:
        raise RefreshError("current host contract drifted")
    return host


def validate_recorded_host_contract(host, build_text, *, historical=False):
    """Only baseline/sibling evidence may retain the exact previous host."""
    current = current_host_contract(build_text)
    if host != current and not (historical and host == PREVIOUS_HOST_CONTRACT):
        raise RefreshError("recorded host contract differs from current build")


def validate_refresh_baseline_migration(plan_bytes, approval_bytes, build_text, *, plan_path, bindings):
    """Old Next evidence cannot authorize the Baka build or calibration."""
    raise RefreshError("Android12 Baka baseline alignment required; historical Next evidence is not reusable")


def calibration_binding_region(validator_text: str) -> re.Match:
    matches = list(re.finditer(
        r"^    frozen_calibrations_by_evidence_sha256 = (\{.*?^    \})",
        validator_text, re.MULTILINE | re.DOTALL,
    ))
    if len(matches) != 1:
        raise RefreshError("validator calibration binding owner is absent or ambiguous")
    return matches[0]


def calibration_bindings(validator_text: str) -> dict:
    match = calibration_binding_region(validator_text)
    try:
        bindings = ast.literal_eval(match[1])
    except (ValueError, SyntaxError) as error:
        raise RefreshError("validator calibration binding is malformed") from error
    if not isinstance(bindings, dict):
        raise RefreshError("validator calibration binding is not a mapping")
    return bindings


def validate_calibration_binding(approval: dict, build_text: str, bindings: dict, *, workspace=None, historical_host=False) -> None:
    selection = bakasu_contract.active_selection(
        workspace if workspace is not None else NOMOUNT_CONTRACT.resolve().parents[2], 'android12')
    if any(approval.get(k) != v or bindings.get(approval.get("calibration_sha256"), {}).get(k) != v
           for k, v in root_binding(selection).items()):
        raise RefreshError("Android12 Baka calibration binding missing; baseline alignment required")
    _validate_calibration_binding(approval, build_text, bindings)
    validate_recorded_host_contract(bindings[approval["calibration_sha256"]].get("host_contract"),
                                    build_text, historical=historical_host)


def _validate_calibration_binding(approval: dict, build_text: str, bindings: dict) -> None:
    binding = bindings.get(approval.get("calibration_sha256"))
    if not isinstance(binding, dict):
        raise RefreshError("Android12 calibration binding evidence is unknown")
    if approval.get("status") == "calibration-carried-forward-unconsumed-kernel-patches":
        expected_source = (
            f"forgejo-refresh-run-{binding['forgejo_run_id']}-commit-"
            f"{binding['candidate_repository_commit']}"
        )
        if approval.get("calibration_source") != expected_source:
            raise RefreshError("carried Android12 calibration binding source changed")
    else:
        for field in ("candidate_repository_commit", "forgejo_run_id", "forgejo_run_attempt"):
            if approval.get(field) != binding[field]:
                raise RefreshError(f"Android12 calibration binding changed: {field}")
    # Missing fields predate automatic refresh and belong only to the immutable
    # legacy pair. Never infer their identity from a newer plan or live contract.
    approved_pair = approval.get("nomount")
    if "nomount" not in binding and "nomount" not in approval:
        approved_pair = nomount_contract.LEGACY_CONTRACT
    if approved_pair != binding.get("nomount", nomount_contract.LEGACY_CONTRACT):
        raise RefreshError("Android12 calibration binding NoMount pair changed")
    for name in ("EXPECTED_NORMAL_IMAGE_SHA256", "EXPECTED_NORMALIZED_CONFIG_SHA256"):
        if not hmac.compare_digest(one_assignment(build_text, name), binding[name]):
            raise RefreshError(f"Android12 calibration binding changed: {name}")


def sync_calibration_binding(validator_text: str, digest: str, binding: dict) -> str:
    bindings = calibration_bindings(validator_text)
    if digest in bindings and bindings[digest] != binding:
        raise RefreshError("refusing to rewrite historical calibration binding")
    bindings[digest] = binding
    match = calibration_binding_region(validator_text)
    rendered = json.dumps(bindings, indent=4, sort_keys=True).replace("\n", "\n    ")
    return validator_text[:match.start(1)] + rendered + validator_text[match.end(1):]


def source_timestamp_identity(build_text: str) -> dict:
    build_date = one_assignment(build_text, "FIXED_BUILD_DATE")
    epoch_text = one_assignment(build_text, "FIXED_SOURCE_DATE_EPOCH")
    try:
        parsed = datetime.strptime(build_date, "%Y-%m-%d %H:%M:%S UTC").replace(
            tzinfo=timezone.utc
        )
        epoch = int(epoch_text)
    except (ValueError, OverflowError) as error:
        raise RefreshError("selected source timestamp identity is malformed") from error
    if epoch <= 0 or int(parsed.timestamp()) != epoch:
        raise RefreshError("selected source timestamp identity is inconsistent")
    return {
        "source_date_epoch": epoch,
        "source_date_iso8601": parsed.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_build_date": build_date,
    }


def selected_source_identity(build_text: str) -> dict:
    source_timestamp_identity(build_text)
    return {
        "source_mode": one_assignment(build_text, "SOURCE_MODE"),
        "branch_ref": one_assignment(build_text, "SOURCE_BRANCH_REF"),
        "selected_head_commit": one_assignment(build_text, "SELECTED_HEAD_COMMIT"),
        "kernel_version": one_assignment(build_text, "SELECTED_KERNEL_VERSION"),
        "kmi_generation": int(one_assignment(build_text, "KMI_GENERATION")),
        "manifest_branch": one_assignment(build_text, "MANIFEST_BRANCH"),
        "manifest_head": one_assignment(build_text, "MANIFEST_HEAD"),
        "patchlevel_baseline": {
            "tag": one_assignment(build_text, "PATCHLEVEL_BASELINE_TAG"),
            "tag_ref": one_assignment(build_text, "PATCHLEVEL_BASELINE_TAG_REF"),
            "tag_object": one_assignment(build_text, "PATCHLEVEL_BASELINE_TAG_OBJECT"),
            "peeled_commit": one_assignment(
                build_text, "PATCHLEVEL_BASELINE_PEELED_COMMIT"
            ),
        },
    }


def resolved_manifest_identity(build_text: str) -> dict:
    return {
        "path": one_assignment(build_text, "RESOLVED_MANIFEST_RELATIVE_PATH"),
        "sha256": one_assignment(build_text, "RESOLVED_MANIFEST_SHA256"),
        "project_count": int(
            one_assignment(build_text, "RESOLVED_MANIFEST_PROJECT_COUNT")
        ),
    }


def _expected_source_derived_contract(
    build_text: str, head: str, kernel_version: str | None = None, *, nomount_pair=None
) -> dict:
    pair = nomount_identity() if nomount_pair is None else nomount_pair
    source_short = head[:7]
    if kernel_version is None:
        kernel_version = one_assignment(build_text, "SELECTED_KERNEL_VERSION")
    kmi = int(one_assignment(build_text, "KMI_GENERATION"))
    toolchain = one_assignment(build_text, "TOOLCHAIN_NAME")
    lto = one_assignment(build_text, "LTO_MODE")
    if toolchain != "zyc-clang-17.0.0-20230725" or lto != "full":
        raise RefreshError("selected source-derived toolchain identity is inconsistent")
    toolchain_artifact_id = "zyc-clang17"
    artifact_stem = f"gki-a12-{kernel_version}"
    build_dir = (
        f"${{GKI_BUILD_ROOT:-${{HOST_CACHE_ROOT}}/gki/gki-build-{kernel_version}-lts-head-{source_short}-"
        f"{toolchain_artifact_id}-{lto}lto}}"
    )
    return {
        "source_short": source_short,
        "output_name": artifact_stem + ".zip",
        "artifact_stem": artifact_stem,
        "build_dir": build_dir,
        "cleanup_allowlist": "$BUILD_DIR",
        "kernel_release": f"{kernel_version}-android12-Wild",
        "pending_calibration_source": (
            f"{kernel_version}-lts-head-{source_short}-experimental-"
            f"{toolchain_artifact_id}-"
            f"{lto}lto-{nomount_contract.pending_identity_label(pair)}"
            + (f"-susfs-{susfs_patch_contract.identity_digest(SUSFS_PATCH_IDENTITY)}-open-redirect-y-pending"
               if "tools/susfs_patch_contract.py" in build_text else "")
        ),
    }


def source_derived_contract(build_text: str, *, nomount_pair=None) -> dict:
    expected = _expected_source_derived_contract(
        build_text, one_assignment(build_text, "SELECTED_HEAD_COMMIT"), nomount_pair=nomount_pair
    )
    actual = {
        "output_name": one_assignment(build_text, "OUTPUT_NAME"),
        "build_dir": one_plain_assignment(build_text, "BUILD_DIR"),
        "cleanup_allowlist": one_assignment(
            build_text, "CLEANUP_BUILD_DIR_ALLOWLIST"
        ),
        "kernel_release": one_assignment(build_text, "EXPECTED_KERNEL_RELEASE"),
    }
    if (
        actual["output_name"] != expected["output_name"]
        or actual["build_dir"] != expected["build_dir"]
        or actual["cleanup_allowlist"] != expected["cleanup_allowlist"]
        or actual["kernel_release"] != expected["kernel_release"]
    ):
        raise RefreshError("selected source-derived build identity is inconsistent")
    return expected


def _replace_required_text(
    text: str, old: str, new: str, label: str, *, minimum: int = 1
) -> str:
    if old == new:
        return text
    count = text.count(old)
    if count < minimum:
        raise RefreshError(f"{label} old identity is absent")
    return text.replace(old, new)


def retarget_build_contract(build_text: str, transition: dict) -> str:
    """Rewrite every source-derived build-script identity as one checked unit."""
    old_head = str(transition["old_head"])
    new_head = str(transition["new_head"])
    old_version = str(transition["old_kernel_version"])
    new_version = str(transition["kernel_version"])
    old_contract = _expected_source_derived_contract(
        build_text, old_head, old_version
    )
    new_contract = _expected_source_derived_contract(
        build_text, new_head, new_version
    )
    replacements = (
        (old_head, new_head, "selected source head", 2),
        (
            str(transition["manifest_transition"]["old_sha256"]),
            str(transition["manifest_transition"]["new_sha256"]),
            "resolved manifest digest",
            2,
        ),
        (
            str(transition["old_source_build_date"]),
            str(transition["source_build_date"]),
            "selected source build date",
            1,
        ),
        (
            str(transition["old_source_date_epoch"]),
            str(transition["source_date_epoch"]),
            "selected source epoch",
            1,
        ),
        (
            old_contract["output_name"],
            new_contract["output_name"],
            "selected source output name",
            1,
        ),
        (
            old_contract["build_dir"],
            new_contract["build_dir"],
            "selected source cleanup allowlist",
            1,
        ),
        (
            old_contract["kernel_release"],
            new_contract["kernel_release"],
            "selected source kernel release",
            1,
        ),
        (
            str(transition["manifest_transition"]["old_path"]),
            str(transition["manifest_transition"]["new_path"]),
            "selected source resolved manifest path",
            1,
        ),
        (
            f'readonly SUBLEVEL="{transition["old_sublevel"]}"',
            f'readonly SUBLEVEL="{transition["sublevel"]}"',
            "selected source sublevel",
            1,
        ),
        (
            old_version,
            new_version,
            "selected kernel version",
            2,
        ),
        (
            old_contract["pending_calibration_source"],
            new_contract["pending_calibration_source"],
            "selected source pending calibration identity",
            0,
        ),
        (
            old_contract["artifact_stem"],
            new_contract["artifact_stem"],
            "selected source artifact stem",
            0,
        ),
        (
            old_contract["source_short"],
            new_contract["source_short"],
            "selected source short identity",
            0,
        ),
    )
    updated = build_text
    for old, new, label, minimum in replacements:
        updated = _replace_required_text(
            updated, old, new, label, minimum=minimum
        )
    if selected_source_identity(updated) != {
        **selected_source_identity(build_text),
        "selected_head_commit": new_head,
        "kernel_version": new_version,
    }:
        raise RefreshError("selected source identity did not retarget atomically")
    if source_timestamp_identity(updated) != {
        "source_date_epoch": transition["source_date_epoch"],
        "source_date_iso8601": transition["source_date_iso8601"],
        "source_build_date": transition["source_build_date"],
    }:
        raise RefreshError("selected source timestamp did not retarget atomically")
    if source_derived_contract(updated) != new_contract:
        raise RefreshError("selected source-derived identities did not retarget atomically")
    return updated


def retarget_owned_contract_text(
    text: str, transition: dict, build_text: str
) -> str:
    """Update source-derived literals in a reviewed repository-owned contract."""
    old_head = str(transition["old_head"])
    new_head = str(transition["new_head"])
    old_version = str(transition["old_kernel_version"])
    new_version = str(transition["kernel_version"])
    old_contract = _expected_source_derived_contract(
        build_text, old_head, old_version
    )
    new_contract = _expected_source_derived_contract(
        build_text, new_head, new_version
    )
    replacements = (
        (old_head, new_head),
        (
            str(transition["manifest_transition"]["old_sha256"]),
            str(transition["manifest_transition"]["new_sha256"]),
        ),
        (
            str(transition["old_source_build_date"]),
            str(transition["source_build_date"]),
        ),
        (
            str(transition["old_source_date_epoch"]),
            str(transition["source_date_epoch"]),
        ),
        (old_contract["output_name"], new_contract["output_name"]),
        (old_contract["artifact_stem"], new_contract["artifact_stem"]),
        (old_contract["build_dir"], new_contract["build_dir"]),
        (old_contract["kernel_release"], new_contract["kernel_release"]),
        (
            str(transition["manifest_transition"]["old_path"]),
            str(transition["manifest_transition"]["new_path"]),
        ),
        (
            f'SUBLEVEL="{transition["old_sublevel"]}"',
            f'SUBLEVEL="{transition["sublevel"]}"',
        ),
        (
            old_contract["pending_calibration_source"],
            new_contract["pending_calibration_source"],
        ),
        (old_version, new_version),
        (old_contract["source_short"], new_contract["source_short"]),
    )
    updated = text
    for old, new in replacements:
        if old != new:
            updated = updated.replace(old, new)
    return updated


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
            raise RefreshError(
                "resolved manifest project identity is malformed or ambiguous"
            )
        projects[identity] = project
    return projects


def _project_inventory_sha256(
    projects: dict[tuple[str, str], ET.Element],
) -> str:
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
    return sha256_bytes(
        json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode()
    )


def prove_source_manifest_project_scope(
    old_manifest: bytes,
    new_manifest: bytes,
    old_head: str,
    new_head: str,
    source_branch_ref: str,
) -> dict:
    """Prove a resolved-manifest retarget changes only kernel/common revision."""
    old_projects = _resolved_manifest_projects(old_manifest)
    new_projects = _resolved_manifest_projects(new_manifest)
    if (
        len(old_projects) != 11
        or len(new_projects) != 11
        or set(new_projects) != set(old_projects)
    ):
        raise RefreshError("source retarget changed the resolved manifest project set")
    common_identity = ("kernel/common", "common")
    old_common = old_projects.get(common_identity)
    new_common = new_projects.get(common_identity)
    branch = str(source_branch_ref).removeprefix("refs/heads/")
    if (
        old_common is None
        or old_common.get("revision") != old_head
        or old_common.get("upstream") != branch
        or old_common.get("dest-branch") != branch
    ):
        raise RefreshError("committed resolved manifest kernel/common identity changed")
    expected_common = dict(old_common.attrib)
    expected_common["revision"] = new_head
    if (
        new_common is None
        or dict(new_common.attrib) != expected_common
        or list(map(ET.tostring, old_common))
        != list(map(ET.tostring, new_common))
    ):
        raise RefreshError("source retarget changed unexpected kernel/common metadata")

    changed_projects: list[str] = []
    unchanged_projects: dict[tuple[str, str], ET.Element] = {}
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
        "unchanged_projects_sha256": _project_inventory_sha256(
            unchanged_projects
        ),
    }


def _makefile_kernel_version(makefile: str) -> str:
    values: dict[str, str] = {}
    for key in ("VERSION", "PATCHLEVEL", "SUBLEVEL", "EXTRAVERSION"):
        matches = re.findall(rf"(?m)^{key}[ \t]*=[ \t]*(.*)$", makefile)
        if len(matches) != 1:
            raise RefreshError(
                f"selected source Makefile {key} is absent or ambiguous"
            )
        values[key] = matches[0].strip()
    if not all(
        re.fullmatch(r"[0-9]+", values[key])
        for key in ("VERSION", "PATCHLEVEL", "SUBLEVEL")
    ):
        raise RefreshError("selected source kernel version is malformed")
    if values["EXTRAVERSION"]:
        raise RefreshError("selected source kernel EXTRAVERSION drifted")
    return ".".join(
        values[key] for key in ("VERSION", "PATCHLEVEL", "SUBLEVEL")
    )


def validated_source_target_boundary(
    build_text: str, reviewed: dict, *, applied: bool = False, historical_host: bool = False
) -> dict:
    boundary = {
        "target_version": one_assignment(build_text, "TARGET_VERSION"),
        "android_version": one_assignment(build_text, "ANDROID_VERSION"),
        "kernel_series": one_assignment(build_text, "KERNEL_VERSION"),
        "kmi_generation": int(one_assignment(build_text, "KMI_GENERATION")),
        "manifest_branch": one_assignment(build_text, "MANIFEST_BRANCH"),
        "manifest_head": one_assignment(build_text, "MANIFEST_HEAD"),
        "toolchain_name": one_assignment(build_text, "TOOLCHAIN_NAME"),
        "toolchain_repository_commit": one_assignment(
            build_text, "TOOLCHAIN_REPOSITORY_COMMIT"
        ),
        "toolchain_tree_sha256": one_assignment(
            build_text, "TOOLCHAIN_TREE_SHA256"
        ),
        "toolchain_archive_sha256": one_assignment(
            build_text, "TOOLCHAIN_ARCHIVE_SHA256"
        ),
        "toolchain_clang_sha256": one_assignment(
            build_text, "TOOLCHAIN_CLANG_SHA256"
        ),
        "toolchain_lld_sha256": one_assignment(
            build_text, "TOOLCHAIN_LLD_SHA256"
        ),
        "toolchain_clang_version": one_assignment(
            build_text, "TOOLCHAIN_CLANG_VERSION"
        ),
        "toolchain_lld_version": one_assignment(
            build_text, "TOOLCHAIN_LLD_VERSION"
        ),
        "host_clang_sha256": one_assignment(build_text, "HOST_CLANG_SHA256"),
        "host_clangxx_sha256": one_assignment(build_text, "HOST_CLANGXX_SHA256"),
        "host_lld_sha256": one_assignment(build_text, "HOST_LLD_SHA256"),
        "host_clang_version": one_assignment(build_text, "HOST_CLANG_VERSION"),
        "host_lld_version": one_assignment(build_text, "HOST_LLD_VERSION"),
        "host_cc_command": one_assignment(build_text, "HOST_CC_COMMAND"),
        "host_cxx_command": one_assignment(build_text, "HOST_CXX_COMMAND"),
        "lto_mode": one_assignment(build_text, "LTO_MODE"),
    }
    if historical_host:
        boundary.update(PREVIOUS_HOST_CONTRACT)
    expected = {
        "target_version": "android12-5.10",
        "android_version": "android12",
        "kernel_series": "5.10",
        "kmi_generation": 9,
        "manifest_branch": "common-android12-5.10-lts",
        "manifest_head": "f35a23f32bd0f831b07036b5d5e9ac11e715868e",
        "toolchain_name": "zyc-clang-17.0.0-20230725",
        "toolchain_repository_commit":
            "5015c4dc17e5c46277781a21807c0c1a28f7d363",
        "toolchain_tree_sha256":
            "e66fd7ded36750d7ecef55d7efee922e1b1c344fd8c9712a3dcfd3bd332f30fd",
        "toolchain_archive_sha256":
            "5ee4f40c6919e3e3fe0dfe8679876eb93c9748edf0b3c6e07cb3488f93efeada",
        "toolchain_clang_sha256":
            "32d94bde42b9e477f2f52eccd02926ce7666fc8938ee3a595a7173b16cbc958a",
        "toolchain_lld_sha256":
            "e77be47e4b578fdf5c325c9368342840cc139bd444aa2f60aca96112ab29f660",
        "toolchain_clang_version": (
            "ZyC clang version 17.0.0 (https://github.com/llvm/llvm-project "
            "c669541c969c70190933b4a16384c60de80242c0)"
        ),
        "toolchain_lld_version": "LLD 17.0.0 (compatible with GNU linkers)",
        **(PREVIOUS_HOST_CONTRACT if historical_host else CURRENT_HOST_CONTRACT),
        "lto_mode": "full",
    }
    old_version = str(reviewed.get("old_kernel_version", ""))
    new_version = str(reviewed.get("kernel_version", ""))
    old_sublevel = reviewed.get("old_sublevel")
    new_sublevel = reviewed.get("sublevel")
    if (
        boundary != expected
        or re.fullmatch(r"5\.10\.[0-9]+", old_version) is None
        or re.fullmatch(r"5\.10\.[0-9]+", new_version) is None
        or not isinstance(old_sublevel, int)
        or isinstance(old_sublevel, bool)
        or not isinstance(new_sublevel, int)
        or isinstance(new_sublevel, bool)
        or old_version != f"5.10.{old_sublevel}"
        or new_version != f"5.10.{new_sublevel}"
        or new_sublevel < old_sublevel
    ):
        raise RefreshError("version/family/KMI/toolchain boundary drifted")
    expected_current_version = new_version if applied else old_version
    expected_current_sublevel = new_sublevel if applied else old_sublevel
    if (
        one_assignment(build_text, "SELECTED_KERNEL_VERSION")
        != expected_current_version
        or int(one_assignment(build_text, "SUBLEVEL"))
        != expected_current_sublevel
    ):
        raise RefreshError("version/family/KMI/toolchain boundary drifted")
    source_derived_contract(build_text)
    return {
        **boundary,
        "old_kernel_version": old_version,
        "kernel_version": new_version,
        "old_sublevel": old_sublevel,
        "sublevel": new_sublevel,
    }


def parsed_git_count(value: str, label: str) -> int:
    if re.fullmatch(r"[0-9]+", value) is None:
        raise RefreshError(f"{label} count is malformed")
    return int(value)


def review_source_head_advance(
    build_text: str,
    committed_manifest: bytes,
    repository: pathlib.Path,
    live_head: str,
) -> dict:
    """Review one bounded forward live-head advance and exact manifest rewrite."""
    source = selected_source_identity(build_text)
    source_timestamp = source_timestamp_identity(build_text)
    old_head = source["selected_head_commit"]
    if (
        not HEX40.fullmatch(old_head)
        or not HEX40.fullmatch(str(live_head))
        or live_head == old_head
    ):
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
    if (
        merge_base != old_head
        or not 1 <= forward_count <= MAX_SOURCE_FORWARD_COMMITS
        or reverse_count != 0
    ):
        raise RefreshError("selected source movement is not a bounded forward advance")

    kernel_version = _makefile_kernel_version(
        git_text(repository, "show", f"{live_head}:Makefile")
    )
    old_kernel_version = source["kernel_version"]
    old_sublevel = int(one_assignment(build_text, "SUBLEVEL"))
    try:
        new_sublevel = int(kernel_version.rsplit(".", 1)[1])
    except (ValueError, IndexError) as error:
        raise RefreshError("selected source version/family drifted") from error
    if (
        old_kernel_version != f"5.10.{old_sublevel}"
        or kernel_version != f"5.10.{new_sublevel}"
        or new_sublevel < old_sublevel
    ):
        raise RefreshError("selected source version/family drifted")
    epoch_text = git_text(repository, "show", "-s", "--format=%ct", live_head)
    iso8601_text = git_text(repository, "show", "-s", "--format=%cI", live_head)
    if re.fullmatch(r"[1-9][0-9]{8,11}", epoch_text) is None:
        raise RefreshError("selected source commit epoch is malformed")
    try:
        parsed_time = datetime.fromisoformat(iso8601_text.replace("Z", "+00:00"))
    except ValueError as error:
        raise RefreshError("selected source commit timestamp is malformed") from error
    epoch = int(epoch_text)
    if parsed_time.tzinfo is None or int(parsed_time.timestamp()) != epoch:
        raise RefreshError("selected source commit timestamp is inconsistent")
    utc_time = parsed_time.astimezone(timezone.utc)
    iso8601 = utc_time.strftime("%Y-%m-%dT%H:%M:%SZ")
    build_date = utc_time.strftime("%Y-%m-%d %H:%M:%S UTC")

    manifest_identity = resolved_manifest_identity(build_text)
    if (
        sha256_bytes(committed_manifest) != manifest_identity["sha256"]
        or manifest_identity["project_count"] != 11
    ):
        raise RefreshError("committed resolved manifest identity changed")
    if committed_manifest.count(old_head.encode()) != 1:
        raise RefreshError(
            "selected source revision is absent or ambiguous in resolved manifest"
        )
    new_manifest = committed_manifest.replace(
        old_head.encode(), live_head.encode(), 1
    )
    manifest_scope = prove_source_manifest_project_scope(
        committed_manifest,
        new_manifest,
        old_head,
        live_head,
        source["branch_ref"],
    )
    new_manifest_sha256 = sha256_bytes(new_manifest)
    old_manifest_path = manifest_identity["path"]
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
        "sublevel": new_sublevel,
        "source_date_epoch": epoch,
        "source_date_iso8601": iso8601,
        "source_build_date": build_date,
        "old_source_date_epoch": source_timestamp["source_date_epoch"],
        "old_source_date_iso8601": source_timestamp["source_date_iso8601"],
        "old_source_build_date": source_timestamp["source_build_date"],
        "manifest_transition": {
            "old_path": old_manifest_path,
            "new_path": new_manifest_path,
            "old_sha256": manifest_identity["sha256"],
            "new_sha256": new_manifest_sha256,
            **manifest_scope,
        },
        "resolved_manifest": {
            "path": new_manifest_path,
            "sha256": new_manifest_sha256,
            "project_count": 11,
        },
        "resolved_manifest_xml": new_manifest.decode("utf-8"),
    }
    reviewed["target_boundary"] = validated_source_target_boundary(
        build_text, reviewed
    )
    old_contract = source_derived_contract(build_text)
    candidate_text = retarget_build_contract(build_text, reviewed)
    reviewed["source_derived_transition"] = {
        "old": old_contract,
        "new": source_derived_contract(candidate_text),
    }
    return reviewed


def discover_source_head_transition(
    build_text: str,
    committed_manifest: bytes,
    audit_repository: pathlib.Path,
) -> dict | None:
    """Resolve and race-check a possible selected live source-head advance."""
    ref = selected_source_identity(build_text)["branch_ref"]
    live_head = ls_remote(COMMON_URL, ref)
    if live_head == one_assignment(build_text, "SELECTED_HEAD_COMMIT"):
        return None
    fetch_source_audit_repository(
        audit_repository,
        COMMON_URL,
        ref,
        one_assignment(build_text, "SELECTED_HEAD_COMMIT"),
        live_head,
    )
    reviewed = review_source_head_advance(
        build_text, committed_manifest, audit_repository, live_head
    )
    if ls_remote(COMMON_URL, ref) != live_head:
        raise RefreshError("selected source branch moved during source retarget review")
    return reviewed


def require_susfs_patch_plan(plan, *, historical=False):
    try:
        susfs_patch_contract.validate_plan_identity(plan, pathlib.Path(__file__).resolve().parents[1], historical=historical)
    except (susfs_patch_contract.ContractError, ValueError) as error:
        raise RefreshError(str(error)) from error


def pending_calibration_source(build_text: str, *, nomount_pair=None) -> str:
    return source_derived_contract(build_text, nomount_pair=nomount_pair)["pending_calibration_source"]


def plan_nomount_identity(plan: dict) -> dict:
    # Plans predating the snapshot field retain the immutable legacy pair.
    pair = plan.get("nomount", nomount_contract.LEGACY_CONTRACT)
    try:
        nomount_contract.validate_contract(pair)
    except nomount_contract.ContractError as error:
        raise RefreshError(str(error)) from error
    return pair


def pending_calibration_matches_plan(build_text: str, plan: dict) -> bool:
    pair = plan_nomount_identity(plan)
    expected = pending_calibration_source(build_text).replace(
        nomount_contract.pending_identity_label(nomount_identity()),
        nomount_contract.pending_identity_label(pair),
    )
    return (
        all(plan.get(k) == v for k, v in plan_root_binding(plan).items())
        and plan["components"]["KERNELSU_COMMIT"]["new"] == one_assignment(build_text, "KERNELSU_COMMIT")
        and plan.get("selected_source") == selected_source_identity(build_text)
        and plan.get("resolved_manifest") == resolved_manifest_identity(build_text)
        and all(plan.get("components", {}).get(name, {}).get("new") == one_assignment(build_text, name)
                for name in COMPONENTS)
        and one_assignment(build_text, "CONFIG_HASH_CALIBRATION_SOURCE") == expected
        and all(one_assignment(build_text, name) == "0" * 64 for name in
                ("EXPECTED_NORMAL_IMAGE_SHA256", "EXPECTED_NORMALIZED_CONFIG_SHA256"))
    )


def calibration_is_stale(build_text: str, *, nomount_approval=None) -> bool:
    if not one_assignment(build_text, "CONFIG_HASH_CALIBRATION_SOURCE").endswith("-pending"):
        root = NOMOUNT_CONTRACT.resolve().parents[2]
        try:
            approval = (json.loads((root / "reproducibility/latest-component-refresh-approval.json").read_text())
                        if nomount_approval is None else nomount_approval)
            validate_calibration_binding(approval, build_text,
                calibration_bindings((root / "tests/validate-host-build.sh").read_text()))
        except (OSError, ValueError, KeyError, RefreshError):
            return True
    # These Images predate NoMount dev, OPEN_REDIRECT=y, or the current
    # CFS_BANDWIDTH=n / CGROUP_PIDS=n requests (run 843). Preserve their
    # hashes and approvals until normal discover/apply/freeze replaces them.
    source = one_assignment(build_text, "CONFIG_HASH_CALIBRATION_SOURCE")
    if source in {
        "forgejo-refresh-run-843-commit-bd08111c63e930455582f82823a980fc7eab6571",
        "forgejo-refresh-run-635-commit-bfdcb68d2852fd5158334692314684cd8f8c35ed",
        "forgejo-refresh-run-641-commit-68a8d624324f931e080173927646ddfac2fbed79",
    }:
        return True
    if nomount_identity()["schema_version"] == 3:
        if source.endswith("-pending"):
            if source == pending_calibration_source(build_text):
                return False
            # The Android12 plan owns this identity. Another family's latest
            # transition is not durable evidence of our pending calibration.
            plan_path = NOMOUNT_CONTRACT.resolve().parents[2] / "reproducibility/latest-component-refresh.json"
            try:
                plan = json.loads(plan_path.read_text())
                pair = plan_nomount_identity(plan)
                if not pending_calibration_matches_plan(build_text, plan):
                    return False
            except (OSError, ValueError, KeyError, RefreshError):
                return False
            return pair != nomount_identity()
        approval_path = NOMOUNT_CONTRACT.resolve().parents[2] / "reproducibility/latest-component-refresh-approval.json"
        try:
            approval = json.loads(approval_path.read_text()) if nomount_approval is None else nomount_approval
            if approval.get("nomount") != nomount_identity():
                return True
            # A matching approval alone cannot reassign historical calibration.
            # Use the same reviewed binding oracle as the full host validator.
            validator_path = NOMOUNT_CONTRACT.resolve().parents[2] / "tests/validate-host-build.sh"
            validate_calibration_binding(approval, build_text, calibration_bindings(validator_path.read_text()))
        except (OSError, ValueError, KeyError, RefreshError):
            return True
        return False
    return False


def calibration_is_pending(build_text: str, *, nomount_pair=None) -> bool:
    names = (
        "EXPECTED_NORMAL_IMAGE_SHA256",
        "EXPECTED_NORMALIZED_CONFIG_SHA256",
    )
    values = [one_assignment(build_text, name) for name in names]
    pending = values == ["0" * 64] * 2
    if pending and one_assignment(build_text, "CONFIG_HASH_CALIBRATION_SOURCE") == "pending-bakasu-9097b1a1-root-core":
        validate_root(build_text)
        return True
    if pending and nomount_pair is None and calibration_is_stale(build_text):
        return False
    if pending != (
        one_assignment(build_text, "CONFIG_HASH_CALIBRATION_SOURCE")
        == pending_calibration_source(build_text, nomount_pair=nomount_pair)
    ):
        raise RefreshError("selected-source calibration pending state is incoherent")
    return pending


def validate_refresh_approval_evidence(
    approval: dict,
    plan: dict,
    *,
    plan_path: pathlib.Path,
    build_text: str,
    pending_approval: dict,
    historical_host=False,
) -> None:
    validate_plan(plan, build_text, expected_component_pins="new", historical_host=historical_host)
    if pending_approval != pending_refresh_approval(plan):
        raise RefreshError("pending approval differs from exact plan binding")
    if any(approval.get(k) != v for k, v in plan_root_binding(plan).items()):
        raise RefreshError("Android12 Baka approval identity mismatch")
    if "nomount" in plan and approval != pending_approval and "nomount" not in approval:
        raise RefreshError("Android12 approval is missing its reviewed NoMount identity")
    if plan_path.read_bytes() != (json.dumps(plan, indent=2, sort_keys=True) + "\n").encode():
        raise RefreshError("approval plan bytes differ from reviewed plan")
    if approval == pending_approval:
        if not pending_calibration_matches_plan(build_text, plan) and (
            "nomount" in plan or not calibration_is_pending(build_text)
        ):
            raise RefreshError(
                "pending refresh approval requires calibration sentinels"
            )
        return

    if (
        isinstance(approval, dict)
        and approval.get("status") == "calibration-carried-forward-unconsumed-kernel-patches"
    ):
        expected_keys = {
            "schema_version", "status", "approving_actor", "refresh_plan_sha256",
            "prior_refresh_plan_sha256", "calibration_sha256", "calibration_source",
            "candidate_parent_commit", "selected_source", "resolved_manifest",
        }
        expected_keys.update(root_binding())
        if "nomount" in approval:
            expected_keys.add("nomount")
            try:
                nomount_contract.validate_contract(approval["nomount"])
            except nomount_contract.ContractError as error:
                raise RefreshError(str(error)) from error
            if approval["nomount"] != plan_nomount_identity(plan):
                raise RefreshError("carried Android12 NoMount calibration identity changed")
        if not isinstance(approval, dict) or set(approval) != expected_keys:
            raise RefreshError("carried refresh approval schema is incomplete or unexpected")
        if approval["schema_version"] != 1 or plan.get("calibration_required") is not False:
            raise RefreshError("carried refresh approval calibration decision is inconsistent")
        if calibration_required_for_components(plan.get("components", {})):
            raise RefreshError("carried refresh approval contains consumed component content")
        if not isinstance(approval["approving_actor"], str) or re.fullmatch(
            r"[A-Za-z0-9_.-]{1,64}", approval["approving_actor"]
        ) is None:
            raise RefreshError("carried refresh approving actor is malformed")
        for name in ("refresh_plan_sha256", "prior_refresh_plan_sha256", "calibration_sha256"):
            if not isinstance(approval[name], str) or HEX64.fullmatch(approval[name]) is None:
                raise RefreshError(f"carried refresh {name} is malformed")
        candidate_parent = approval["candidate_parent_commit"]
        if (
            not isinstance(candidate_parent, str)
            or HEX40.fullmatch(candidate_parent) is None
            or candidate_parent == "0" * 40
            or candidate_parent != plan.get("base_repository_commit")
        ):
            raise RefreshError("carried refresh candidate parent does not match plan base")
        if approval["refresh_plan_sha256"] != sha256_bytes(plan_path.read_bytes()):
            raise RefreshError("carried refresh plan hash does not match tracked plan")
        if approval["selected_source"] != plan.get("selected_source") or approval[
            "selected_source"
        ] != selected_source_identity(build_text):
            raise RefreshError("carried refresh selected source does not match")
        if approval["resolved_manifest"] != plan.get("resolved_manifest") or approval[
            "resolved_manifest"
        ] != resolved_manifest_identity(build_text):
            raise RefreshError("carried refresh resolved manifest does not match")
        if approval["calibration_source"] != one_assignment(
            build_text, "CONFIG_HASH_CALIBRATION_SOURCE"
        ) or calibration_is_pending(build_text):
            raise RefreshError("carried refresh calibration source is not frozen")
        return

    expected_keys = {
        "schema_version",
        "approving_actor",
        "forgejo_run_attempt",
        "forgejo_run_id",
        "candidate_parent_commit",
        "candidate_repository_commit",
        "refresh_plan_sha256",
        "calibration_sha256",
        "selected_source",
        "resolved_manifest",
    }
    expected_keys.update(root_binding())
    if "nomount" in approval:
        expected_keys.add("nomount")
        try:
            nomount_contract.validate_contract(approval["nomount"])
        except nomount_contract.ContractError as error:
            raise RefreshError(str(error)) from error
        if approval["nomount"] != plan_nomount_identity(plan):
            raise RefreshError("frozen Android12 NoMount calibration identity changed")
    if not isinstance(approval, dict) or set(approval) != expected_keys:
        raise RefreshError("frozen refresh approval schema is incomplete or unexpected")
    if type(approval["schema_version"]) is not int or approval["schema_version"] != 1:
        raise RefreshError("frozen refresh approval schema must be 1")
    actor = approval["approving_actor"]
    if not isinstance(actor, str) or re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", actor) is None:
        raise RefreshError("frozen refresh approving actor is malformed")
    for name in ("forgejo_run_id", "forgejo_run_attempt"):
        value = approval[name]
        if type(value) is not int or value <= 0:
            raise RefreshError(f"frozen refresh {name} must be a positive integer")

    candidate = approval["candidate_repository_commit"]
    candidate_parent = approval["candidate_parent_commit"]
    for name, value in (
        ("candidate commit", candidate),
        ("candidate parent commit", candidate_parent),
    ):
        if (
            not isinstance(value, str)
            or HEX40.fullmatch(value) is None
            or value == "0" * 40
        ):
            raise RefreshError(f"frozen refresh {name} is malformed")
    if candidate == candidate_parent:
        raise RefreshError("frozen refresh candidate and parent commits are identical")
    for name in ("refresh_plan_sha256", "calibration_sha256"):
        value = approval[name]
        if (
            not isinstance(value, str)
            or HEX64.fullmatch(value) is None
            or value == "0" * 64
        ):
            raise RefreshError(f"frozen refresh {name} is malformed")

    plan_bytes = plan_path.read_bytes()
    if approval["refresh_plan_sha256"] != sha256_bytes(plan_bytes):
        raise RefreshError("frozen refresh plan hash does not match tracked plan")
    expected_source = selected_source_identity(build_text)
    expected_manifest = resolved_manifest_identity(build_text)
    if (
        approval["selected_source"] != expected_source
        or approval["selected_source"] != plan.get("selected_source")
    ):
        raise RefreshError("frozen refresh selected source does not match")
    if (
        approval["resolved_manifest"] != expected_manifest
        or approval["resolved_manifest"] != plan.get("resolved_manifest")
    ):
        raise RefreshError("frozen refresh resolved manifest does not match")

    calibration_names = (
        "EXPECTED_NORMAL_IMAGE_SHA256",
        "EXPECTED_NORMALIZED_CONFIG_SHA256",
    )
    for name in calibration_names:
        value = one_assignment(build_text, name)
        if HEX64.fullmatch(value) is None or value == "0" * 64:
            raise RefreshError(f"frozen refresh build hash is malformed: {name}")
    expected_calibration_sources = {
        f"forgejo-run-{approval['forgejo_run_id']}-{candidate}",
        f"forgejo-refresh-run-{approval['forgejo_run_id']}-commit-{candidate}",
    }
    calibration_source = one_assignment(
        build_text, "CONFIG_HASH_CALIBRATION_SOURCE"
    )
    exact_run_562_clean_ccache = (
        calibration_source == RUN_562_CLEAN_CCACHE_CALIBRATION_SOURCE
        and approval["forgejo_run_id"] == 562
        and approval["forgejo_run_attempt"] == 1
        and candidate_parent == RUN_562_CANDIDATE_PARENT
        and candidate == RUN_562_CANDIDATE
        and sha256_bytes(plan_path.read_bytes()) == RUN_562_PLAN_SHA256
        and is_exact_run_562_plan(plan)
        and canonical_json_sha256(approval) == RUN_562_APPROVAL_SHA256
    )
    if (
        calibration_source not in expected_calibration_sources
        and not exact_run_562_clean_ccache
    ):
        raise RefreshError("frozen refresh calibration source does not match approval")

    base_commit = plan.get("base_repository_commit")
    if (
        not isinstance(base_commit, str)
        or HEX40.fullmatch(base_commit) is None
        or base_commit == "0" * 40
    ):
        raise RefreshError("frozen refresh plan base commit is malformed")
    if candidate_parent != base_commit:
        raise RefreshError("frozen refresh candidate parent does not match plan base")


def validate_source_identity(source: dict) -> None:
    expected_keys = {
        "source_mode",
        "branch_ref",
        "selected_head_commit",
        "kernel_version",
        "kmi_generation",
        "manifest_branch",
        "manifest_head",
        "patchlevel_baseline",
    }
    baseline = source.get("patchlevel_baseline")
    if (
        set(source) != expected_keys
        or source.get("source_mode") != "pinned-live-lts-head"
        or source.get("branch_ref") != "refs/heads/android12-5.10-lts"
        or re.fullmatch(r"5\.10\.[0-9]+", str(source.get("kernel_version", "")))
        is None
        or source.get("kmi_generation") != 9
        or source.get("manifest_branch") != "common-android12-5.10-lts"
        or not HEX40.fullmatch(str(source.get("selected_head_commit", "")))
        or not HEX40.fullmatch(str(source.get("manifest_head", "")))
        or not isinstance(baseline, dict)
        or set(baseline) != {"tag", "tag_ref", "tag_object", "peeled_commit"}
        or not HEX40.fullmatch(str(baseline.get("tag_object", "")))
        or not HEX40.fullmatch(str(baseline.get("peeled_commit", "")))
        or source["selected_head_commit"] == baseline["peeled_commit"]
    ):
        raise RefreshError("selected live LTS source identity is malformed")


def pending_refresh_approval(plan: dict) -> dict:
    return {
        "approving_actor": None,
        "base_repository_commit": plan["base_repository_commit"],
        "calibration_sha256": None,
        "refresh_plan_sha256": sha256_bytes((json.dumps(plan, indent=2, sort_keys=True) + "\n").encode()),
        **plan_root_binding(plan),
        "resolved_manifest": plan["resolved_manifest"],
        "schema_version": 1,
        "selected_source": plan["selected_source"],
        "status": "component-refresh-awaiting-approved-calibration",
    }


def validate_source_transition(
    transition: dict, build_text: str, *, applied: bool, nomount_pair=None, historical_host=False
) -> str:
    expected_keys = {
        "relation",
        "old_head",
        "new_head",
        "merge_base",
        "forward_commit_count",
        "reverse_commit_count",
        "old_kernel_version",
        "kernel_version",
        "old_sublevel",
        "sublevel",
        "source_date_epoch",
        "source_date_iso8601",
        "source_build_date",
        "old_source_date_epoch",
        "old_source_date_iso8601",
        "old_source_build_date",
        "manifest_transition",
        "resolved_manifest",
        "resolved_manifest_xml",
        "target_boundary",
        "source_derived_transition",
    }
    if not isinstance(transition, dict) or set(transition) != expected_keys:
        raise RefreshError("source transition evidence schema is malformed")
    old_head = str(transition.get("old_head", ""))
    new_head = str(transition.get("new_head", ""))
    forward_count = transition.get("forward_commit_count")
    if (
        transition.get("relation") != "forward"
        or not HEX40.fullmatch(old_head)
        or not HEX40.fullmatch(new_head)
        or old_head == new_head
        or transition.get("merge_base") != old_head
        or not isinstance(forward_count, int)
        or isinstance(forward_count, bool)
        or not 1 <= forward_count <= MAX_SOURCE_FORWARD_COMMITS
        or transition.get("reverse_commit_count") != 0
    ):
        raise RefreshError("source transition is not a bounded forward advance")

    for prefix in ("", "old_"):
        epoch = transition.get(prefix + "source_date_epoch")
        iso8601 = transition.get(prefix + "source_date_iso8601")
        build_date = transition.get(prefix + "source_build_date")
        if (
            not isinstance(epoch, int)
            or isinstance(epoch, bool)
            or epoch <= 0
            or re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                str(iso8601),
            )
            is None
            or re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} UTC",
                str(build_date),
            )
            is None
        ):
            raise RefreshError("source transition timestamps are malformed")
        parsed = datetime.strptime(str(iso8601), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
        if (
            int(parsed.timestamp()) != epoch
            or parsed.strftime("%Y-%m-%d %H:%M:%S UTC") != build_date
        ):
            raise RefreshError("source transition timestamps are inconsistent")

    current_source = selected_source_identity(build_text)
    current_timestamp = source_timestamp_identity(build_text)
    expected_current = {
        "selected_head_commit": new_head if applied else old_head,
    }
    if any(current_source.get(key) != value for key, value in expected_current.items()):
        raise RefreshError("source transition is stale for the candidate state")
    expected_timestamp = {
        "source_date_epoch": (
            transition["source_date_epoch"]
            if applied
            else transition["old_source_date_epoch"]
        ),
        "source_date_iso8601": (
            transition["source_date_iso8601"]
            if applied
            else transition["old_source_date_iso8601"]
        ),
        "source_build_date": (
            transition["source_build_date"]
            if applied
            else transition["old_source_build_date"]
        ),
    }
    if current_timestamp != expected_timestamp:
        raise RefreshError("source transition timestamp is stale for candidate state")

    manifest_xml = transition.get("resolved_manifest_xml")
    if not isinstance(manifest_xml, str):
        raise RefreshError("source transition resolved manifest is malformed")
    new_manifest = manifest_xml.encode()
    manifest = transition.get("resolved_manifest")
    manifest_evidence = transition.get("manifest_transition")
    old_kernel_version = str(transition.get("old_kernel_version", ""))
    new_kernel_version = str(transition.get("kernel_version", ""))
    expected_old_manifest_path = (
        f".github/config/manifests/android12-{old_kernel_version}-lts-head.xml"
    )
    expected_new_manifest_path = (
        f".github/config/manifests/android12-{new_kernel_version}-lts-head.xml"
    )
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"path", "sha256", "project_count"}
        or manifest.get("project_count") != 11
        or manifest.get("sha256") != sha256_bytes(new_manifest)
        or not isinstance(manifest_evidence, dict)
        or set(manifest_evidence)
        != {
            "old_path",
            "new_path",
            "old_sha256",
            "new_sha256",
            "changed_projects",
            "unchanged_project_count",
            "unchanged_projects_sha256",
        }
        or manifest.get("path") != manifest_evidence.get("new_path")
        or manifest_evidence.get("new_sha256") != manifest["sha256"]
    ):
        raise RefreshError("source transition resolved manifest evidence is malformed")
    if (
        manifest_evidence["old_path"] != expected_old_manifest_path
        or manifest_evidence["new_path"] != expected_new_manifest_path
    ):
        raise RefreshError("source transition resolved manifest paths are inconsistent")
    if new_manifest.count(new_head.encode()) != 1:
        raise RefreshError(
            "new source revision is absent or ambiguous in resolved manifest"
        )
    old_manifest = new_manifest.replace(new_head.encode(), old_head.encode(), 1)
    if sha256_bytes(old_manifest) != manifest_evidence.get("old_sha256"):
        raise RefreshError(
            "source transition old resolved manifest hash is inconsistent"
        )
    scope = prove_source_manifest_project_scope(
        old_manifest,
        new_manifest,
        old_head,
        new_head,
        current_source["branch_ref"],
    )
    if any(manifest_evidence.get(key) != value for key, value in scope.items()):
        raise RefreshError(
            "source transition manifest project evidence is inconsistent"
        )

    if applied:
        candidate_text = build_text
        if resolved_manifest_identity(candidate_text) != manifest:
            raise RefreshError(
                "source transition resolved manifest is stale for candidate"
            )
    else:
        if resolved_manifest_identity(build_text) != {
            "path": manifest_evidence["old_path"],
            "sha256": manifest_evidence["old_sha256"],
            "project_count": 11,
        }:
            raise RefreshError("source transition old manifest is stale")
        candidate_text = retarget_build_contract(build_text, transition)
    if transition.get("target_boundary") != validated_source_target_boundary(
        candidate_text, transition, applied=True, historical_host=historical_host
    ):
        raise RefreshError("source transition target boundary is inconsistent")
    expected_derived = {
        "old": _expected_source_derived_contract(
            candidate_text, old_head, transition["old_kernel_version"], nomount_pair=nomount_pair
        ),
        "new": _expected_source_derived_contract(
            candidate_text, new_head, transition["kernel_version"], nomount_pair=nomount_pair
        ),
    }
    reviewed_derived = expected_derived
    if applied and hashlib.sha256(json.dumps(
        transition, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest() == "83ce7eea6c817f735de68529fa7acb09ce0a48c3c709da4a95bebba38ee42635":
        # Byte-bound historical source review from run 635, not a new calibration.
        reviewed_derived = json.loads(json.dumps(expected_derived))
        for item in reviewed_derived.values():
            item["pending_calibration_source"] = item["pending_calibration_source"].split("-susfs-", 1)[0]
            item["pending_calibration_source"] = item["pending_calibration_source"].replace(
                nomount_contract.pending_identity_label(nomount_identity() if nomount_pair is None else nomount_pair),
                "nomount-v2.0.0-b8d2683-pending",
            )
    if applied and canonical_json_sha256(transition) == "bbead451fac24967141939dc707964e99374a00bf4cd1573bb055c3fddf41d6e":
        # Exact run 641 source review predates NoMount 411 and OPEN_REDIRECT=y calibration.
        reviewed_derived = json.loads(json.dumps(expected_derived))
        for item in reviewed_derived.values():
            item["pending_calibration_source"] = item["pending_calibration_source"].split("-susfs-", 1)[0]
            item["pending_calibration_source"] = item["pending_calibration_source"].replace(
                nomount_contract.pending_identity_label(nomount_identity() if nomount_pair is None else nomount_pair),
                "nomount-0c4b2db-7bb7c1ece9be3d1fd74b4749aa115b8ca1c7de8c2dc006f7c8dce95b883d7f06-pending",
            )
    if transition.get("source_derived_transition") != reviewed_derived:
        raise RefreshError("source-derived transition evidence is inconsistent")
    if source_derived_contract(candidate_text, nomount_pair=nomount_pair) != expected_derived["new"]:
        raise RefreshError("source-derived candidate identity is inconsistent")
    return candidate_text


def source_proof(selection=None):
    return bakasu_contract.source_proof(selection)

def pinned_root_component():
    return {"name": "BakaSU", "url": bakasu_contract.identity()["repository"],
            "ref": bakasu_source.COMMIT, "old": bakasu_source.COMMIT,
            "new": bakasu_source.COMMIT, "relation": "pinned-boot-tested"}

def discover_root_source(workspace, audit_root):
    """Audit main against this family's committed root, without applying it."""
    ensure_disk_backed(audit_root)
    old = one_assignment((workspace / 'build-gki-5.10.sh').read_text(), 'KERNELSU_COMMIT')
    return refresh_source_contract.discover_bakasu(
        old, 'android12-5.10', audit_root, ls_remote, fetch_audit_repository, git_text,
        lambda repository: run_network(
            ['git', f'--git-dir={repository}', 'fetch', '--force', '--no-tags',
             refresh_source_contract.BAKASU_URL, '+refs/tags/*:refs/tags/*'],
            label='BakaSU version tag audit'))


def reprove_root_source(workspace, audit_root=None, *, selection=None, applied=False):
    """Reprove a selected main snapshot, or the immutable historical root proof."""
    if audit_root is None:
        scratch = pathlib.Path(os.environ["TMPDIR"])
        ensure_disk_backed(scratch)
        with tempfile.TemporaryDirectory(prefix="baka-proof-", dir=scratch) as directory:
            return reprove_root_source(workspace, pathlib.Path(directory), selection=selection, applied=applied)
    if selection is not None:
        old = one_assignment((workspace / 'build-gki-5.10.sh').read_text(), 'KERNELSU_COMMIT')
        if (selection.get('family') != 'android12-5.10'
                or old != selection.get('component', {}).get('new' if applied else 'old')):
            raise RefreshError('BakaSU selected source family/pin mismatch')
        actual = refresh_source_contract.discover_bakasu(
            selection['component']['old'], 'android12-5.10', audit_root,
            ls_remote, fetch_audit_repository, git_text,
            lambda repository: run_network(
                ['git', f'--git-dir={repository}', 'fetch', '--force', '--no-tags',
                 refresh_source_contract.BAKASU_URL, '+refs/tags/*:refs/tags/*'],
                label='BakaSU version tag audit'))
        if actual != selection:
            raise RefreshError('BakaSU selected source proof changed')
        return actual['transformation']
    if bakasu_contract.workspace_profile(workspace, 'android12')['kernelsu_identity'] != bakasu_contract.identity():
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
def validate_root(build_text, selection=None):
    selected = bakasu_contract.selected_identity(selection)
    expected = {"KERNELSU_COMMIT": selected['commit'],
                "EXPECTED_KERNELSU_VERSION": str(selected["version"]),
                "KERNELSU_TAG": selected['tag'],
                "BAKASU_REPOSITORY": selected["repository"]}
    for name, value in expected.items():
        if one_assignment(build_text, name) != value:
            raise RefreshError("Android12 Baka identity changed: " + name)

def root_binding(selection=None):
    return {"family": "android12-5.10", "root_implementation": "bakasu",
            "kernelsu": bakasu_contract.selected_identity(selection), "bakasu_source": source_proof(selection)}


def plan_root_binding(plan):
    return root_binding(bakasu_contract.plan_selection(plan, 'android12'))


def active_root_binding():
    return root_binding(bakasu_contract.active_selection(NOMOUNT_CONTRACT.resolve().parents[2], 'android12'))


def validate_plan(
    plan: dict,
    build_text: str,
    *,
    expected_component_pins: str = "old",
    nomount=None,
    workspace=None,
    historical_host=False,
) -> None:
    if type(plan.get("schema_version")) is not int or plan["schema_version"] != 3:
        raise RefreshError("Android12 Baka refresh plan schema must be 3")
    if expected_component_pins == "new" and nomount is None:
        nomount = plan_nomount_identity(plan)
    try:
        selection = bakasu_contract.plan_selection(plan, 'android12',
            one_assignment(build_text, 'KERNELSU_COMMIT'), applied=expected_component_pins == 'new')
    except ValueError as error:
        raise RefreshError(str(error)) from error
    active = (selection if expected_component_pins == 'new' else
              bakasu_contract.active_selection(workspace if workspace is not None else NOMOUNT_CONTRACT.resolve().parents[2], 'android12'))
    validate_root(build_text, active)
    validate_source_identity(selected_source_identity(build_text))
    if expected_component_pins not in {"old", "new"}:
        raise RefreshError("refresh plan component pin state is invalid")
    if (not HEX40.fullmatch(str(plan.get("base_repository_commit", "")))
            or plan["base_repository_commit"] == "0" * 40):
        raise RefreshError("refresh plan base repository commit is malformed")
    expected_keys = ({"root_selection"} if selection is not None else set()) | {
        "family", "root_implementation", "bakasu_source",
        "schema_version",
        "base_repository_commit",
        "calibration_required",
        "changes_detected",
        "policy",
        "components",
        "kernelsu",
        "selected_source",
        "resolved_manifest",
    }
    try:
        susfs_patch_contract.validate_plan_identity(plan, workspace if workspace is not None else pathlib.Path(__file__).resolve().parents[1], historical=False)
    except susfs_patch_contract.ContractError as error:
        raise RefreshError(str(error)) from error
    if any(plan.get(key) != value for key, value in plan_root_binding(plan).items()):
        raise RefreshError("Android12 Baka root/family/source proof mismatch")
    if "host_contract" in plan:
        expected_keys.add("host_contract")
        validate_recorded_host_contract(plan["host_contract"], build_text, historical=historical_host)
    else:
        raise RefreshError("refresh plan lacks current host contract")
    source_transition = plan.get("source_transition")
    if source_transition is not None:
        expected_keys.add("source_transition")
    selected_source_policy = (
        "pinned-live-lts-head-bounded-forward-retarget"
        if source_transition is not None
        else "pinned-live-lts-head-fail-if-branch-advances"
    )
    expected_policy = {
        "selected_source": selected_source_policy,
        "component_updates": "review-moving-refs-without-changing-source",
        "calibration": "selected-source-dependent-fail-closed",
        "rewrites": "fail-closed-for-human-review",
        "toolchain": CURRENT_TOOLCHAIN_POLICY,
    }
    policy_is_valid = plan.get("policy") == expected_policy
    if "nomount" in plan:
        expected_keys.add("nomount")
        plan_nomount_identity(plan)
    nomount_changed = False
    if plan['schema_version'] == 3:
        expected_keys.update(('nomount', 'nomount_transition'))
        try:
            transition = plan.get('nomount_transition')
            nomount_changed = nomount_refresh.validate_transition(
                transition, (plan_nomount_identity(plan) if expected_component_pins == 'new'
                             else nomount_identity()) if nomount is None else nomount,
                applied=expected_component_pins == 'new')
            if plan.get('nomount') != transition['new']:
                raise RefreshError('Android12 NoMount snapshot differs from reviewed transition')
        except nomount_contract.ContractError as error:
            raise RefreshError(str(error)) from error
    if "susfs_patches" in plan:
        expected_keys.add("susfs_patches")
    if set(plan) != expected_keys or not policy_is_valid:
        raise RefreshError("refresh plan schema or policy is malformed")
    calibration_required = plan.get("calibration_required")
    if type(calibration_required) is not bool:
        raise RefreshError("refresh plan calibration decision is malformed")
    calibration_is_pending(build_text, nomount_pair=nomount)
    source_candidate_text = (
        validate_source_transition(
            source_transition,
            build_text,
            applied=expected_component_pins == "new",
            historical_host=historical_host and plan["host_contract"] == PREVIOUS_HOST_CONTRACT,
            nomount_pair=(plan["nomount_transition"]["old"] if plan["schema_version"] == 3 else plan_nomount_identity(plan)),
        )
        if source_transition is not None
        else build_text
    )
    if plan.get("selected_source") != selected_source_identity(
        source_candidate_text
    ):
        raise RefreshError("refresh plan selected live LTS source is inconsistent")
    if plan.get("resolved_manifest") != resolved_manifest_identity(
        source_candidate_text
    ):
        raise RefreshError("refresh plan resolved manifest is inconsistent")
    components = plan.get("components")
    if not isinstance(components, dict) or set(components) != set(COMPONENTS) | {"KERNELSU_COMMIT"}:
        raise RefreshError("refresh plan component set is incomplete or unexpected")
    for constant in COMPONENTS:
        item = components[constant]
        if not isinstance(item, dict):
            raise RefreshError(f"refresh plan component is malformed: {constant}")
        expected_item_keys = {
            "name",
            "url",
            "ref",
            "old",
            "new",
            "relation",
            "old_tree",
            "new_tree",
            "new_subject",
            "changed_paths",
            "forward_commit_count",
        }
        relation = item.get("relation")
        if relation == kernel_patches_freshness.BRIDGE_RELATION:
            expected_item_keys.add("semantic_bridge")
        if set(item) != expected_item_keys:
            raise RefreshError(
                f"refresh plan relation evidence is incomplete or unexpected: {constant}"
            )
        metadata = COMPONENTS[constant]
        if any(item.get(key) != metadata[key] for key in ("name", "url", "ref")):
            raise RefreshError(f"refresh plan component identity changed: {constant}")
        old = str(item.get("old", ""))
        new = str(item.get("new", ""))
        old_tree = str(item.get("old_tree", ""))
        new_tree = str(item.get("new_tree", ""))
        if not all(HEX40.fullmatch(value) for value in (old, new, old_tree, new_tree)):
            raise RefreshError(f"refresh plan commit is malformed: {constant}")
        if one_assignment(build_text, constant) != item[expected_component_pins]:
            raise RefreshError(
                f"refresh plan {expected_component_pins} pin no longer matches {constant}"
            )
        if relation == kernel_patches_freshness.BRIDGE_RELATION:
            if constant != "KERNEL_PATCHES_COMMIT":
                raise RefreshError("kernel_patches bridge assigned to another component")
            try:
                kernel_patches_freshness.validate_bridge_evidence(item, pathlib.Path(__file__).resolve().parents[1], "android12-5.10")
            except kernel_patches_freshness.SemanticFreshnessError as error:
                raise RefreshError(str(error)) from error
            continue
        allowed = {"unchanged", "forward", "equivalent-tree"}
        if relation not in allowed:
            raise RefreshError(f"refresh plan relation is unsafe for {constant}: {relation}")
        subject = item.get("new_subject")
        changed_paths = item.get("changed_paths")
        if not isinstance(subject, str) or "\n" in subject or "\r" in subject:
            raise RefreshError(f"refresh plan subject evidence is malformed: {constant}")
        if (
            not isinstance(changed_paths, list)
            or len(changed_paths) > 500
            or any(
                not isinstance(path, str)
                or not path
                or "\n" in path
                or "\r" in path
                for path in changed_paths
            )
        ):
            raise RefreshError(f"refresh plan changed-path evidence is malformed: {constant}")
        if (old_tree == new_tree) != (changed_paths == []):
            raise RefreshError(
                f"refresh plan tree and changed-path evidence disagree: {constant}"
            )
        count = item.get("forward_commit_count")
        if relation == "unchanged":
            valid_relation_evidence = (
                old == new
                and old_tree == new_tree
                and changed_paths == []
                and type(count) is int
                and count == 0
            )
        elif relation == "forward":
            valid_relation_evidence = (
                old != new and type(count) is int and count > 0
            )
        elif relation == "equivalent-tree":
            valid_relation_evidence = (
                old != new
                and old_tree == new_tree
                and changed_paths == []
                and count is None
            )
        if not valid_relation_evidence:
            raise RefreshError(
                f"refresh plan relation evidence is inconsistent: {constant} {relation}"
            )
    calculated_changed = (
        nomount_changed or source_transition is not None
        or any(item["old"] != item["new"] for item in components.values())
        or calibration_required
    )
    if plan.get("changes_detected") is not calculated_changed:
        raise RefreshError(
            "refresh plan change decision is inconsistent; calibration decision is inconsistent"
        )
    required_by_content = nomount_changed or calibration_required_for_components(components)
    expected_calibration = (
        (calibration_is_pending(build_text, nomount_pair=nomount) or calibration_is_stale(build_text))
        or source_transition is not None
        or required_by_content
    )
    if (
        expected_component_pins == "old"
        and plan.get("calibration_required") is not expected_calibration
    ) or (
        expected_component_pins == "new"
        and plan.get("calibration_required") is False
        and required_by_content
    ):
        raise RefreshError("refresh plan consumed-content calibration decision is inconsistent")


def apply_plan(
    build_path: pathlib.Path,
    validator_path: pathlib.Path,
    report_path: pathlib.Path,
    approval_path: pathlib.Path,
    plan: dict,
    *,
    source_contract_paths: tuple[pathlib.Path, ...] = (),
    asset_dir: pathlib.Path | None = None,
) -> bool:
    original_build_text = build_path.read_text()
    require_susfs_patch_plan(plan)
    build_text = original_build_text
    validator_text = validator_path.read_text()
    validate_plan(plan, build_text, workspace=build_path.resolve().parent)
    if plan["schema_version"] == 3:
        nomount_refresh.reprove_snapshot(plan["nomount_transition"], ls_remote)
    reprove_root_source(build_path.resolve().parent, selection=plan.get("root_selection"))

    if not plan["calibration_required"]:
        validate_calibration_binding(json.loads(approval_path.read_text()), build_text,
                                     calibration_bindings(validator_text))
    changed = bool(plan["changes_detected"])
    if not changed:
        return False

    writes: dict[pathlib.Path, bytes] = {}
    deletions: tuple[pathlib.Path, ...] = ()
    candidate_nomount = plan_nomount_identity(plan)
    if plan['schema_version'] == 3 and plan['nomount_transition']['old'] != candidate_nomount:
        if asset_dir is None:
            raise RefreshError('NoMount reviewed asset directory is required')
        nomount_refresh.asset_bytes(plan['nomount_transition'], pathlib.Path(asset_dir))
        writes[NOMOUNT_CONTRACT] = (json.dumps(candidate_nomount, indent=2) + '\n').encode()
    source_transition = plan.get("source_transition")
    if source_transition is not None:
        build_text = validate_source_transition(
            source_transition, build_text, applied=False
        )
        validator_text = retarget_owned_contract_text(
            validator_text, source_transition, original_build_text
        )
        for path in source_contract_paths:
            original = path.read_text()
            updated = retarget_owned_contract_text(
                original, source_transition, original_build_text
            )
            if updated != original:
                writes[path] = updated.encode()
        old_manifest_path = (
            build_path.resolve().parent
            / source_transition["manifest_transition"]["old_path"]
        )
        new_manifest_path = (
            build_path.resolve().parent
            / source_transition["manifest_transition"]["new_path"]
        )
        old_manifest = old_manifest_path.read_bytes()
        if sha256_bytes(old_manifest) != source_transition[
            "manifest_transition"
        ]["old_sha256"]:
            raise RefreshError(
                "committed resolved manifest moved before source retarget apply"
            )
        new_manifest = source_transition["resolved_manifest_xml"].encode()
        prove_source_manifest_project_scope(
            old_manifest,
            new_manifest,
            source_transition["old_head"],
            source_transition["new_head"],
            one_assignment(build_text, "SOURCE_BRANCH_REF"),
        )
        if new_manifest_path != old_manifest_path and (
            new_manifest_path.exists() or new_manifest_path.is_symlink()
        ):
            raise RefreshError(
                "new resolved manifest path already exists before source retarget"
            )
        writes[new_manifest_path] = new_manifest
        if new_manifest_path != old_manifest_path:
            deletions = (old_manifest_path,)

    selected = plan['kernelsu']
    for name, value in (('EXPECTED_KERNELSU_VERSION', str(selected['version'])), ('KERNELSU_TAG', selected['tag'])):
        build_text = replace_assignment(build_text, name, one_assignment(build_text, name), value)
    for constant, item in plan["components"].items():
        build_text = replace_assignment(build_text, constant, item["old"], item["new"])
        if item["old"] != item["new"] and item["old"] in validator_text:
            validator_text = validator_text.replace(item["old"], item["new"])
    if plan["calibration_required"]:
        calibration_source = one_assignment(build_text, "CONFIG_HASH_CALIBRATION_SOURCE")
        build_text = replace_assignment(
            build_text,
            "CONFIG_HASH_CALIBRATION_SOURCE",
            calibration_source,
            pending_calibration_source(build_text, nomount_pair=candidate_nomount),
        )
        for name in (
            "EXPECTED_NORMAL_IMAGE_SHA256",
            "EXPECTED_NORMALIZED_CONFIG_SHA256",
        ):
            build_text = replace_assignment(
                build_text,
                name,
                one_assignment(build_text, name),
                "0" * 64,
            )

    validate_plan(
        plan, build_text, expected_component_pins="new", nomount=candidate_nomount,
        workspace=build_path.resolve().parent
    )

    validator_text = sync_integrity_hashes(build_text, validator_text)
    report_bytes = (json.dumps(plan, indent=2, sort_keys=True) + "\n").encode()
    if plan["calibration_required"]:
        approval = pending_refresh_approval(plan)
    else:
        previous = json.loads(approval_path.read_text())
        approval = {
            **plan_root_binding(plan),
            "schema_version": 1,
            "status": "calibration-carried-forward-unconsumed-kernel-patches",
            "approving_actor": previous.get("approving_actor"),
            "candidate_parent_commit": plan["base_repository_commit"],
            "refresh_plan_sha256": sha256_bytes(report_bytes),
            "prior_refresh_plan_sha256": sha256_bytes(report_path.read_bytes()),
            "calibration_sha256": previous.get("calibration_sha256"),
            "calibration_source": one_assignment(build_text, "CONFIG_HASH_CALIBRATION_SOURCE"),
            "selected_source": plan["selected_source"],
            "resolved_manifest": plan["resolved_manifest"],
        }
        if "nomount" in previous:
            approval["nomount"] = previous["nomount"]
    approval_bytes = (json.dumps(approval, indent=2, sort_keys=True) + "\n").encode()
    writes.update(
        {
            build_path: build_text.encode(),
            validator_path: validator_text.encode(),
            report_path: report_bytes,
            approval_path: approval_bytes,
        }
    )
    transactional_write(writes, deletions=deletions)
    return True


def parse_calibration(
    result_bytes: bytes,
    *,
    plan_bytes: bytes,
    repository_commit: str,
    run_id: str,
    run_attempt: str,
    expected_kernel_release: str,
    expected_toolchain_name: str,
    expected_toolchain_version: str,
    build_text: str,
) -> dict[str, str]:
    result = json.loads(result_bytes)
    plan = json.loads(plan_bytes)
    validate_plan(plan, build_text, expected_component_pins="new")
    host = current_host_contract(build_text)
    if plan.get("host_contract") != host or result.get("host_contract") != host:
        raise RefreshError("calibration host contract does not match plan and current build")
    if result.get("schema_version") != 1 or result.get("kind") != "android12-gki-calibration":
        raise RefreshError("calibration result schema or kind is invalid")
    if result.get("candidate_repository_commit") != repository_commit:
        raise RefreshError("calibration candidate commit does not match current HEAD")
    if result.get("base_repository_commit") != plan.get("base_repository_commit"):
        raise RefreshError("calibration base commit does not match refresh plan")
    if result.get("refresh_plan_sha256") != sha256_bytes(plan_bytes):
        raise RefreshError("calibration refresh-plan hash does not match")
    if str(result.get("forgejo_run_id")) != run_id or str(result.get("forgejo_run_attempt")) != run_attempt:
        raise RefreshError("calibration Forgejo run identity does not match")
    if result.get("freshness") != {
        "pre_build": "passed",
        "post_compile": "passed",
        "pre_package": "passed",
    }:
        raise RefreshError("calibration freshness gates did not all pass")
    if any(result.get(key) != value for key, value in plan_root_binding(plan).items()):
        raise RefreshError("calibration Baka identity/source proof mismatch")
    bakasu_contract.validate_root_phases(result.get("root_pin_integrity"), plan.get("root_selection"))
    if "official_kernel_freshness" in result or "kernelsu_official_sync" in result:
        raise RefreshError("Next calibration evidence is not Baka evidence")
    if result.get("terminal_reason") != "calibration-sentinel" or result.get("publishable") is not False:
        raise RefreshError("calibration terminal state is invalid")
    if result.get("kernel_release") != expected_kernel_release:
        raise RefreshError("calibration kernel release does not match candidate")
    require_susfs_patch_plan(plan)
    if "susfs_patches" in plan and result.get("susfs_patches") != plan["susfs_patches"]:
        raise RefreshError("calibration SUSFS patch identity mismatch")
    if "nomount" in plan and plan_nomount_identity(plan) != result.get("nomount"):
        raise RefreshError("calibration NoMount identity does not match reviewed Android12 plan")
    if result.get("nomount") != nomount_identity():
        raise RefreshError("calibration NoMount source/module identity does not match")
    if plan.get("schema_version") == 3:
        nomount_refresh.reprove_snapshot(plan["nomount_transition"], ls_remote)
    expected_source = selected_source_identity(build_text)
    if (
        result.get("selected_source") != expected_source
        or plan.get("selected_source") != expected_source
    ):
        raise RefreshError("calibration selected live LTS source does not match")
    expected_manifest = resolved_manifest_identity(build_text)
    if (
        result.get("resolved_manifest") != expected_manifest
        or plan.get("resolved_manifest") != expected_manifest
    ):
        raise RefreshError("calibration resolved manifest does not match")
    toolchain = result.get("toolchain")
    if (
        not isinstance(toolchain, dict)
        or toolchain.get("name") != expected_toolchain_name
        or toolchain.get("version") != expected_toolchain_version
    ):
        raise RefreshError("calibration toolchain identity does not match candidate")
    hashes = result.get("hashes")
    expected_keys = {
        "normal_image_sha256",
        "normalized_config_sha256",
    }
    if not isinstance(hashes, dict) or set(hashes) != expected_keys:
        raise RefreshError("calibration hash set is incomplete or unexpected")
    for key, value in hashes.items():
        if not isinstance(value, str) or not HEX64.fullmatch(value) or value == "0" * 64:
            raise RefreshError(f"calibration hash is invalid: {key}")
    return hashes


def freeze_calibration(
    build_path: pathlib.Path,
    validator_path: pathlib.Path,
    result_path: pathlib.Path,
    source: str,
    *,
    plan_path: pathlib.Path,
    approval_path: pathlib.Path,
    approving_actor: str,
    repository_commit: str,
    run_id: str,
    run_attempt: str,
    expected_plan_sha256: str,
) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", approving_actor):
        raise RefreshError("approving actor is malformed")
    if not HEX40.fullmatch(repository_commit) or repository_commit == "0" * 40:
        raise RefreshError("calibration candidate repository commit is malformed")
    if not HEX64.fullmatch(expected_plan_sha256):
        raise RefreshError("reviewed refresh-plan hash is malformed")
    plan_bytes = plan_path.read_bytes()
    actual_plan_sha256 = sha256_bytes(plan_bytes)
    if not hmac.compare_digest(actual_plan_sha256, expected_plan_sha256):
        raise RefreshError("refresh plan no longer matches reviewed approval hash")
    plan = json.loads(plan_bytes)
    if json.loads(approval_path.read_bytes()) != pending_refresh_approval(plan):
        raise RefreshError("freeze requires the exact pending plan approval")
    if any(re.fullmatch(r"[1-9][0-9]*", value) is None for value in (run_id, run_attempt)):
        raise RefreshError("calibration run identity is malformed")
    reprove_root_source(build_path.resolve().parent, selection=plan.get("root_selection"), applied=True)
    candidate_parent = plan.get("base_repository_commit")
    if (
        not isinstance(candidate_parent, str)
        or HEX40.fullmatch(candidate_parent) is None
        or candidate_parent == "0" * 40
        or candidate_parent == repository_commit
    ):
        raise RefreshError("refresh plan candidate parent is malformed")
    if source != f"forgejo-refresh-run-{run_id}-commit-{repository_commit}":
        raise RefreshError("calibration source is malformed")
    build_text = build_path.read_text()
    validator_text = validator_path.read_text()
    calibration_bytes = result_path.read_bytes()
    values = parse_calibration(
        calibration_bytes,
        plan_bytes=plan_bytes,
        repository_commit=repository_commit,
        run_id=run_id,
        run_attempt=run_attempt,
        expected_kernel_release=one_assignment(build_text, "EXPECTED_KERNEL_RELEASE"),
        expected_toolchain_name=one_assignment(build_text, "TOOLCHAIN_NAME"),
        expected_toolchain_version=one_assignment(build_text, "TOOLCHAIN_CLANG_VERSION"),
        build_text=build_text,
    )
    if plan_path.read_bytes() != plan_bytes or result_path.read_bytes() != calibration_bytes:
        raise RefreshError("refresh plan or calibration result changed during freeze")
    pending_source = pending_calibration_source(build_text)
    if one_assignment(build_text, "CONFIG_HASH_CALIBRATION_SOURCE") != pending_source:
        raise RefreshError("build is not in automated calibration-pending state")
    for name in (
        "EXPECTED_NORMAL_IMAGE_SHA256",
        "EXPECTED_NORMALIZED_CONFIG_SHA256",
    ):
        if one_assignment(build_text, name) != "0" * 64:
            raise RefreshError(f"build is not in calibration mode: {name}")

    build_text = replace_assignment(
        build_text,
        "CONFIG_HASH_CALIBRATION_SOURCE",
        pending_source,
        source,
    )
    mapping = {
        "EXPECTED_NORMAL_IMAGE_SHA256": values["normal_image_sha256"],
        "EXPECTED_NORMALIZED_CONFIG_SHA256": values["normalized_config_sha256"],
    }
    for name, value in mapping.items():
        build_text = replace_assignment(build_text, name, "0" * 64, value)
    validator_text = sync_calibration_binding(
        validator_text,
        sha256_bytes(calibration_bytes),
        {
            **plan_root_binding(plan),
            "candidate_repository_commit": repository_commit,
            "forgejo_run_id": int(run_id),
            "forgejo_run_attempt": int(run_attempt),
            "nomount": nomount_identity(),
            "host_contract": current_host_contract(build_text),
            **mapping,
        },
    )
    validator_text = sync_integrity_hashes(build_text, validator_text)
    approval_bytes = (
        json.dumps(
            {
                **plan_root_binding(plan),
                "schema_version": 1,
                "approving_actor": approving_actor,
                "forgejo_run_attempt": int(run_attempt),
                "forgejo_run_id": int(run_id),
                "candidate_parent_commit": candidate_parent,
                "candidate_repository_commit": repository_commit,
                "refresh_plan_sha256": expected_plan_sha256,
                "calibration_sha256": sha256_bytes(calibration_bytes),
                "selected_source": selected_source_identity(build_text),
                "resolved_manifest": resolved_manifest_identity(build_text),
                "nomount": nomount_identity(),
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode()
    transactional_write(
        {
            build_path: build_text.encode(),
            validator_path: validator_text.encode(),
            approval_path: approval_bytes,
        }
    )


def ensure_disk_backed(path: pathlib.Path) -> None:
    parent = path if path.exists() else path.parent
    result = run(["df", "-P", "-T", str(parent)]).stdout.decode().splitlines()
    if len(result) != 2:
        raise RefreshError(f"unable to identify filesystem backing for {parent}")
    fields = result[1].split()
    if len(fields) < 2 or fields[1] in RAM_FS:
        raise RefreshError(f"refresh audit path is RAM-backed or unknown: {parent}")


def ls_remote(url: str, ref: str) -> str:
    output = run_network(
        ["git", "ls-remote", "--refs", url, ref],
        label=f"live ref lookup for {ref}",
    ).stdout.decode().strip().splitlines()
    if len(output) != 1:
        raise RefreshError(f"live ref is absent or ambiguous: {url} {ref}")
    fields = output[0].split()
    if len(fields) != 2 or fields[1] != ref or not HEX40.fullmatch(fields[0]):
        raise RefreshError(f"live ref response is malformed: {url} {ref}")
    return fields[0]


def remote_tag_ref_identity(url: str, ref: str, label: str) -> tuple[str, str]:
    if re.fullmatch(r"refs/tags/[0-9A-Za-z][0-9A-Za-z._/-]*", ref) is None:
        raise RefreshError(f"{label} tag ref is malformed: {ref}")
    lines = run_network(
        ["git", "ls-remote", url, ref, f"{ref}^{{}}"],
        label=f"{label} tag lookup",
    ).stdout.decode().strip().splitlines()
    identities: dict[str, str] = {}
    for line in lines:
        fields = line.split()
        if len(fields) != 2 or fields[1] not in {ref, f"{ref}^{{}}"} or not HEX40.fullmatch(fields[0]):
            raise RefreshError(f"{label} tag response is malformed: {ref}")
        if fields[1] in identities:
            raise RefreshError(f"{label} tag response is ambiguous: {ref}")
        identities[fields[1]] = fields[0]
    if ref not in identities:
        raise RefreshError(f"{label} tag is absent: {ref}")
    return identities[ref], identities.get(f"{ref}^{{}}", identities[ref])


def remote_tag_identity(url: str, tag: str) -> tuple[str, str]:
    return remote_tag_ref_identity(url, f"refs/tags/{tag}", "KernelSU")


def assert_patchlevel_baseline_current(build_text: str) -> None:
    baseline = selected_source_identity(build_text)["patchlevel_baseline"]
    expected = {
        "tag": "android12-5.10-2026-07_r1",
        "tag_ref": "refs/tags/android12-5.10-2026-07_r1",
        "tag_object": "4a15a046faa686fdb28a2f85de422e670f8f85ff",
        "peeled_commit": "b14525331e0d5d335b037d6ed17d40424ed47b0a",
    }
    if baseline != expected:
        raise RefreshError("patchlevel baseline identity changed")
    actual = remote_tag_ref_identity(
        COMMON_URL, baseline["tag_ref"], "patchlevel baseline"
    )
    expected_identity = (baseline["tag_object"], baseline["peeled_commit"])
    if actual != expected_identity:
        raise RefreshError("patchlevel baseline tag object or peeled commit moved")


def git_text(repository: pathlib.Path, *args: str) -> str:
    return run(["git", f"--git-dir={repository}", *args]).stdout.decode().strip()


def fetch_audit_repository(path: pathlib.Path, url: str, ref: str, old: str, new: str) -> None:
    path.mkdir(mode=0o700)
    run(["git", "init", "--bare", str(path)])
    run_network(
        ["git", f"--git-dir={path}", "fetch", "--force", "--no-tags", url, f"+{ref}:refs/audit/live"],
        label=f"audit fetch for {ref}",
    )
    if git_text(path, "rev-parse", "refs/audit/live") != new:
        raise RefreshError(f"audited checkout changed during fetch: {url} {ref}")
    try:
        run(["git", f"--git-dir={path}", "cat-file", "-e", f"{old}^{{commit}}"])
    except RefreshError:
        run_network(
            ["git", f"--git-dir={path}", "fetch", "--force", "--no-tags", url, old],
            label=f"old-pin audit fetch for {ref}",
        )
    if git_text(path, "rev-parse", f"{old}^{{commit}}") != old:
        raise RefreshError(f"old pin could not be audited: {old}")


def fetch_source_audit_repository(
    path: pathlib.Path, url: str, ref: str, old: str, new: str
) -> None:
    path.mkdir(mode=0o700)
    run(["git", "init", "--bare", str(path)])
    run_network(
        [
            "git",
            f"--git-dir={path}",
            "fetch",
            "--force",
            "--no-tags",
            f"--depth={MAX_SOURCE_FORWARD_COMMITS + 1}",
            url,
            f"+{ref}:refs/audit/live",
        ],
        label=f"bounded source audit fetch for {ref}",
    )
    if git_text(path, "rev-parse", "refs/audit/live") != new:
        raise RefreshError("selected source ref moved during bounded fetch")
    try:
        run(["git", f"--git-dir={path}", "cat-file", "-e", f"{old}^{{commit}}"])
    except RefreshError as error:
        raise RefreshError(
            "selected source advance exceeds the bounded audit history"
        ) from error


def retain_kernel_patches_pin_if_semantically_current(
    repository: pathlib.Path,
    url: str,
    pinned: str,
    live: str,
    workspace: pathlib.Path,
) -> str:
    if live == pinned:
        return pinned
    for required in set(kernel_patches_freshness.pinned_commits(workspace).values()):
        try:
            run(["git", f"--git-dir={repository}", "cat-file", "-e", f"{required}^{{commit}}"])
        except RefreshError:
            run_network(
                ["git", f"--git-dir={repository}", "fetch", "--force", "--no-tags", url, required],
                label=f"retained kernel_patches pin audit fetch for {required}",
            )
    try:
        return kernel_patches_freshness.select_refresh_pin(repository, live, workspace, "android12-5.10")
    except kernel_patches_freshness.SemanticFreshnessError as error:
        raise RefreshError(str(error)) from error


def relation_for(repository: pathlib.Path, old: str, new: str) -> tuple[str, dict]:
    old_tree = git_text(repository, "rev-parse", f"{old}^{{tree}}")
    new_tree = git_text(repository, "rev-parse", f"{new}^{{tree}}")
    changed_paths = []
    if old != new:
        changed_paths = git_text(repository, "diff", "--name-status", old, new).splitlines()
        if len(changed_paths) > 500:
            raise RefreshError(f"component review exceeds 500 changed paths: {old} -> {new}")
    evidence: dict[str, object] = {
        "old_tree": old_tree,
        "new_tree": new_tree,
        "new_subject": git_text(repository, "log", "-1", "--format=%s", new),
        "changed_paths": changed_paths,
    }
    if old == new:
        evidence["forward_commit_count"] = 0
        return "unchanged", evidence
    ancestor = subprocess.run(
        ["git", f"--git-dir={repository}", "merge-base", "--is-ancestor", old, new],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode
    if ancestor == 0:
        evidence["forward_commit_count"] = int(
            git_text(repository, "rev-list", "--count", f"{old}..{new}")
        )
        return "forward", evidence
    evidence["forward_commit_count"] = None
    if old_tree == new_tree:
        return "equivalent-tree", evidence
    raise RefreshError(f"non-forward component rewrite changes consumed content: {old} -> {new}")


def calibration_required_for_components(components: dict) -> bool:
    return any(item["old"] != item["new"] for item in components.values())


def assert_selected_source_current(build_text: str, workspace: pathlib.Path) -> None:
    source = selected_source_identity(build_text)
    ref = source["branch_ref"]
    response = run_network(
        [
            "timeout",
            "90s",
            "git",
            "ls-remote",
            "--refs",
            COMMON_URL,
            ref,
        ],
        label="selected Android 12/5.10 source lookup",
        input_bytes=b"",
    ).stdout
    resolver = workspace / "tools/android12_release_resolver.py"
    run(
        [
            sys.executable,
            str(resolver),
            "--expected-branch-ref",
            ref,
            "--expected-head",
            source["selected_head_commit"],
        ],
        input_bytes=response,
    )


def assert_resolved_manifest_exact(build_text: str, workspace: pathlib.Path) -> None:
    identity = resolved_manifest_identity(build_text)
    path = workspace / identity["path"]
    raw = path.read_bytes()
    if sha256_bytes(raw) != identity["sha256"]:
        raise RefreshError("committed resolved manifest SHA-256 changed")
    projects = list(ET.fromstring(raw).iter("project"))
    if len(projects) != identity["project_count"]:
        raise RefreshError("committed resolved manifest project count changed")
    source = selected_source_identity(build_text)
    common = [
        project
        for project in projects
        if project.get("name") == "kernel/common" and project.get("path") == "common"
    ]
    branch = source["branch_ref"].removeprefix("refs/heads/")
    if len(common) != 1 or (
        common[0].get("revision") != source["selected_head_commit"]
        or common[0].get("upstream") != branch
        or common[0].get("dest-branch") != branch
    ):
        raise RefreshError("committed resolved manifest kernel/common identity changed")


def discover(build_path: pathlib.Path, audit_root: pathlib.Path, output_path: pathlib.Path) -> dict:
    """Review a refresh; a failed review removes a NoMount ZIP it downloaded beside the plan."""
    existing = set(output_path.parent.glob("*.zip"))
    try:
        return _discover(build_path, audit_root, output_path)
    except BaseException:
        for asset in set(output_path.parent.glob("*.zip")) - existing:
            asset.unlink(missing_ok=True)
        raise


def _discover(build_path: pathlib.Path, audit_root: pathlib.Path, output_path: pathlib.Path) -> dict:
    workspace = build_path.resolve().parent
    ensure_disk_backed(audit_root)
    if audit_root.exists() or audit_root.is_symlink():
        raise RefreshError(f"refresh audit directory already exists: {audit_root}")
    audit_root.mkdir(parents=True, mode=0o700)
    build_text = build_path.read_text()
    validate_root(build_text, bakasu_contract.active_selection(workspace, "android12"))
    patch_identity = susfs_patch_contract.load_contract(workspace)
    nomount_transition = nomount_refresh.discover(workspace, output_path.parent, ls_remote)
    nomount_changed = nomount_transition["old"] != nomount_transition["new"]
    assert_resolved_manifest_exact(build_text, workspace)
    assert_patchlevel_baseline_current(build_text)
    manifest_identity = resolved_manifest_identity(build_text)
    committed_manifest = (workspace / manifest_identity["path"]).read_bytes()
    manifest_ref = f"refs/heads/{one_assignment(build_text, 'MANIFEST_BRANCH')}"
    manifest_live_head = ls_remote(MANIFEST_URL, manifest_ref)
    if manifest_live_head != one_assignment(build_text, "MANIFEST_HEAD"):
        raise RefreshError(
            "kernel manifest branch moved outside the selected source retarget"
        )
    source_transition = discover_source_head_transition(
        build_text, committed_manifest, audit_root / "source-common.git"
    )
    live = {constant: ls_remote(item["url"], item["ref"]) for constant, item in COMPONENTS.items()}
    plan_components = {}
    repositories = {}
    for index, (constant, item) in enumerate(COMPONENTS.items()):
        old = one_assignment(build_text, constant)
        new = live[constant]
        repository = audit_root / f"{index:02d}-{constant.lower()}.git"
        fetch_audit_repository(repository, item["url"], item["ref"], old, new)
        if constant == "KERNEL_PATCHES_COMMIT":
            new = retain_kernel_patches_pin_if_semantically_current(
                repository, item["url"], old, new, workspace
            )
        if constant == "KERNEL_PATCHES_COMMIT" and old != new and not kernel_patches_freshness.forward_relation(repository, old, new):
            relation, evidence = kernel_patches_freshness.bridge_component_relation(repository, old, new, workspace, "android12-5.10")
        else:
            relation, evidence = relation_for(repository, old, new)
        repositories[constant] = repository
        plan_components[constant] = {
            "name": item["name"],
            "url": item["url"],
            "ref": item["ref"],
            "old": old,
            "new": new,
            "relation": relation,
            **evidence,
        }

    validate_root(build_text, bakasu_contract.active_selection(workspace, 'android12'))
    root_selection = discover_root_source(workspace, audit_root)
    plan_components["KERNELSU_COMMIT"] = root_selection['component']
    source_inputs = refresh_source_contract.audit(workspace, repositories, plan_components, "android12-5.10", audit_root)
    atomic_write(audit_root / "source-input-contracts.json",
                 (json.dumps(source_inputs, indent=2, sort_keys=True) + "\n").encode())
    for constant, item in COMPONENTS.items():
        if ls_remote(item["url"], item["ref"]) != live[constant]:
            raise RefreshError(f"live component moved during deterministic review: {constant}")
    expected_source_head = (
        source_transition["new_head"]
        if source_transition is not None
        else one_assignment(build_text, "SELECTED_HEAD_COMMIT")
    )
    if ls_remote(COMMON_URL, one_assignment(build_text, "SOURCE_BRANCH_REF")) != (
        expected_source_head
    ):
        raise RefreshError(
            "selected source branch moved during deterministic review"
        )
    if ls_remote(MANIFEST_URL, manifest_ref) != manifest_live_head:
        raise RefreshError(
            "kernel manifest branch moved during deterministic review"
        )
    assert_patchlevel_baseline_current(build_text)

    repository_commit = run(["git", "-C", str(workspace), "rev-parse", "HEAD"]).stdout.decode().strip()
    if not HEX40.fullmatch(repository_commit):
        raise RefreshError("repository HEAD is malformed")
    calibration_required = (
        nomount_changed or
        (calibration_is_pending(build_text) or calibration_is_stale(build_text))
        or source_transition is not None
        or calibration_required_for_components(plan_components)
    )
    changes_detected = (
        source_transition is not None
        or any(item["old"] != item["new"] for item in plan_components.values())
        or calibration_required
    )
    source_candidate_text = (
        retarget_build_contract(build_text, source_transition)
        if source_transition is not None
        else build_text
    )
    plan = {
        "schema_version": 3,
        "host_contract": current_host_contract(build_text),
        "nomount": nomount_transition["new"],
        "nomount_transition": nomount_transition,
        "base_repository_commit": repository_commit,
        "calibration_required": calibration_required,
        "changes_detected": changes_detected,
        "policy": {
            "selected_source": (
                "pinned-live-lts-head-bounded-forward-retarget"
                if source_transition is not None
                else "pinned-live-lts-head-fail-if-branch-advances"
            ),
            "component_updates": "review-moving-refs-without-changing-source",
            "calibration": "selected-source-dependent-fail-closed",
            "rewrites": "fail-closed-for-human-review",
            "toolchain": CURRENT_TOOLCHAIN_POLICY,
        },
        "components": plan_components,
        "susfs_patches": bakasu_contract.patches(root_selection["identity"]),
        **root_binding(root_selection),
        "root_selection": root_selection,
        "selected_source": selected_source_identity(source_candidate_text),
        "resolved_manifest": resolved_manifest_identity(source_candidate_text),
        **(
            {"source_transition": source_transition}
            if source_transition is not None
            else {}
        ),
    }
    if susfs_patch_contract.load_contract(workspace) != patch_identity:
        raise RefreshError("Baka auxiliary contract moved during discovery")
    nomount_refresh.assert_transition_live(nomount_transition, ls_remote)
    validate_plan(plan, build_text, workspace=workspace)
    atomic_write(output_path, (json.dumps(plan, indent=2, sort_keys=True) + "\n").encode())
    return plan


def defaults(root: pathlib.Path) -> dict[str, pathlib.Path]:
    return {
        "build": root / "build-gki-5.10.sh",
        "validator": root / "tests/validate-host-build.sh",
        "report": root / "reproducibility/latest-component-refresh.json",
        "approval": root / "reproducibility/latest-component-refresh-approval.json",
        "release_resolver_test": root / "tests/test_android12_release_resolver.py",
        "refresh_test": root / "tests/test_refresh_android12_components.py",
        "wild_upstream_test": root / "tests/test_wild_upstream_contract.py",
    }


def validate_plan_repository_commit(plan: dict, repository_commit: str) -> None:
    if not HEX40.fullmatch(repository_commit):
        raise RefreshError("current repository commit is malformed")
    if plan.get("base_repository_commit") != repository_commit:
        raise RefreshError("refresh plan was not generated from the current repository commit")


def validate_calibration_source(source: str, repository_commit: str, run_id: str | None) -> None:
    match = re.fullmatch(r"forgejo-refresh-run-([0-9]+)-commit-([0-9a-f]{40})", source)
    if match is None:
        raise RefreshError("calibration source is malformed")
    if match.group(2) != repository_commit:
        raise RefreshError("calibration provenance commit is not the current repository commit")
    if run_id is not None and match.group(1) != run_id:
        raise RefreshError("calibration provenance run does not match GITHUB_RUN_ID")


def correlate_child_run(
    runs: list[dict],
    *,
    before_run_id: int,
    final_sha: str,
    ready_branch: str,
    parent_run_id: str,
    plan_sha256: str,
    refresh_changed: str,
    calibration_performed: str,
) -> dict | None:
    if before_run_id < 0 or not HEX40.fullmatch(final_sha):
        raise RefreshError("child correlation run boundary or commit is malformed")
    if not re.fullmatch(r"automation/android12-5\.10-ready-[0-9]+-[0-9]+", ready_branch):
        raise RefreshError("child correlation branch is malformed")
    if not re.fullmatch(r"[0-9]+", parent_run_id) or not HEX64.fullmatch(plan_sha256):
        raise RefreshError("child correlation parent or plan hash is malformed")
    if refresh_changed not in {"true", "false"} or calibration_performed not in {"true", "false"}:
        raise RefreshError("child correlation change decision is malformed")
    matches: list[dict] = []
    for run_data in runs:
        if (
            not isinstance(run_data, dict)
            or not isinstance(run_data.get("id"), int)
            or isinstance(run_data["id"], bool)
            or run_data["id"] <= before_run_id
            or run_data.get("workflow_id") != "build-gki.yml"
            or run_data.get("commit_sha") != final_sha
            or run_data.get("prettyref") != ready_branch
        ):
            continue
        try:
            payload = json.loads(run_data["event_payload"])
            inputs = payload["inputs"]
        except (KeyError, TypeError, json.JSONDecodeError) as error:
            raise RefreshError("matching child run has malformed event payload") from error
        expected_inputs = {
            "expected_commit": final_sha,
            "parent_run_id": parent_run_id,
            "refresh_plan_sha256": plan_sha256,
            "refresh_changed": refresh_changed,
            "calibration_performed": calibration_performed,
        }
        if payload.get("ref") != "refs/heads/" + ready_branch or inputs != expected_inputs:
            raise RefreshError("matching child run event payload is not exactly correlated")
        matches.append(run_data)
    if len(matches) > 1:
        raise RefreshError("ambiguous correlated child build")
    return matches[0] if matches else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=pathlib.Path, default=pathlib.Path.cwd())
    subparsers = parser.add_subparsers(dest="command", required=True)
    discover_parser = subparsers.add_parser("discover")
    discover_parser.add_argument("--audit-dir", type=pathlib.Path, required=True)
    discover_parser.add_argument("--output", type=pathlib.Path, required=True)
    apply_parser = subparsers.add_parser("apply")
    apply_parser.add_argument("--plan", type=pathlib.Path, required=True)
    apply_parser.add_argument("--expected-plan-sha256", required=True)
    validate_parser = subparsers.add_parser("validate-plan")
    validate_parser.add_argument("--plan", type=pathlib.Path, required=True)
    freeze_parser = subparsers.add_parser("freeze")
    freeze_parser.add_argument("--result", type=pathlib.Path, required=True)
    freeze_parser.add_argument("--plan", type=pathlib.Path, required=True)
    freeze_parser.add_argument("--source", required=True)
    freeze_parser.add_argument("--expected-plan-sha256", required=True)
    freeze_parser.add_argument("--approving-actor", required=True)
    correlate_parser = subparsers.add_parser("correlate-child")
    correlate_parser.add_argument("--runs", type=pathlib.Path, required=True)
    correlate_parser.add_argument("--before-run-id", type=int, required=True)
    correlate_parser.add_argument("--final-sha", required=True)
    correlate_parser.add_argument("--ready-branch", required=True)
    correlate_parser.add_argument("--parent-run-id", required=True)
    correlate_parser.add_argument("--plan-sha256", required=True)
    correlate_parser.add_argument("--refresh-changed", required=True)
    correlate_parser.add_argument("--calibration-performed", required=True)
    args = parser.parse_args()
    paths = defaults(args.root.resolve())
    root = args.root.resolve()
    try:
        repository_root = pathlib.Path(
            run(["git", "-C", str(root), "rev-parse", "--show-toplevel"]).stdout.decode().strip()
        ).resolve()
        if repository_root != root:
            raise RefreshError("--root must be the exact repository root")
        if args.command == "discover":
            ensure_disk_backed(args.audit_dir.resolve())
            ensure_disk_backed(args.output.resolve())
            discover(paths["build"], args.audit_dir.resolve(), args.output.resolve())
        elif args.command == "apply":
            plan_path = args.plan.resolve()
            if args.plan.is_symlink() or not plan_path.is_file():
                raise RefreshError("apply plan must be a non-symlink file")
            ensure_disk_backed(plan_path)
            plan = load_bound_plan(plan_path, args.expected_plan_sha256)
            repository_commit = run(["git", "-C", str(root), "rev-parse", "HEAD"]).stdout.decode().strip()
            validate_plan_repository_commit(plan, repository_commit)
            changed = apply_plan(
                paths["build"],
                paths["validator"],
                paths["report"],
                paths["approval"],
                plan,
                source_contract_paths=(
                    paths["release_resolver_test"],
                ),
                asset_dir=plan_path.parent,
            )
            print("changed" if changed else "unchanged")
        elif args.command == "validate-plan":
            plan_path = args.plan.resolve()
            if args.plan.is_symlink() or not plan_path.is_file():
                raise RefreshError("validation plan must be a non-symlink file")
            validate_plan(
                json.loads(plan_path.read_text()),
                paths["build"].read_text(),
                expected_component_pins="new",
            )
            reprove_root_source(root, selection=json.loads(plan_path.read_text()).get("root_selection"), applied=True)
        elif args.command == "freeze":
            result_path = args.result.resolve()
            plan_path = args.plan.resolve()
            if args.result.is_symlink() or not result_path.is_file():
                raise RefreshError("freeze result must be a non-symlink file")
            if args.plan.is_symlink() or not plan_path.is_file():
                raise RefreshError("freeze plan must be a non-symlink file")
            ensure_disk_backed(result_path)
            ensure_disk_backed(plan_path)
            repository_commit = run(["git", "-C", str(root), "rev-parse", "HEAD"]).stdout.decode().strip()
            run_id = os.environ.get("GITHUB_RUN_ID", "")
            run_attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
            validate_calibration_source(
                args.source, repository_commit, run_id
            )
            freeze_calibration(
                paths["build"],
                paths["validator"],
                result_path,
                args.source,
                plan_path=plan_path,
                approval_path=paths["approval"],
                approving_actor=args.approving_actor,
                repository_commit=repository_commit,
                run_id=run_id,
                run_attempt=run_attempt,
                expected_plan_sha256=args.expected_plan_sha256,
            )
        elif args.command == "correlate-child":
            runs_path = args.runs.resolve()
            if args.runs.is_symlink() or not runs_path.is_file():
                raise RefreshError("child run response must be a non-symlink file")
            ensure_disk_backed(runs_path)
            response = json.loads(runs_path.read_text())
            runs = response.get("workflow_runs") if isinstance(response, dict) else None
            if not isinstance(runs, list):
                raise RefreshError("Forgejo child run response is malformed")
            match = correlate_child_run(
                runs,
                before_run_id=args.before_run_id,
                final_sha=args.final_sha,
                ready_branch=args.ready_branch,
                parent_run_id=args.parent_run_id,
                plan_sha256=args.plan_sha256,
                refresh_changed=args.refresh_changed,
                calibration_performed=args.calibration_performed,
            )
            if match is not None:
                print(match["id"])
    except (OSError, ValueError, RefreshError, nomount_contract.ContractError, susfs_patch_contract.ContractError, refresh_source_contract.ContractError, kernel_patches_freshness.SemanticFreshnessError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
