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
    from . import kernelsu_official_freshness as official_freshness
    from . import nomount_contract
    from . import nomount_refresh
    from . import susfs_patch_contract
    from . import refresh_source_contract
else:
    import kernel_patches_semantic_freshness as kernel_patches_freshness
    import kernelsu_official_freshness as official_freshness
    import nomount_contract
    import nomount_refresh
    import susfs_patch_contract
    import refresh_source_contract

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
            "KERNELSU_COMMIT",
            {
                "name": "KernelSU-Next",
                "url": "https://github.com/pershoot/KernelSU-Next.git",
                "ref": "refs/heads/dev-susfs",
            },
        ),
        (
            "KERNELSU_BASE_COMMIT",
            {
                "name": "KernelSU-Next-base",
                "url": "https://github.com/pershoot/KernelSU-Next.git",
                "ref": "refs/heads/dev",
            },
        ),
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

PAIRED_KERNELSU_FORWARD_RELATION = "paired-forward-kernelsu-update"
INTEGRATION_ONLY_FORWARD_RELATION = "integration-only-forward"
INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION = "integration-only-equivalent-tree"
REVIEWED_INTEGRATION_SERIES_LENGTH = 13
ALLOWED_INTEGRATION_SUBJECT_TRANSITIONS = {
    (
        "kernel: susfs (v2.2.0): Introduce SuSFS",
        "kernel: susfs (v2.3.0): Introduce SuSFS",
    ),
}
PAIRED_KERNELSU_EVIDENCE_KEYS = (
    "old_tree", "new_tree", "new_subject", "changed_paths",
    "forward_commit_count", "reverse_commit_count",
    "old_integrated_kernel_tree", "new_integrated_kernel_tree",
    "integrated_kernel_changed_paths", "old_base", "new_base",
    "old_base_tree", "new_base_tree", "base_changed_paths",
    "old_base_kernel_tree", "new_base_kernel_tree",
    "base_kernel_changed_paths", "old_integration_merge_base",
    "new_integration_merge_base", "base_merge_base",
    "old_integration_commits", "new_integration_commits",
    "old_integration_commits_sha256", "new_integration_commits_sha256",
    "old_integration_commit_count", "new_integration_commit_count",
    "base_forward_commits", "base_forward_commits_sha256",
    "old_integration_subjects", "new_integration_subjects",
    "old_integration_subjects_sha256", "new_integration_subjects_sha256",
    "old_integration_subject_count", "new_integration_subject_count",
    "old_integration_patch_ids", "new_integration_patch_ids",
    "old_integration_patch_ids_sha256", "new_integration_patch_ids_sha256",
    "old_integration_patch_id_count", "new_integration_patch_id_count",
    "integration_series_comparison", "base_forward_commit_count",
    "old_official_sync_commit", "new_official_sync_commit",
    "official_sync_repository", "official_sync_ref",
    "official_sync_remote_head",
)
INTEGRATION_ONLY_EVIDENCE_KEYS = (
    *PAIRED_KERNELSU_EVIDENCE_KEYS,
    "integration_forward_merge_base",
)
INTEGRATION_ONLY_EQUIVALENT_TREE_EVIDENCE_KEYS = (
    *PAIRED_KERNELSU_EVIDENCE_KEYS,
    "rewrite_merge_base",
)
KERNELSU_OFFICIAL_SYNC_FIXED = {
    "repository": "https://github.com/KernelSU-Next/KernelSU-Next.git",
    "branch": "dev",
    "version_offset": 30000,
}

# This is a single, independently reviewed upstream force-push transition.  It
# is deliberately data-bound rather than a policy exception: every identity,
# tree, path set, replayed integration subject, integration commit list, setup
# blob, and security-sensitive kernel blob must still match exactly.
REVIEWED_KERNELSU_REWRITE = {
    "old": "daf1347b3ca1b8bd78d37a9024e6e7de6863534c",
    "new": "1ce76ef55805697fcfa56aa18fb8dacd06b0dafb",
    "old_base": "36874077d8ec513d9e2cc05d7dc884c3aaf1f604",
    "new_base": "234f6e040fcbca18b16d2398e1aa225712ec99ad",
    "relation": "reviewed-kernelsu-rewrite",
    "old_tree": "d34094d3bd82b0329fb65af55aee65f4be933077",
    "new_tree": "f91b07db6ff8cfd1fdc84784933d9f89d11d7bf0",
    "old_base_tree": "1f896b54b4f8f99199cab986d2ccf730ac77f1e8",
    "new_base_tree": "5de4560cba5c2edfef83b0a8c1d2131beb9da0f6",
    "new_subject": "manager: feat: Haptic feedback",
    "changed_paths": [
        "M\t.github/workflows/ksud.yml",
        "M\t.gitignore",
        "M\tkernel/manager/apk_sign.c",
        "M\tmanager/app/src/main/java/com/rifsxd/ksunext/ui/screen/Home.kt",
        "M\tmanager/app/src/main/java/com/rifsxd/ksunext/ui/screen/Module.kt",
        "M\tmanager/app/src/main/java/com/rifsxd/ksunext/ui/webui/WebUIActivity.kt",
        "M\tuserspace/ksud/build.rs",
        "M\tuserspace/ksud/src/boot_patch.rs",
        "M\tuserspace/ksud/src/cli.rs",
        "M\tuserspace/ksud/src/cli_non_android.rs",
        "A\tuserspace/ksud/src/lkm_image.rs",
        "A\tuserspace/ksud/src/lkm_image_bootstrap.S",
        "A\tuserspace/ksud/src/lkm_image_btf.rs",
        "M\tuserspace/ksud/src/main.rs",
    ],
    "changed_paths_sha256": "e9637e51ea725aa6c961baeba9f126fe7c5868c36b50990cb05dfbe40276536d",
    "base_changed_paths": [
        "M\t.github/workflows/ksud.yml",
        "M\t.gitignore",
        "M\tkernel/manager/apk_sign.c",
        "M\tuserspace/ksud/build.rs",
        "M\tuserspace/ksud/src/boot_patch.rs",
        "M\tuserspace/ksud/src/cli.rs",
        "M\tuserspace/ksud/src/cli_non_android.rs",
        "A\tuserspace/ksud/src/lkm_image.rs",
        "A\tuserspace/ksud/src/lkm_image_bootstrap.S",
        "A\tuserspace/ksud/src/lkm_image_btf.rs",
        "M\tuserspace/ksud/src/main.rs",
    ],
    "base_changed_paths_sha256": "a2f396c7f78658dc8f272ab49cdeb197f1d8f2b247818856c3dc3ce97095cafc",
    "old_integrated_kernel_tree": "ef7fbde38d3e04c177ed8a83f320c8bc18b38509",
    "new_integrated_kernel_tree": "a26add0d713316b1f63200588c12c6f31ad69295",
    "integrated_kernel_changed_paths": ["M\tmanager/apk_sign.c"],
    "integrated_kernel_changed_paths_sha256": "e49e8fb34026e5b8dfd32ec5f17ece402124bfa6031c83c1aa720ea6f04ca12b",
    "rewrite_merge_base": "36874077d8ec513d9e2cc05d7dc884c3aaf1f604",
    "old_integration_merge_base": "36874077d8ec513d9e2cc05d7dc884c3aaf1f604",
    "new_integration_merge_base": "234f6e040fcbca18b16d2398e1aa225712ec99ad",
    "base_merge_base": "36874077d8ec513d9e2cc05d7dc884c3aaf1f604",
    "old_integration_commit_count": 13,
    "new_integration_commit_count": 13,
    "base_forward_commit_count": 4,
    "integration_subjects_sha256": "48080adcf3ab9ca495145465545c05ede65b95b27a8d1c7308d12fb236e742ea",
    "old_integration_commits_sha256": "15c734f557789f1a16594f6f6fa67e31f674a597cd2c91fcd53673ce3b33ddf7",
    "new_integration_commits_sha256": "c35e17bf61843bd79d1562a78f957c7153e24856650ae8f3e3c60e5191e23224",
    "base_forward_commits_sha256": "177728eaf823e13d9d37ea4ae92fb081f50deef4f53d507dfd2e35f40c5578df",
    "setup_blob": "94b94d9546f21cadca3bc87ab96b1bc97330911e",
    "kbuild_blob": "f51f739a6162572d4ab71a8eae22855fb5250c21",
    "kconfig_blob": "1f30a997c9756a80b9946a9be74cefe4d5d9c1d5",
    "old_apk_sign_blob": "63d3edd9d8e766afd4fc9b1dc044ed16eeaf99f6",
    "new_apk_sign_blob": "e40aa9eea69c4675d81ff64919da87f2ee4110b2",
    "lkm_image_blob": "40d0a2dacf44d70622e964e3d314dd6c9b4d3f9a",
    "lkm_bootstrap_blob": "0ae6eba0d4437bc201566303e8769cff0e038bc0",
    "lkm_btf_blob": "1645568d5a7ff56788adfa71f7df81b190982cd5",
    "forward_commit_count": None,
    "semantic_assertions": [
        "paired dev base advances exactly four commits",
        "dev-susfs replays the same ordered thirteen integration subjects",
        "kernel setup.sh, Kbuild, and Kconfig blobs are unchanged",
        "consumed kernel delta is exactly kernel/manager/apk_sign.c",
        "boot-patch-v2 adds offline LKM injection with BTF-derived ABI checks",
        "boot-patch-v2 intentionally removes capability, modules-disabled, and LSM hook calls around direct load_module",
        "v1 scanner removed; strict single-v2 and v3 rejection retained; ZIP64 rejected",
    ],
}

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
        )
    except subprocess.CalledProcessError as error:
        stderr = error.stderr.decode(errors="replace").strip()
        raise RefreshError(f"command failed ({' '.join(command)}): {stderr}") from error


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


def replace_validator_literal(text: str, name: str, old: str, new: str) -> str:
    if old == new:
        return text
    needle = f'{name}="{old}"'
    if needle not in text:
        raise RefreshError(f"validator does not pin current {name}")
    return text.replace(needle, f'{name}="{new}"')


def retarget_owned_component_contract_text(
    text: str, build_text: str, plan: dict
) -> str:
    """Retarget exact static Android 12 component expectations in their owner."""
    replacements = (
        (
            "ANDROID12_SOURCE_COMMIT",
            one_assignment(build_text, "KERNELSU_COMMIT"),
            str(plan["components"]["KERNELSU_COMMIT"]["new"]),
            True,
        ),
        (
            "ANDROID12_BASE_COMMIT",
            one_assignment(build_text, "KERNELSU_BASE_COMMIT"),
            str(plan["components"]["KERNELSU_BASE_COMMIT"]["new"]),
            True,
        ),
        (
            "ANDROID12_VERSION",
            one_assignment(build_text, "EXPECTED_KERNELSU_VERSION"),
            str(plan["kernelsu"]["expected_version"]),
            False,
        ),
    )
    updated = text
    for name, old, new, quoted in replacements:
        if quoted:
            if HEX40.fullmatch(old) is None or HEX40.fullmatch(new) is None:
                raise RefreshError(f"owned component fixture {name} is malformed")
            old_assignment = f'    {name} = "{old}"'
            new_assignment = f'    {name} = "{new}"'
        else:
            if not old.isdigit() or not new.isdigit():
                raise RefreshError(f"owned component fixture {name} is malformed")
            old_assignment = f"    {name} = {old}"
            new_assignment = f"    {name} = {new}"
        if updated.count(old_assignment) != 1:
            raise RefreshError(
                f"owned component fixture does not exactly pin current {name}"
            )
        updated = updated.replace(old_assignment, new_assignment, 1)
    return updated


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


def integration_subjects_equivalent(old: list[str], new: list[str]) -> bool:
    if old == new:
        return True
    if (
        len(old) != REVIEWED_INTEGRATION_SERIES_LENGTH
        or len(new) != REVIEWED_INTEGRATION_SERIES_LENGTH
    ):
        return False
    transitions = [
        (before, after)
        for before, after in zip(old, new)
        if before != after
    ]
    return (
        len(transitions) == 1
        and transitions[0] in ALLOWED_INTEGRATION_SUBJECT_TRANSITIONS
    )


def integration_rewrite_subjects_allowed(
    old: list[str], new: list[str], *, full_series_rewrite: bool
) -> bool:
    if old == new:
        return True
    return full_series_rewrite and integration_subjects_equivalent(old, new)


def integration_series_comparison(
    old_subjects: list[str],
    new_subjects: list[str],
    old_patch_ids: list[str],
    new_patch_ids: list[str],
) -> str:
    if old_patch_ids == new_patch_ids and old_subjects == new_subjects:
        return "identical-reviewed-series"
    if (
        old_patch_ids == new_patch_ids
        and integration_subjects_equivalent(old_subjects, new_subjects)
    ):
        return "metadata-equivalent-reviewed-series"
    return "different-reviewed-series"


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
    try:
        with candidate.open("xb") as stream:
            stream.write(data)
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


CURRENT_HOST_CONTRACT = {
    "host_clang_sha256":
        "ea47045f5972b743ec57a6757e80cf3ddc652ee38929947051d9598bb489ff24",
    "host_clangxx_sha256":
        "fdc52142be6e833aceebde32e8bb40217ae1b499db695dc5571117ad589167f8",
    "host_lld_sha256":
        "c6f5310961879d0fca51441ea0ea9aab3c1bbf59110bbe260d857ca732863f3a",
    "host_clang_version": "clang version 23.1.1",
    "host_lld_version": "LLD 23.1.1 (compatible with GNU linkers)",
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


def validate_refresh_baseline_migration(plan_bytes, approval_bytes, build_text, *, plan_path, bindings):
    """Validate only the exact historical pair, never authorize current calibration.

    The in-memory boundary projection checks the unchanged source/product contract
    against today's build after separately checking the fixed historical host.
    Approval checks always consume the authentic, unmodified plan and bytes.
    """
    if "GKI_REFRESH_PLAN_FILE" in os.environ or "GKI_REFRESH_PLAN_SHA256" in os.environ:
        raise RefreshError("refresh-only baseline cannot use candidate evidence")
    if (sha256_bytes(plan_bytes) != HISTORICAL_REFRESH_PLAN_SHA256
            or sha256_bytes(approval_bytes) != HISTORICAL_REFRESH_APPROVAL_SHA256):
        raise RefreshError("refresh-only historical plan/approval bytes changed")
    host = current_host_contract(build_text)
    plan = json.loads(plan_bytes)
    approval = json.loads(approval_bytes)
    boundary = plan["source_transition"]["target_boundary"]
    if {key: boundary.get(key) for key in host} != HISTORICAL_HOST_CONTRACT:
        raise RefreshError("refresh-only historical host identity changed")
    projected = json.loads(plan_bytes)
    projected["host_contract"] = host
    projected["source_transition"]["target_boundary"].update(host)
    validate_plan(projected, build_text, expected_component_pins="new")
    validate_refresh_approval_evidence(approval, plan, plan_path=plan_path,
        build_text=build_text, pending_approval=pending_refresh_approval(plan))
    _validate_calibration_binding(approval, build_text, bindings)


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


def validate_calibration_binding(approval: dict, build_text: str, bindings: dict) -> None:
    _validate_calibration_binding(approval, build_text, bindings)
    if bindings[approval["calibration_sha256"]].get("host_contract") != current_host_contract(build_text):
        raise RefreshError("Android12 calibration binding host contract is absent or changed")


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
    build_text: str, reviewed: dict, *, applied: bool = False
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
        **CURRENT_HOST_CONTRACT,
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
    except susfs_patch_contract.ContractError as error:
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
        plan.get("selected_source") == selected_source_identity(build_text)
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
    # Historical Images predate either NoMount dev or OPEN_REDIRECT=y.
    # Preserve their hashes and approvals until a new calibration replaces them.
    source = one_assignment(build_text, "CONFIG_HASH_CALIBRATION_SOURCE")
    if source in {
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
) -> None:
    if "nomount" in plan and approval != pending_approval and "nomount" not in approval:
        raise RefreshError("Android12 approval is missing its reviewed NoMount identity")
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
        "refresh_plan_sha256": (sha256_bytes((json.dumps(plan, indent=2, sort_keys=True) + "\n").encode())
                                if official_freshness.FIELD in plan else None),
        "resolved_manifest": plan["resolved_manifest"],
        "schema_version": 1,
        "selected_source": plan["selected_source"],
        "status": "component-refresh-awaiting-approved-calibration",
    }


def validate_paired_kernelsu_evidence(item: dict, base_item: dict, *, official_head=None) -> None:
    if official_head is None:
        official_head = item.get("new_base")
    integration_only = item.get("relation") in {
        INTEGRATION_ONLY_FORWARD_RELATION,
        INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
    }
    equivalent_rewrite = (
        item.get("relation") == INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION
    )
    expected_keys = {
        "name", "url", "ref", "old", "new", "relation",
        *(INTEGRATION_ONLY_EQUIVALENT_TREE_EVIDENCE_KEYS
          if equivalent_rewrite else (INTEGRATION_ONLY_EVIDENCE_KEYS
          if integration_only else PAIRED_KERNELSU_EVIDENCE_KEYS)),
    }
    if set(item) != expected_keys:
        raise RefreshError("paired KernelSU update evidence schema is malformed")
    hex_fields = (
        "old", "new", "old_tree", "new_tree", "old_integrated_kernel_tree",
        "new_integrated_kernel_tree", "old_base", "new_base", "old_base_tree",
        "new_base_tree", "old_base_kernel_tree", "new_base_kernel_tree",
        "old_integration_merge_base", "new_integration_merge_base", "base_merge_base",
        "old_official_sync_commit", "new_official_sync_commit",
        "official_sync_remote_head",
    )
    if any(not HEX40.fullmatch(str(item.get(key, ""))) for key in hex_fields):
        raise RefreshError("paired KernelSU update tree/ancestry evidence is malformed")
    for key in (
        "changed_paths", "integrated_kernel_changed_paths", "base_changed_paths",
        "base_kernel_changed_paths",
    ):
        paths = item.get(key)
        if not isinstance(paths, list) or len(paths) != len(set(paths)):
            raise RefreshError("paired KernelSU changed-path evidence is malformed")
        for line in paths:
            if not isinstance(line, str) or not line or "\x00" in line:
                raise RefreshError("paired KernelSU changed-path evidence is malformed")
            for value in line.split("\t")[1:]:
                path = pathlib.PurePosixPath(value)
                if path.is_absolute() or ".." in path.parts:
                    raise RefreshError("paired KernelSU changed-path evidence is unsafe")
    if not equivalent_rewrite and not item["changed_paths"]:
        raise RefreshError("paired KernelSU forward scope is empty")
    if integration_only:
        if item["base_changed_paths"] or item["base_kernel_changed_paths"]:
            raise RefreshError("integration-only KernelSU base scope changed")
    elif not item["base_changed_paths"]:
        raise RefreshError("paired KernelSU forward scope is empty")
    if (
        item["old"] == item["new"]
        or item["old_integration_merge_base"] != item["old_base"]
        or item["new_integration_merge_base"] != item["new_base"]
        or item["old_official_sync_commit"] != item["old_base"]
        or item["new_official_sync_commit"] != item["new_base"]
    ):
        raise RefreshError("paired KernelSU update ancestry is incoherent")
    if equivalent_rewrite:
        if (
            item["old_tree"] != item["new_tree"]
            or item["old_integrated_kernel_tree"]
            != item["new_integrated_kernel_tree"]
            or item["changed_paths"]
            or item["integrated_kernel_changed_paths"]
        ):
            raise RefreshError("integration-only equivalent-tree content changed")
    elif item["old_tree"] == item["new_tree"]:
        raise RefreshError("paired KernelSU update ancestry is incoherent")
    if integration_only:
        relation_merge_base_key = (
            "rewrite_merge_base" if equivalent_rewrite
            else "integration_forward_merge_base"
        )
        relation_merge_base = item.get(relation_merge_base_key)
        if (
            not HEX40.fullmatch(str(relation_merge_base or ""))
            or (equivalent_rewrite
                and relation_merge_base in {item["old"], item["new"]})
            or (not equivalent_rewrite and relation_merge_base != item["old"])
            or item["old_base"] != item["new_base"]
            or item["old_base_tree"] != item["new_base_tree"]
            or item["old_base_kernel_tree"] != item["new_base_kernel_tree"]
            or item["base_merge_base"] != item["old_base"]
        ):
            raise RefreshError("integration-only KernelSU base identity changed")
    elif (
        item["old_base"] == item["new_base"]
        or item["old_base_tree"] == item["new_base_tree"]
        or item["base_merge_base"] != item["old_base"]
    ):
        raise RefreshError("paired KernelSU update ancestry is incoherent")
    for key in ("forward_commit_count", "reverse_commit_count", "base_forward_commit_count"):
        if not isinstance(item.get(key), int) or isinstance(item[key], bool):
            raise RefreshError("paired KernelSU update ancestry counts are malformed")
    if integration_only:
        if (
            item["forward_commit_count"] <= 0
            or (equivalent_rewrite
                and (item["reverse_commit_count"] <= 0
                     or item["forward_commit_count"]
                     != item["reverse_commit_count"]))
            or (not equivalent_rewrite and item["reverse_commit_count"] != 0)
            or item["base_forward_commit_count"] != 0
        ):
            raise RefreshError("integration-only KernelSU ancestry counts are malformed")
    elif any(item[key] <= 0 for key in (
        "forward_commit_count", "reverse_commit_count", "base_forward_commit_count"
    )):
        raise RefreshError("paired KernelSU update ancestry counts are malformed")
    for side in ("old", "new"):
        commits = item.get(f"{side}_integration_commits")
        subjects = item.get(f"{side}_integration_subjects")
        patch_ids = item.get(f"{side}_integration_patch_ids")
        if (
            not isinstance(commits, list)
            or not commits
            or len(commits) != len(set(commits))
            or any(not HEX40.fullmatch(str(value)) for value in commits)
            or commits[-1] != item[side]
            or item.get(f"{side}_integration_commits_sha256") != sha256_lines(commits)
            or item.get(f"{side}_integration_commit_count") != len(commits)
            or not isinstance(subjects, list)
            or len(subjects) != len(commits)
            or any(not isinstance(value, str) or not value or "\x00" in value for value in subjects)
            or item.get(f"{side}_integration_subjects_sha256") != sha256_lines(subjects)
            or item.get(f"{side}_integration_subject_count") != len(subjects)
            or not isinstance(patch_ids, list)
            or len(patch_ids) != len(commits)
            or any(not HEX40.fullmatch(str(value)) for value in patch_ids)
            or item.get(f"{side}_integration_patch_ids_sha256") != sha256_lines(patch_ids)
            or item.get(f"{side}_integration_patch_id_count") != len(patch_ids)
        ):
            raise RefreshError("paired KernelSU update series evidence is malformed")
    base_commits = item.get("base_forward_commits")
    if (
        not isinstance(base_commits, list)
        or (not integration_only and not base_commits)
        or len(base_commits) != len(set(base_commits))
        or any(not HEX40.fullmatch(str(value)) for value in base_commits)
        or (not integration_only and base_commits[-1] != item["new_base"])
        or item.get("base_forward_commits_sha256") != sha256_lines(base_commits)
        or item["base_forward_commit_count"] != len(base_commits)
        or item.get("new_subject") != item["new_integration_subjects"][-1]
    ):
        raise RefreshError("paired KernelSU update commit inventory is inconsistent")
    if integration_only:
        if equivalent_rewrite:
            rewrite_merge_base = item["rewrite_merge_base"]
            full_series_rewrite = rewrite_merge_base == item["old_base"]
            if (
                len(item["old_integration_commits"])
                != len(item["new_integration_commits"])
                or not integration_rewrite_subjects_allowed(
                    item["old_integration_subjects"],
                    item["new_integration_subjects"],
                    full_series_rewrite=full_series_rewrite,
                )
                or item["old_integration_patch_ids"]
                != item["new_integration_patch_ids"]
                or (not full_series_rewrite
                    and rewrite_merge_base not in item["old_integration_commits"])
                or (not full_series_rewrite
                    and rewrite_merge_base not in item["new_integration_commits"])
            ):
                raise RefreshError(
                    "integration-only equivalent-tree series evidence is malformed"
                )
            if full_series_rewrite:
                if (
                    item["forward_commit_count"]
                    != len(item["new_integration_commits"])
                    or item["reverse_commit_count"]
                    != len(item["old_integration_commits"])
                ):
                    raise RefreshError(
                        "integration-only full-series rewrite evidence is malformed"
                    )
            else:
                old_rewrite_index = item["old_integration_commits"].index(
                    rewrite_merge_base
                )
                new_rewrite_index = item["new_integration_commits"].index(
                    rewrite_merge_base
                )
                if (
                    old_rewrite_index != new_rewrite_index
                    or item["old_integration_commits"][:old_rewrite_index + 1]
                    != item["new_integration_commits"][:new_rewrite_index + 1]
                    or item["forward_commit_count"]
                    != len(item["new_integration_commits"])
                    - new_rewrite_index - 1
                    or item["reverse_commit_count"]
                    != len(item["old_integration_commits"])
                    - old_rewrite_index - 1
                ):
                    raise RefreshError(
                        "integration-only equivalent-tree rewrite evidence is malformed"
                    )
        elif (
            item["new_integration_commits"][: len(item["old_integration_commits"])]
            != item["old_integration_commits"]
            or item["new_integration_subjects"][: len(item["old_integration_subjects"])]
            != item["old_integration_subjects"]
            or item["new_integration_patch_ids"][: len(item["old_integration_patch_ids"])]
            != item["old_integration_patch_ids"]
            or item["forward_commit_count"]
            != len(item["new_integration_commits"])
            - len(item["old_integration_commits"])
            or item["reverse_commit_count"] != 0
        ):
            raise RefreshError("integration-only KernelSU series evidence is malformed")
    elif (
        item["reverse_commit_count"] != len(item["old_integration_commits"])
        or item["forward_commit_count"]
        != len(base_commits) + len(item["new_integration_commits"])
    ):
        raise RefreshError("paired KernelSU update commit inventory is inconsistent")
    comparison = integration_series_comparison(
        item["old_integration_subjects"],
        item["new_integration_subjects"],
        item["old_integration_patch_ids"],
        item["new_integration_patch_ids"],
    )
    if item.get("integration_series_comparison") != comparison:
        raise RefreshError("paired KernelSU update series comparison is inconsistent")
    official_ref = f"refs/heads/{KERNELSU_OFFICIAL_SYNC_FIXED['branch']}"
    if (
        item.get("official_sync_repository") != KERNELSU_OFFICIAL_SYNC_FIXED["repository"]
        or item.get("official_sync_ref") != official_ref
        or item.get("official_sync_remote_head") != official_head
    ):
        raise RefreshError("paired KernelSU official-sync evidence is malformed")
    if (
        item["old_base"] != base_item.get("old")
        or item["new_base"] != base_item.get("new")
        or item["old_base_tree"] != base_item.get("old_tree")
        or item["new_base_tree"] != base_item.get("new_tree")
        or item["base_changed_paths"] != base_item.get("changed_paths")
        or item["base_forward_commit_count"] != base_item.get("forward_commit_count")
        or base_item.get("relation") != (
            "unchanged" if integration_only else "forward"
        )
    ):
        raise RefreshError("paired KernelSU update differs from base component evidence")


def validate_source_transition(
    transition: dict, build_text: str, *, applied: bool, nomount_pair=None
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
        candidate_text, transition, applied=True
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


def validate_plan(
    plan: dict,
    build_text: str,
    *,
    expected_component_pins: str = "old",
    nomount=None,
    workspace=None,
) -> None:
    if expected_component_pins == "new" and nomount is None:
        nomount = plan_nomount_identity(plan)
    validate_source_identity(selected_source_identity(build_text))
    if expected_component_pins not in {"old", "new"}:
        raise RefreshError("refresh plan component pin state is invalid")
    if type(plan.get("schema_version")) is not int or plan["schema_version"] not in (1, 2):
        raise RefreshError("refresh plan schema must be 1 or 2")
    if not HEX40.fullmatch(str(plan.get("base_repository_commit", ""))):
        raise RefreshError("refresh plan base repository commit is malformed")
    expected_keys = {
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
        susfs_patch_contract.validate_plan_identity(plan, workspace if workspace is not None else pathlib.Path(__file__).resolve().parents[1], historical=True)
    except susfs_patch_contract.ContractError as error:
        raise RefreshError(str(error)) from error
    if official_freshness.FIELD in plan:
        expected_keys.add(official_freshness.FIELD)
        try:
            official_freshness.validate_plan(plan)
        except (ValueError, KeyError, TypeError) as error:
            raise RefreshError(str(error)) from error
    if "host_contract" in plan:
        expected_keys.add("host_contract")
        if plan["host_contract"] != current_host_contract(build_text):
            raise RefreshError("refresh plan host contract differs from current build")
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
    historical_policy = {
        **expected_policy,
        "toolchain": RUN_562_HISTORICAL_TOOLCHAIN_POLICY,
    }
    policy_is_valid = plan.get("policy") == expected_policy or (
        plan.get("policy") == historical_policy and is_exact_run_562_plan(plan)
    )
    if "nomount" in plan:
        expected_keys.add("nomount")
        plan_nomount_identity(plan)
    nomount_changed = False
    if plan['schema_version'] == 2:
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
            nomount_pair=(plan["nomount_transition"]["old"] if plan["schema_version"] == 2 else plan_nomount_identity(plan)),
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
    if not isinstance(components, dict) or set(components) != set(COMPONENTS):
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
        elif relation == "equivalent-integrated-kernel-tree":
            expected_item_keys.update(
                {"old_integrated_kernel_tree", "new_integrated_kernel_tree"}
            )
        elif relation in {
            PAIRED_KERNELSU_FORWARD_RELATION,
            INTEGRATION_ONLY_FORWARD_RELATION,
            INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
        }:
            expected_item_keys = {
                "name", "url", "ref", "old", "new", "relation",
                *(INTEGRATION_ONLY_EQUIVALENT_TREE_EVIDENCE_KEYS
                  if relation == INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION
                  else (INTEGRATION_ONLY_EVIDENCE_KEYS
                  if relation == INTEGRATION_ONLY_FORWARD_RELATION
                  else PAIRED_KERNELSU_EVIDENCE_KEYS)),
            }
        elif relation == REVIEWED_KERNELSU_REWRITE["relation"]:
            expected_item_keys = {"name", "url", "ref"} | set(
                REVIEWED_KERNELSU_REWRITE
            )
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
        if relation == REVIEWED_KERNELSU_REWRITE["relation"]:
            reviewed_evidence = {
                key: value for key, value in item.items() if key not in {"name", "url", "ref"}
            }
            if constant != "KERNELSU_COMMIT" or reviewed_evidence != REVIEWED_KERNELSU_REWRITE:
                raise RefreshError(
                    "refresh plan does not contain the exact reviewed KernelSU rewrite"
                )
            continue
        if relation in {
            PAIRED_KERNELSU_FORWARD_RELATION,
            INTEGRATION_ONLY_FORWARD_RELATION,
            INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
        }:
            if constant != "KERNELSU_COMMIT":
                raise RefreshError("paired KernelSU relation is assigned to the wrong component")
            validate_paired_kernelsu_evidence(
                item, components["KERNELSU_BASE_COMMIT"],
                official_head=plan.get(official_freshness.FIELD, {}).get("observed_official_head"),
            )
            continue
        if relation == kernel_patches_freshness.BRIDGE_RELATION:
            if constant != "KERNEL_PATCHES_COMMIT":
                raise RefreshError("kernel_patches bridge assigned to another component")
            try:
                kernel_patches_freshness.validate_bridge_evidence(item, pathlib.Path(__file__).resolve().parents[1], "android12-5.10")
            except kernel_patches_freshness.SemanticFreshnessError as error:
                raise RefreshError(str(error)) from error
            continue
        allowed = {"unchanged", "forward", "equivalent-tree"}
        if constant == "KERNELSU_COMMIT":
            allowed.add("equivalent-integrated-kernel-tree")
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
        else:
            old_kernel = str(item.get("old_integrated_kernel_tree", ""))
            new_kernel = str(item.get("new_integrated_kernel_tree", ""))
            valid_relation_evidence = (
                constant == "KERNELSU_COMMIT"
                and old != new
                and old_tree != new_tree
                and bool(changed_paths)
                and count is None
                and HEX40.fullmatch(old_kernel) is not None
                and old_kernel == new_kernel
            )
        if not valid_relation_evidence:
            raise RefreshError(
                f"refresh plan relation evidence is inconsistent: {constant} {relation}"
            )
    kernelsu_changed = (
        components["KERNELSU_COMMIT"]["old"]
        != components["KERNELSU_COMMIT"]["new"]
        or components["KERNELSU_BASE_COMMIT"]["old"]
        != components["KERNELSU_BASE_COMMIT"]["new"]
    )
    if (
        kernelsu_changed
        and components["KERNELSU_COMMIT"]["relation"]
        not in {
            PAIRED_KERNELSU_FORWARD_RELATION,
            INTEGRATION_ONLY_FORWARD_RELATION,
            INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
            REVIEWED_KERNELSU_REWRITE["relation"],
        }
    ):
        raise RefreshError("changed KernelSU tuple did not pass the paired audit")
    kernelsu = plan.get("kernelsu")
    if not isinstance(kernelsu, dict):
        raise RefreshError("refresh plan KernelSU review is absent")
    expected_version = kernelsu.get("expected_version")
    if not isinstance(expected_version, int) or expected_version < 30000:
        raise RefreshError("refresh plan KernelSU version is invalid")
    if kernelsu.get("merge_base") != components["KERNELSU_BASE_COMMIT"]["new"]:
        raise RefreshError("refresh plan KernelSU merge base is incoherent")
    current_tag = str(kernelsu.get("current_tag", ""))
    version_tag = str(kernelsu.get("version_tag", ""))
    current_tag_object = str(kernelsu.get("current_tag_object", ""))
    current_tag_commit = str(kernelsu.get("current_tag_commit", ""))
    version_tag_commit = str(kernelsu.get("version_tag_commit", ""))
    version_tag_object = str(kernelsu.get("version_tag_object", ""))
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version_tag):
        raise RefreshError("refresh plan KernelSU version tag is malformed")
    if not all(
        HEX40.fullmatch(value)
        for value in (current_tag_object, current_tag_commit, version_tag_commit, version_tag_object)
    ):
        raise RefreshError("refresh plan KernelSU tag identity is malformed")
    if expected_component_pins == "old":
        expected_tag = current_tag
        expected_tag_object = current_tag_object
        expected_tag_commit = current_tag_commit
    else:
        expected_tag = version_tag
        expected_tag_object = version_tag_object
        expected_tag_commit = version_tag_commit
        if one_assignment(build_text, "EXPECTED_KERNELSU_VERSION") != str(expected_version):
            raise RefreshError("refresh plan new KernelSU version no longer matches")
    if one_assignment(build_text, "KERNELSU_TAG") != expected_tag:
        raise RefreshError(
            f"refresh plan {expected_component_pins} KernelSU tag no longer matches"
        )
    if one_assignment(build_text, "KERNELSU_TAG_OBJECT") != expected_tag_object:
        raise RefreshError(
            f"refresh plan {expected_component_pins} KernelSU tag object no longer matches"
        )
    if one_assignment(build_text, "KERNELSU_TAG_COMMIT") != expected_tag_commit:
        raise RefreshError(
            f"refresh plan {expected_component_pins} KernelSU tag commit no longer matches"
        )
    ksu_item = components["KERNELSU_COMMIT"]
    basic_ksu_keys = {
        "merge_base", "current_tag", "current_tag_object", "current_tag_commit",
        "version_tag", "version_tag_object", "version_tag_commit", "expected_version",
    }
    relation_keys = (
        INTEGRATION_ONLY_EQUIVALENT_TREE_EVIDENCE_KEYS
        if ksu_item["relation"] == INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION
        else (INTEGRATION_ONLY_EVIDENCE_KEYS
              if ksu_item["relation"] == INTEGRATION_ONLY_FORWARD_RELATION
              else (PAIRED_KERNELSU_EVIDENCE_KEYS
              if ksu_item["relation"] == PAIRED_KERNELSU_FORWARD_RELATION
              else ()))
    )
    if set(kernelsu) != basic_ksu_keys | set(relation_keys):
        raise RefreshError("refresh plan KernelSU evidence schema is malformed")
    if any(kernelsu.get(key) != ksu_item.get(key) for key in relation_keys):
        raise RefreshError("refresh plan KernelSU evidence is not internally consistent")
    if (
        ksu_item["relation"] == PAIRED_KERNELSU_FORWARD_RELATION
        and expected_component_pins == "old"
    ):
        current_version = int(one_assignment(build_text, "EXPECTED_KERNELSU_VERSION"))
        if (
            expected_version <= current_version
            or expected_version - current_version
            != ksu_item["base_forward_commit_count"]
        ):
            raise RefreshError("paired KernelSU version transition is not strictly forward")
    if (
        ksu_item["relation"] in {
            INTEGRATION_ONLY_FORWARD_RELATION,
            INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
        }
        and expected_component_pins == "old"
    ):
        current_version = int(one_assignment(build_text, "EXPECTED_KERNELSU_VERSION"))
        if (
            expected_version != current_version
            or current_tag != version_tag
            or current_tag_object != version_tag_object
            or current_tag_commit != version_tag_commit
        ):
            raise RefreshError(
                "integration-only KernelSU identity changed with unchanged base"
            )
    calculated_changed = (
        nomount_changed or source_transition is not None
        or any(item["old"] != item["new"] for item in components.values())
        or calibration_required
        or str(expected_version) != one_assignment(build_text, "EXPECTED_KERNELSU_VERSION")
        or current_tag != version_tag
        or current_tag_object != version_tag_object
        or current_tag_commit != version_tag_commit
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
    wild_upstream_contract_path: pathlib.Path | None = None,
    asset_dir: pathlib.Path | None = None,
) -> bool:
    original_build_text = build_path.read_text()
    require_susfs_patch_plan(plan, historical="tools/susfs_patch_contract.py" not in original_build_text)
    build_text = original_build_text
    validator_text = validator_path.read_text()
    validate_plan(plan, build_text)
    if plan["schema_version"] == 2:
        nomount_refresh.reprove_snapshot(plan["nomount_transition"], ls_remote)
    official_freshness.reprove_plan(plan, previous_head=official_freshness.prior_official_head(report_path, approval_path))
    if plan["schema_version"] == 1 and "nomount" in plan and plan_nomount_identity(plan) != nomount_identity():
        raise RefreshError("Android12 reviewed NoMount pair moved before apply")

    if not plan["calibration_required"]:
        validate_calibration_binding(json.loads(approval_path.read_text()), build_text,
                                     calibration_bindings(validator_text))
    changed = bool(plan["changes_detected"])
    current_version = one_assignment(build_text, "EXPECTED_KERNELSU_VERSION")
    target_version = str(plan["kernelsu"]["expected_version"])
    changed = changed or current_version != target_version
    if not changed:
        return False

    writes: dict[pathlib.Path, bytes] = {}
    deletions: tuple[pathlib.Path, ...] = ()
    candidate_nomount = plan_nomount_identity(plan)
    if plan['schema_version'] == 2 and plan['nomount_transition']['old'] != candidate_nomount:
        if asset_dir is None:
            raise RefreshError('NoMount reviewed asset directory is required')
        nomount_refresh.asset_bytes(plan['nomount_transition'], pathlib.Path(asset_dir))
        writes[NOMOUNT_CONTRACT] = (json.dumps(candidate_nomount, indent=2) + '\n').encode()
    if wild_upstream_contract_path is not None:
        if (
            wild_upstream_contract_path.is_symlink()
            or not wild_upstream_contract_path.is_file()
        ):
            raise RefreshError(
                "owned component fixture is not an exact regular file"
            )
        original = wild_upstream_contract_path.read_text()
        updated = retarget_owned_component_contract_text(
            original, original_build_text, plan
        )
        if updated != original:
            writes[wild_upstream_contract_path] = updated.encode()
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

    for constant, item in plan["components"].items():
        build_text = replace_assignment(build_text, constant, item["old"], item["new"])
        if item["old"] != item["new"] and item["old"] in validator_text:
            validator_text = validator_text.replace(item["old"], item["new"])
    build_text = replace_assignment(
        build_text,
        "EXPECTED_KERNELSU_VERSION",
        current_version,
        target_version,
    )
    validator_text = replace_validator_literal(
        validator_text, "EXPECTED_KERNELSU_VERSION", current_version, target_version
    )
    kernelsu = plan["kernelsu"]
    build_text = replace_assignment(
        build_text,
        "KERNELSU_TAG",
        kernelsu["current_tag"],
        kernelsu["version_tag"],
    )
    validator_text = replace_validator_literal(
        validator_text, "KERNELSU_TAG", kernelsu["current_tag"], kernelsu["version_tag"]
    )
    build_text = replace_assignment(
        build_text,
        "KERNELSU_TAG_OBJECT",
        kernelsu["current_tag_object"],
        kernelsu["version_tag_object"],
    )
    validator_text = replace_validator_literal(
        validator_text,
        "KERNELSU_TAG_OBJECT",
        kernelsu["current_tag_object"],
        kernelsu["version_tag_object"],
    )
    build_text = replace_assignment(
        build_text,
        "KERNELSU_TAG_COMMIT",
        kernelsu["current_tag_commit"],
        kernelsu["version_tag_commit"],
    )
    validator_text = replace_validator_literal(
        validator_text,
        "KERNELSU_TAG_COMMIT",
        kernelsu["current_tag_commit"],
        kernelsu["version_tag_commit"],
    )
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
        plan, build_text, expected_component_pins="new", nomount=candidate_nomount
    )

    validator_text = sync_integrity_hashes(build_text, validator_text)
    report_bytes = (json.dumps(plan, indent=2, sort_keys=True) + "\n").encode()
    if plan["calibration_required"]:
        approval = pending_refresh_approval(plan)
    else:
        previous = json.loads(approval_path.read_text())
        approval = {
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
    if official_freshness.FIELD in plan:
        official_freshness.validate_phases(result.get(official_freshness.FIELD), *official_freshness.plan_tuple(plan), recorded=plan[official_freshness.FIELD])
    if result.get("terminal_reason") != "calibration-sentinel" or result.get("publishable") is not False:
        raise RefreshError("calibration terminal state is invalid")
    if result.get("kernel_release") != expected_kernel_release:
        raise RefreshError("calibration kernel release does not match candidate")
    require_susfs_patch_plan(plan, historical="tools/susfs_patch_contract.py" not in build_text)
    if "susfs_patches" in plan and result.get("susfs_patches") != SUSFS_PATCH_IDENTITY:
        raise RefreshError("calibration SUSFS patch identity mismatch")
    if "nomount" in plan and plan_nomount_identity(plan) != result.get("nomount"):
        raise RefreshError("calibration NoMount identity does not match reviewed Android12 plan")
    if result.get("nomount") != nomount_identity():
        raise RefreshError("calibration NoMount source/module identity does not match")
    if plan.get("schema_version") == 2:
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
    kernelsu = result.get("kernelsu")
    toolchain = result.get("toolchain")
    expected_kernelsu = plan.get("kernelsu", {})
    if (
        not isinstance(kernelsu, dict)
        or not isinstance(kernelsu.get("version"), int)
        or kernelsu.get("version") != expected_kernelsu.get("expected_version")
        or kernelsu.get("tag") != expected_kernelsu.get("version_tag")
        or kernelsu.get("tag_object") != expected_kernelsu.get("version_tag_object")
        or kernelsu.get("tag_commit") != expected_kernelsu.get("version_tag_commit")
    ):
        raise RefreshError("calibration KernelSU identity does not match refresh plan")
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
    official_freshness.reprove_calibration(plan, json.loads(result_path.read_text()))
    candidate_parent = plan.get("base_repository_commit")
    if (
        not isinstance(candidate_parent, str)
        or HEX40.fullmatch(candidate_parent) is None
        or candidate_parent == "0" * 40
        or candidate_parent == repository_commit
    ):
        raise RefreshError("refresh plan candidate parent is malformed")
    if not re.fullmatch(r"forgejo-refresh-run-[0-9]+-commit-[0-9a-f]{40}", source):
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


def relation_for(repository: pathlib.Path, old: str, new: str, allow_kernel_equivalence: bool) -> tuple[str, dict]:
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
    if allow_kernel_equivalence:
        old_kernel = git_text(repository, "rev-parse", f"{old}:kernel")
        new_kernel = git_text(repository, "rev-parse", f"{new}:kernel")
        evidence.update({"old_integrated_kernel_tree": old_kernel, "new_integrated_kernel_tree": new_kernel})
        if old_kernel == new_kernel:
            return "equivalent-integrated-kernel-tree", evidence
    raise RefreshError(f"non-forward component rewrite changes consumed content: {old} -> {new}")


def parsed_git_count(value: str, label: str) -> int:
    if re.fullmatch(r"[0-9]+", value) is None:
        raise RefreshError(f"{label} count is malformed")
    return int(value)


def stable_patch_ids(repository: pathlib.Path, commits: list[str]) -> list[str]:
    identities = []
    for commit in commits:
        patch = run(
            [
                "git", f"--git-dir={repository}", "show", "--no-ext-diff",
                "--no-renames", "--full-index", "--binary",
                "--pretty=format:%H", commit,
            ]
        ).stdout
        fields = run(["git", "patch-id", "--stable"], input_bytes=patch).stdout.decode().split()
        if len(fields) != 2 or not HEX40.fullmatch(fields[0]) or fields[1] != commit:
            raise RefreshError(
                f"KernelSU integration patch identity is unverifiable: {commit}"
            )
        identities.append(fields[0])
    return identities


def verify_official_kernelsu_base(repository: pathlib.Path, base: str,
                                  integration: str | None = None, *, previous_head=None) -> dict:
    """Bind the current fork pair to official ancestry and consumed inputs."""
    if integration is None:
        integration = official_freshness.snapshot(official_freshness.FORK, True)["refs"]["refs/heads/dev-susfs"]
    try:
        proof = official_freshness.verify_remote(integration, base, previous_head=previous_head)
    except official_freshness.FreshnessError as error:
        raise RefreshError(str(error)) from error
    return {
        "official_sync_repository": KERNELSU_OFFICIAL_SYNC_FIXED["repository"],
        "official_sync_ref": "refs/heads/dev",
        "official_sync_remote_head": proof["observed_official_head"],
        official_freshness.FIELD: proof,
    }


def paired_forward_kernelsu_relation(
    repository: pathlib.Path,
    old: str,
    new: str,
    old_base: str,
    new_base: str,
) -> tuple[str, dict]:
    if old != new and old_base == new_base:
        return integration_only_forward_kernelsu_relation(
            repository, old, new, old_base
        )
    if (old == new) != (old_base == new_base):
        raise RefreshError("one-sided KernelSU tuple is not a paired update")
    base_merge_base = git_text(repository, "merge-base", old_base, new_base)
    if old_base == new_base or base_merge_base != old_base:
        raise RefreshError("KernelSU base is not a forward update")
    old_integration_merge_base = git_text(repository, "merge-base", old, old_base)
    new_integration_merge_base = git_text(repository, "merge-base", new, new_base)
    if old_integration_merge_base != old_base or new_integration_merge_base != new_base:
        raise RefreshError("KernelSU integration/base ancestry is incoherent")

    old_commits = git_text(repository, "rev-list", "--reverse", f"{old_base}..{old}").splitlines()
    new_commits = git_text(repository, "rev-list", "--reverse", f"{new_base}..{new}").splitlines()
    base_commits = git_text(repository, "rev-list", "--reverse", f"{old_base}..{new_base}").splitlines()
    old_subjects = git_text(repository, "log", "--reverse", "--format=%s", f"{old_base}..{old}").splitlines()
    new_subjects = git_text(repository, "log", "--reverse", "--format=%s", f"{new_base}..{new}").splitlines()
    if not old_commits or not new_commits:
        raise RefreshError("KernelSU integration-only series is empty")
    if (
        old_commits[-1] != old
        or new_commits[-1] != new
        or len(old_subjects) != len(old_commits)
        or len(new_subjects) != len(new_commits)
        or any(not subject or "\x00" in subject for subject in old_subjects + new_subjects)
    ):
        raise RefreshError("KernelSU integration-only series inventory is unverifiable")
    if not base_commits or base_commits[-1] != new_base:
        raise RefreshError("KernelSU base forward commit inventory is incoherent")
    old_patch_ids = stable_patch_ids(repository, old_commits)
    new_patch_ids = stable_patch_ids(repository, new_commits)
    series_comparison = integration_series_comparison(
        old_subjects, new_subjects, old_patch_ids, new_patch_ids
    )

    old_tree = git_text(repository, "rev-parse", f"{old}^{{tree}}")
    new_tree = git_text(repository, "rev-parse", f"{new}^{{tree}}")
    old_kernel = git_text(repository, "rev-parse", f"{old}:kernel")
    new_kernel = git_text(repository, "rev-parse", f"{new}:kernel")
    old_base_tree = git_text(repository, "rev-parse", f"{old_base}^{{tree}}")
    new_base_tree = git_text(repository, "rev-parse", f"{new_base}^{{tree}}")
    old_base_kernel = git_text(repository, "rev-parse", f"{old_base}:kernel")
    new_base_kernel = git_text(repository, "rev-parse", f"{new_base}:kernel")
    changed_paths = git_text(repository, "diff", "--name-status", old, new).splitlines()
    integrated_paths = git_text(repository, "diff", "--name-status", old_kernel, new_kernel).splitlines()
    base_paths = git_text(repository, "diff", "--name-status", old_base, new_base).splitlines()
    base_kernel_paths = git_text(repository, "diff", "--name-status", old_base_kernel, new_base_kernel).splitlines()
    if old_tree == new_tree or old_base_tree == new_base_tree or not changed_paths or not base_paths:
        raise RefreshError("KernelSU paired forward update has unexpected source scope")
    forward_count = parsed_git_count(
        git_text(repository, "rev-list", "--count", f"{old}..{new}"),
        "KernelSU integration forward relation",
    )
    reverse_count = parsed_git_count(
        git_text(repository, "rev-list", "--count", f"{new}..{old}"),
        "KernelSU integration reverse relation",
    )
    if forward_count != len(base_commits) + len(new_commits) or reverse_count != len(old_commits):
        raise RefreshError("KernelSU paired forward relation is unverifiable")
    return PAIRED_KERNELSU_FORWARD_RELATION, {
        "old_tree": old_tree,
        "new_tree": new_tree,
        "new_subject": git_text(repository, "log", "-1", "--format=%s", new),
        "changed_paths": changed_paths,
        "forward_commit_count": forward_count,
        "reverse_commit_count": reverse_count,
        "old_integrated_kernel_tree": old_kernel,
        "new_integrated_kernel_tree": new_kernel,
        "integrated_kernel_changed_paths": integrated_paths,
        "old_base": old_base,
        "new_base": new_base,
        "old_base_tree": old_base_tree,
        "new_base_tree": new_base_tree,
        "old_base_kernel_tree": old_base_kernel,
        "new_base_kernel_tree": new_base_kernel,
        "base_changed_paths": base_paths,
        "base_kernel_changed_paths": base_kernel_paths,
        "old_integration_merge_base": old_integration_merge_base,
        "new_integration_merge_base": new_integration_merge_base,
        "base_merge_base": base_merge_base,
        "old_integration_commits": old_commits,
        "new_integration_commits": new_commits,
        "old_integration_commits_sha256": sha256_lines(old_commits),
        "new_integration_commits_sha256": sha256_lines(new_commits),
        "old_integration_commit_count": len(old_commits),
        "new_integration_commit_count": len(new_commits),
        "base_forward_commits": base_commits,
        "base_forward_commits_sha256": sha256_lines(base_commits),
        "old_integration_subjects": old_subjects,
        "new_integration_subjects": new_subjects,
        "old_integration_subjects_sha256": sha256_lines(old_subjects),
        "new_integration_subjects_sha256": sha256_lines(new_subjects),
        "old_integration_subject_count": len(old_subjects),
        "new_integration_subject_count": len(new_subjects),
        "old_integration_patch_ids": old_patch_ids,
        "new_integration_patch_ids": new_patch_ids,
        "old_integration_patch_ids_sha256": sha256_lines(old_patch_ids),
        "new_integration_patch_ids_sha256": sha256_lines(new_patch_ids),
        "old_integration_patch_id_count": len(old_patch_ids),
        "new_integration_patch_id_count": len(new_patch_ids),
        "integration_series_comparison": series_comparison,
        "base_forward_commit_count": len(base_commits),
        "old_official_sync_commit": old_base,
        "new_official_sync_commit": new_base,
    }


def integration_only_forward_kernelsu_relation(
    repository: pathlib.Path, old: str, new: str, base: str
) -> tuple[str, dict]:
    rewrite_merge_base = git_text(repository, "merge-base", old, new)
    old_integration_merge_base = git_text(repository, "merge-base", old, base)
    new_integration_merge_base = git_text(repository, "merge-base", new, base)
    base_merge_base = git_text(repository, "merge-base", base, base)
    if (
        old_integration_merge_base != base
        or new_integration_merge_base != base
        or base_merge_base != base
    ):
        raise RefreshError("KernelSU integration/base ancestry is incoherent")
    old_commits = git_text(
        repository, "rev-list", "--reverse", f"{base}..{old}"
    ).splitlines()
    new_commits = git_text(
        repository, "rev-list", "--reverse", f"{base}..{new}"
    ).splitlines()
    old_subjects = git_text(
        repository, "log", "--reverse", "--format=%s", f"{base}..{old}"
    ).splitlines()
    new_subjects = git_text(
        repository, "log", "--reverse", "--format=%s", f"{base}..{new}"
    ).splitlines()
    if not old_commits or not new_commits:
        raise RefreshError("KernelSU integration-only series is empty")
    if (
        old_commits[-1] != old
        or new_commits[-1] != new
        or len(old_subjects) != len(old_commits)
        or len(new_subjects) != len(new_commits)
        or any(not subject or "\x00" in subject for subject in old_subjects + new_subjects)
    ):
        raise RefreshError("KernelSU integration-only series inventory is unverifiable")
    old_patch_ids = stable_patch_ids(repository, old_commits)
    new_patch_ids = stable_patch_ids(repository, new_commits)
    old_tree = git_text(repository, "rev-parse", f"{old}^{{tree}}")
    new_tree = git_text(repository, "rev-parse", f"{new}^{{tree}}")
    old_kernel = git_text(repository, "rev-parse", f"{old}:kernel")
    new_kernel = git_text(repository, "rev-parse", f"{new}:kernel")
    base_tree = git_text(repository, "rev-parse", f"{base}^{{tree}}")
    base_kernel = git_text(repository, "rev-parse", f"{base}:kernel")
    changed_paths = git_text(
        repository, "diff", "--name-status", old, new
    ).splitlines()
    integrated_paths = git_text(
        repository, "diff", "--name-status", old_kernel, new_kernel
    ).splitlines()
    forward_count = parsed_git_count(
        git_text(repository, "rev-list", "--count", f"{old}..{new}"),
        "KernelSU integration-only forward relation",
    )
    reverse_count = parsed_git_count(
        git_text(repository, "rev-list", "--count", f"{new}..{old}"),
        "KernelSU integration-only reverse relation",
    )
    equivalent_rewrite = rewrite_merge_base != old
    if equivalent_rewrite:
        full_series_rewrite = rewrite_merge_base == base
        if (
            rewrite_merge_base == new
            or (not full_series_rewrite and rewrite_merge_base not in old_commits)
            or (not full_series_rewrite and rewrite_merge_base not in new_commits)
            or old_tree != new_tree
            or old_kernel != new_kernel
            or changed_paths
            or integrated_paths
            or len(old_commits) != len(new_commits)
            or not integration_rewrite_subjects_allowed(
                old_subjects,
                new_subjects,
                full_series_rewrite=full_series_rewrite,
            )
            or old_patch_ids != new_patch_ids
            or forward_count <= 0
            or reverse_count <= 0
            or forward_count != reverse_count
        ):
            raise RefreshError(
                "KernelSU integration movement is neither strict forward nor an exact equivalent-tree rewrite"
            )
        if full_series_rewrite:
            if forward_count != len(new_commits) or reverse_count != len(old_commits):
                raise RefreshError(
                    "KernelSU full-series equivalent-tree rewrite is unverifiable"
                )
        else:
            old_rewrite_index = old_commits.index(rewrite_merge_base)
            new_rewrite_index = new_commits.index(rewrite_merge_base)
            if (
                old_rewrite_index != new_rewrite_index
                or old_commits[:old_rewrite_index + 1]
                != new_commits[:new_rewrite_index + 1]
                or forward_count != len(new_commits) - new_rewrite_index - 1
                or reverse_count != len(old_commits) - old_rewrite_index - 1
            ):
                raise RefreshError(
                    "KernelSU equivalent-tree rewrite history is unverifiable"
                )
        relation = INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION
        series_comparison = integration_series_comparison(
            old_subjects, new_subjects, old_patch_ids, new_patch_ids
        )
    else:
        if (
            old_tree == new_tree
            or not changed_paths
            or new_commits[: len(old_commits)] != old_commits
            or new_subjects[: len(old_subjects)] != old_subjects
            or new_patch_ids[: len(old_patch_ids)] != old_patch_ids
            or forward_count <= 0
            or reverse_count != 0
            or forward_count != len(new_commits) - len(old_commits)
        ):
            raise RefreshError(
                "KernelSU integration movement is not a strict forward descendant"
            )
        relation = INTEGRATION_ONLY_FORWARD_RELATION
        series_comparison = "different-reviewed-series"
    evidence = {
        "old_tree": old_tree,
        "new_tree": new_tree,
        "new_subject": git_text(repository, "log", "-1", "--format=%s", new),
        "changed_paths": changed_paths,
        "forward_commit_count": forward_count,
        "reverse_commit_count": reverse_count,
        "old_integrated_kernel_tree": old_kernel,
        "new_integrated_kernel_tree": new_kernel,
        "integrated_kernel_changed_paths": integrated_paths,
        "old_base": base,
        "new_base": base,
        "old_base_tree": base_tree,
        "new_base_tree": base_tree,
        "old_base_kernel_tree": base_kernel,
        "new_base_kernel_tree": base_kernel,
        "base_changed_paths": [],
        "base_kernel_changed_paths": [],
        "old_integration_merge_base": old_integration_merge_base,
        "new_integration_merge_base": new_integration_merge_base,
        "base_merge_base": base_merge_base,
        "old_integration_commits": old_commits,
        "new_integration_commits": new_commits,
        "old_integration_commits_sha256": sha256_lines(old_commits),
        "new_integration_commits_sha256": sha256_lines(new_commits),
        "old_integration_commit_count": len(old_commits),
        "new_integration_commit_count": len(new_commits),
        "base_forward_commits": [],
        "base_forward_commits_sha256": sha256_lines([]),
        "old_integration_subjects": old_subjects,
        "new_integration_subjects": new_subjects,
        "old_integration_subjects_sha256": sha256_lines(old_subjects),
        "new_integration_subjects_sha256": sha256_lines(new_subjects),
        "old_integration_subject_count": len(old_subjects),
        "new_integration_subject_count": len(new_subjects),
        "old_integration_patch_ids": old_patch_ids,
        "new_integration_patch_ids": new_patch_ids,
        "old_integration_patch_ids_sha256": sha256_lines(old_patch_ids),
        "new_integration_patch_ids_sha256": sha256_lines(new_patch_ids),
        "old_integration_patch_id_count": len(old_patch_ids),
        "new_integration_patch_id_count": len(new_patch_ids),
        "integration_series_comparison": series_comparison,
        "base_forward_commit_count": 0,
        "old_official_sync_commit": base,
        "new_official_sync_commit": base,
    }
    evidence[
        "rewrite_merge_base" if equivalent_rewrite
        else "integration_forward_merge_base"
    ] = rewrite_merge_base
    return relation, evidence


def calibration_required_for_components(components: dict) -> bool:
    return any(item["old"] != item["new"] for item in components.values())


def ensure_audit_commit(repository: pathlib.Path, url: str, commit: str) -> None:
    try:
        run(["git", f"--git-dir={repository}", "cat-file", "-e", f"{commit}^{{commit}}"])
    except RefreshError:
        run_network(
            ["git", f"--git-dir={repository}", "fetch", "--force", "--no-tags", url, commit],
            label="reviewed KernelSU rewrite commit audit fetch",
        )
    if git_text(repository, "rev-parse", f"{commit}^{{commit}}") != commit:
        raise RefreshError(f"reviewed KernelSU rewrite commit could not be audited: {commit}")


def reviewed_kernelsu_blob_evidence(
    repository: pathlib.Path, old: str, new: str
) -> dict[str, str]:
    transition = REVIEWED_KERNELSU_REWRITE
    if (old, new) != (transition["old"], transition["new"]):
        raise RefreshError(
            "KernelSU blob audit is not for the exact reviewed commits"
        )
    specs = {
        "setup_blob": f"{new}:kernel/setup.sh",
        "kbuild_blob": f"{new}:kernel/Kbuild",
        "kconfig_blob": f"{new}:kernel/Kconfig",
        "old_apk_sign_blob": f"{old}:kernel/manager/apk_sign.c",
        "new_apk_sign_blob": f"{new}:kernel/manager/apk_sign.c",
        "lkm_image_blob": f"{new}:userspace/ksud/src/lkm_image.rs",
        "lkm_bootstrap_blob": f"{new}:userspace/ksud/src/lkm_image_bootstrap.S",
        "lkm_btf_blob": f"{new}:userspace/ksud/src/lkm_image_btf.rs",
    }
    evidence = {
        key: git_text(repository, "rev-parse", spec)
        for key, spec in specs.items()
    }
    expected = {key: transition[key] for key in specs}
    if evidence != expected:
        raise RefreshError(
            "KernelSU blob evidence differs from the exact reviewed commits"
        )
    return evidence


def reviewed_kernelsu_rewrite_relation(
    repository: pathlib.Path,
    url: str,
    old: str,
    new: str,
    old_base: str,
    new_base: str,
) -> tuple[str, dict]:
    transition = REVIEWED_KERNELSU_REWRITE
    if (old, new, old_base, new_base) != (
        transition["old"],
        transition["new"],
        transition["old_base"],
        transition["new_base"],
    ):
        raise RefreshError(
            "non-forward KernelSU rewrite is not the exact reviewed transition"
        )
    for commit in (old, new, old_base, new_base):
        ensure_audit_commit(repository, url, commit)
    blob_evidence = reviewed_kernelsu_blob_evidence(repository, old, new)

    old_subjects = git_text(
        repository, "log", "--reverse", "--format=%s", f"{old_base}..{old}"
    ).splitlines()
    new_subjects = git_text(
        repository, "log", "--reverse", "--format=%s", f"{new_base}..{new}"
    ).splitlines()
    old_commits = git_text(
        repository, "rev-list", "--reverse", f"{old_base}..{old}"
    ).splitlines()
    new_commits = git_text(
        repository, "rev-list", "--reverse", f"{new_base}..{new}"
    ).splitlines()
    base_commits = git_text(
        repository, "rev-list", "--reverse", f"{old_base}..{new_base}"
    ).splitlines()
    changed_paths = git_text(repository, "diff", "--name-status", old, new).splitlines()
    base_changed_paths = git_text(
        repository, "diff", "--name-status", old_base, new_base
    ).splitlines()
    kernel_changed_paths = git_text(
        repository, "diff", "--name-status", f"{old}:kernel", f"{new}:kernel"
    ).splitlines()
    old_apk_text = git_text(repository, "show", f"{old}:kernel/manager/apk_sign.c")
    new_apk_text = git_text(repository, "show", f"{new}:kernel/manager/apk_sign.c")
    lkm_image_text = git_text(repository, "show", f"{new}:userspace/ksud/src/lkm_image.rs")
    lkm_bootstrap_text = git_text(
        repository, "show", f"{new}:userspace/ksud/src/lkm_image_bootstrap.S"
    )

    evidence = {
        "old": old,
        "new": new,
        "old_base": old_base,
        "new_base": new_base,
        "relation": transition["relation"],
        "old_tree": git_text(repository, "rev-parse", f"{old}^{{tree}}"),
        "new_tree": git_text(repository, "rev-parse", f"{new}^{{tree}}"),
        "old_base_tree": git_text(repository, "rev-parse", f"{old_base}^{{tree}}"),
        "new_base_tree": git_text(repository, "rev-parse", f"{new_base}^{{tree}}"),
        "new_subject": git_text(repository, "log", "-1", "--format=%s", new),
        "changed_paths": changed_paths,
        "changed_paths_sha256": sha256_lines(changed_paths),
        "base_changed_paths": base_changed_paths,
        "base_changed_paths_sha256": sha256_lines(base_changed_paths),
        "old_integrated_kernel_tree": git_text(repository, "rev-parse", f"{old}:kernel"),
        "new_integrated_kernel_tree": git_text(repository, "rev-parse", f"{new}:kernel"),
        "integrated_kernel_changed_paths": kernel_changed_paths,
        "integrated_kernel_changed_paths_sha256": sha256_lines(kernel_changed_paths),
        "rewrite_merge_base": git_text(repository, "merge-base", old, new),
        "old_integration_merge_base": git_text(repository, "merge-base", old, old_base),
        "new_integration_merge_base": git_text(repository, "merge-base", new, new_base),
        "base_merge_base": git_text(repository, "merge-base", old_base, new_base),
        "old_integration_commit_count": len(old_commits),
        "new_integration_commit_count": len(new_commits),
        "base_forward_commit_count": len(base_commits),
        "integration_subjects_sha256": sha256_lines(new_subjects),
        "old_integration_commits_sha256": sha256_lines(old_commits),
        "new_integration_commits_sha256": sha256_lines(new_commits),
        "base_forward_commits_sha256": sha256_lines(base_commits),
        **blob_evidence,
        "forward_commit_count": None,
        "semantic_assertions": transition["semantic_assertions"],
    }
    if old_subjects != new_subjects:
        raise RefreshError("reviewed KernelSU integration subjects no longer match")
    for path, key in (
        ("kernel/setup.sh", "setup_blob"),
        ("kernel/Kbuild", "kbuild_blob"),
        ("kernel/Kconfig", "kconfig_blob"),
    ):
        if git_text(repository, "rev-parse", f"{old}:{path}") != evidence[key]:
            raise RefreshError(f"reviewed KernelSU integration behavior changed: {path}")
    if (
        "has_v1_signature_file" not in old_apk_text
        or "has_v1_signature_file" in new_apk_text
        or "v2_signing_blocks != 1" not in new_apk_text
        or "Unexpected v3 signature scheme found!" not in new_apk_text
        or "zip64_locator_magic == 0x07064b50" not in new_apk_text
    ):
        raise RefreshError("reviewed KernelSU signature-verification semantics changed")
    if (
        "find_btf_candidates" not in lkm_image_text
        or "bl ksu_ext_load_module" not in lkm_bootstrap_text
        or any(
            marker in lkm_bootstrap_text
            for marker in (
                "ksu_ext_capable",
                "ksu_ext_modules_disabled",
                "ksu_ext_security_kernel_load_data",
                "ksu_ext_security_kernel_post_load_data",
            )
        )
    ):
        raise RefreshError("reviewed KernelSU LKM-injection semantics changed")
    if evidence != transition:
        raise RefreshError("KernelSU rewrite evidence differs from the exact reviewed transition")
    return transition["relation"], {
        key: value for key, value in evidence.items() if key not in {"old", "new", "relation"}
    }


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
    workspace = build_path.resolve().parent
    ensure_disk_backed(audit_root)
    if audit_root.exists() or audit_root.is_symlink():
        raise RefreshError(f"refresh audit directory already exists: {audit_root}")
    audit_root.mkdir(parents=True, mode=0o700)
    build_text = build_path.read_text()
    patch_identity = susfs_patch_contract.discover(workspace, audit_root / "susfs-patches.git")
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
    old_kernelsu = one_assignment(build_text, "KERNELSU_COMMIT")
    old_kernelsu_base = one_assignment(build_text, "KERNELSU_BASE_COMMIT")
    kernelsu_changed = live["KERNELSU_COMMIT"] != old_kernelsu
    kernelsu_base_changed = live["KERNELSU_BASE_COMMIT"] != old_kernelsu_base
    if not kernelsu_changed and kernelsu_base_changed:
        raise RefreshError("one-sided KernelSU tuple is not a paired update")
    for index, (constant, item) in enumerate(COMPONENTS.items()):
        old = one_assignment(build_text, constant)
        new = live[constant]
        repository = audit_root / f"{index:02d}-{constant.lower()}.git"
        fetch_audit_repository(repository, item["url"], item["ref"], old, new)
        if constant == "KERNEL_PATCHES_COMMIT":
            new = retain_kernel_patches_pin_if_semantically_current(
                repository, item["url"], old, new, workspace
            )
        official_sync_evidence = None
        if constant == "KERNELSU_COMMIT":
            official_sync_evidence = verify_official_kernelsu_base(
                repository, live["KERNELSU_BASE_COMMIT"], new,
                previous_head=official_freshness.prior_official_head(workspace / "reproducibility/latest-component-refresh.json"),
            )
            official_kernel_proof = official_sync_evidence.pop(official_freshness.FIELD)
        if (
            constant == "KERNELSU_COMMIT"
            and (old, new)
            == (REVIEWED_KERNELSU_REWRITE["old"], REVIEWED_KERNELSU_REWRITE["new"])
        ):
            relation, evidence = reviewed_kernelsu_rewrite_relation(
                repository,
                item["url"],
                old,
                new,
                one_assignment(build_text, "KERNELSU_BASE_COMMIT"),
                live["KERNELSU_BASE_COMMIT"],
            )
        elif constant == "KERNELSU_COMMIT" and kernelsu_changed:
            relation, evidence = paired_forward_kernelsu_relation(
                repository,
                old,
                new,
                old_kernelsu_base,
                live["KERNELSU_BASE_COMMIT"],
            )
            evidence.update(official_sync_evidence or {})
        elif constant == "KERNEL_PATCHES_COMMIT" and old != new and not kernel_patches_freshness.forward_relation(repository, old, new):
            relation, evidence = kernel_patches_freshness.bridge_component_relation(repository, old, new, workspace, "android12-5.10")
        else:
            relation, evidence = relation_for(
                repository,
                old,
                new,
                constant == "KERNELSU_COMMIT",
            )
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

    source_inputs = refresh_source_contract.audit(workspace, repositories, plan_components, "android12-5.10", audit_root)
    atomic_write(audit_root / "source-input-contracts.json",
                 (json.dumps(source_inputs, indent=2, sort_keys=True) + "\n").encode())
    application = susfs_patch_contract.verify_applicability(
        patch_identity, workspace, repositories["SUSFS_COMMIT"], plan_components["SUSFS_COMMIT"]["new"])
    atomic_write(audit_root / "susfs-patch-application.json",
                 (json.dumps(application, indent=2, sort_keys=True) + "\n").encode())
    ksu_repo = repositories["KERNELSU_COMMIT"]
    ksu_source = plan_components["KERNELSU_COMMIT"]["new"]
    ksu_base = plan_components["KERNELSU_BASE_COMMIT"]["new"]
    current_tag = one_assignment(build_text, "KERNELSU_TAG")
    current_tag_object = one_assignment(build_text, "KERNELSU_TAG_OBJECT")
    current_tag_commit = one_assignment(build_text, "KERNELSU_TAG_COMMIT")
    run_network(
        [
            "git",
            f"--git-dir={ksu_repo}",
            "fetch",
            "--force",
            COMPONENTS["KERNELSU_COMMIT"]["url"],
            "+refs/tags/*:refs/tags/*",
        ],
        label="KernelSU tag audit fetch",
    )
    version_tag = git_text(ksu_repo, "describe", "--tags", "--abbrev=0", ksu_base)
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version_tag):
        raise RefreshError(f"KernelSU derived version tag is malformed: {version_tag}")
    version_tag_object = git_text(ksu_repo, "rev-parse", f"refs/tags/{version_tag}")
    version_tag_commit = git_text(ksu_repo, "rev-parse", f"refs/tags/{version_tag}^{{commit}}")
    remote_tag_object, remote_tag_commit = remote_tag_identity(
        COMPONENTS["KERNELSU_COMMIT"]["url"], version_tag
    )
    if (version_tag_object, version_tag_commit) != (remote_tag_object, remote_tag_commit):
        raise RefreshError("KernelSU local and live tag identities differ")
    for commit in (ksu_base, version_tag_commit):
        try:
            run(["git", f"--git-dir={ksu_repo}", "cat-file", "-e", f"{commit}^{{commit}}"])
        except RefreshError:
            run_network(
                [
                    "git",
                    f"--git-dir={ksu_repo}",
                    "fetch",
                    "--force",
                    "--no-tags",
                    COMPONENTS["KERNELSU_COMMIT"]["url"],
                    commit,
                ],
                label="KernelSU commit audit fetch",
            )
    merge_base = git_text(ksu_repo, "merge-base", ksu_source, ksu_base)
    if merge_base != ksu_base:
        raise RefreshError(f"KernelSU source/base pair is incoherent: merge base {merge_base}")
    if subprocess.run(
        ["git", f"--git-dir={ksu_repo}", "merge-base", "--is-ancestor", version_tag_commit, ksu_base],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode != 0:
        raise RefreshError("KernelSU version tag is not an ancestor of the version base")
    expected_version = 30000 + int(git_text(ksu_repo, "rev-list", "--count", ksu_base))

    for constant, item in COMPONENTS.items():
        if ls_remote(item["url"], item["ref"]) != live[constant]:
            raise RefreshError(f"live component moved during deterministic review: {constant}")
    official_url = KERNELSU_OFFICIAL_SYNC_FIXED["repository"]
    official_ref = f"refs/heads/{KERNELSU_OFFICIAL_SYNC_FIXED['branch']}"
    if ls_remote(official_url, official_ref) != official_kernel_proof["observed_official_head"]:
        raise RefreshError("KernelSU official dev head moved during deterministic review")
    if remote_tag_identity(COMPONENTS["KERNELSU_COMMIT"]["url"], version_tag) != (
        version_tag_object,
        version_tag_commit,
    ):
        raise RefreshError("KernelSU version tag moved during deterministic review")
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
        or str(expected_version) != one_assignment(build_text, "EXPECTED_KERNELSU_VERSION")
        or current_tag != version_tag
        or current_tag_object != version_tag_object
        or current_tag_commit != version_tag_commit
    )
    kernelsu_evidence = {
        key: plan_components["KERNELSU_COMMIT"][key]
        for key in (
            INTEGRATION_ONLY_EQUIVALENT_TREE_EVIDENCE_KEYS
            if plan_components["KERNELSU_COMMIT"]["relation"]
            == INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION
            else (INTEGRATION_ONLY_EVIDENCE_KEYS
                  if plan_components["KERNELSU_COMMIT"]["relation"]
                  == INTEGRATION_ONLY_FORWARD_RELATION
                  else (PAIRED_KERNELSU_EVIDENCE_KEYS
                  if plan_components["KERNELSU_COMMIT"]["relation"]
                  == PAIRED_KERNELSU_FORWARD_RELATION
                  else ()))
        )
    }
    source_candidate_text = (
        retarget_build_contract(build_text, source_transition)
        if source_transition is not None
        else build_text
    )
    plan = {
        "schema_version": 2,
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
        "susfs_patches": patch_identity,
        official_freshness.FIELD: official_kernel_proof,
        "kernelsu": {
            "merge_base": merge_base,
            "current_tag": current_tag,
            "current_tag_object": current_tag_object,
            "current_tag_commit": current_tag_commit,
            "version_tag": version_tag,
            "version_tag_object": version_tag_object,
            "version_tag_commit": version_tag_commit,
            "expected_version": expected_version,
            **kernelsu_evidence,
        },
        "selected_source": selected_source_identity(source_candidate_text),
        "resolved_manifest": resolved_manifest_identity(source_candidate_text),
        **(
            {"source_transition": source_transition}
            if source_transition is not None
            else {}
        ),
    }
    susfs_patch_contract.assert_live(patch_identity, susfs_patch_contract.remote_head(), workspace)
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
                wild_upstream_contract_path=paths["wild_upstream_test"],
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
            official_freshness.reprove_plan(json.loads(plan_path.read_text()), previous_head=official_freshness.prior_official_head(paths["report"]))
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
