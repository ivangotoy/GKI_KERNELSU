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
ZERO_SHA256 = "0" * 64
BUILD_CONTRACT_RECALIBRATION_REQUEST = "android15-6.6-nomount-restored-v1"
NOMOUNT_CONTRACT = pathlib.Path(__file__).resolve().parents[1] / ".github/config/nomount.json"
def nomount_identity():
    return nomount_contract.load_contract(NOMOUNT_CONTRACT)
SUSFS_PATCH_IDENTITY = susfs_patch_contract.load_contract(pathlib.Path(__file__).resolve().parents[1])
MAX_SOURCE_FORWARD_COMMITS = 512
COMMON_URL = "https://android.googlesource.com/kernel/common.git"
MANIFEST_URL = "https://android.googlesource.com/kernel/manifest.git"
RAM_FS = {"tmpfs", "ramfs", "devtmpfs"}
COMPONENTS = OrderedDict([
    ("kernelsu_next", {"name": "KernelSU-Next integration", "url": "https://github.com/pershoot/KernelSU-Next.git", "ref": "refs/heads/dev-susfs"}),
    ("kernelsu_base", {"name": "KernelSU-Next dev base", "url": "https://github.com/pershoot/KernelSU-Next.git", "ref": "refs/heads/dev"}),
    ("susfs", {"name": "SUSFS", "url": "https://gitlab.com/simonpunk/susfs4ksu.git", "ref": "refs/heads/gki-android15-6.6"}),
    ("kernel_patches", {"name": "WildKernels kernel_patches", "url": "https://github.com/WildKernels/kernel_patches.git", "ref": "refs/heads/main"}),
    ("anykernel3", {"name": "AnyKernel3", "url": "https://github.com/WildKernels/AnyKernel3.git", "ref": "refs/heads/gki-2.0"}),
    ("baseband_guard", {"name": "Baseband-guard", "url": "https://github.com/vc-teahouse/Baseband-guard.git", "ref": "refs/heads/main"}),
    ("droidspaces", {"name": "DroidSpaces", "url": "https://github.com/ravindu644/Droidspaces-OSS.git", "ref": "refs/heads/main"}),
])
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
    "integration_series_comparison",
    "base_forward_commit_count",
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
    "manager_workflow": "build-manager-ci.yml",
    "manager_run_id": 31454435629,
    "manager_url": "https://github.com/KernelSU-Next/KernelSU-Next/actions/runs/31454435629",
}

# One historical Android15 tuple was committed before this exact upstream
# force-push.  This is evidence for that transition, not a rewrite policy: the
# legacy and live identities plus every consumed tree/path/semantic boundary
# must match, and the exception becomes unreachable as soon as the pin moves.
REVIEWED_KERNELSU_REWRITE = {
    "old": "daf1347b3ca1b8bd78d37a9024e6e7de6863534c",
    "new": "1ce76ef55805697fcfa56aa18fb8dacd06b0dafb",
    "old_base": "36874077d8ec513d9e2cc05d7dc884c3aaf1f604",
    "new_base": "234f6e040fcbca18b16d2398e1aa225712ec99ad",
    "old_version": 33235,
    "new_version": 33239,
    "old_tag": "v3.3.0",
    "old_tag_object": "3b18216f71df189ab3d1b1ce0bdb21be1268e771",
    "old_tag_commit": "3b18216f71df189ab3d1b1ce0bdb21be1268e771",
    "new_tag": "v3.3.0",
    "new_tag_object": "3b18216f71df189ab3d1b1ce0bdb21be1268e771",
    "new_tag_commit": "3b18216f71df189ab3d1b1ce0bdb21be1268e771",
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

class RefreshError(RuntimeError): pass


class NonForwardRelationError(RefreshError): pass


def require_susfs_patch_plan(plan, *, historical=False):
    try:
        susfs_patch_contract.validate_plan_identity(plan, pathlib.Path(__file__).resolve().parents[1], historical=historical)
    except susfs_patch_contract.ContractError as error:
        raise RefreshError(str(error)) from error


def pending_calibration_source(data: dict, nomount=None) -> str:
    return (
        f"experimental-{data.get('official_toolchain', {}).get('name')}-"
        f"{data.get('build_profile', {}).get('lto_mode')}lto-"
        f"{data.get('kernel_version')}-lts-head-"
        f"{str(data.get('selected_head_commit', ''))[:7]}-"
        "droidspaces-contract-daily-identity-wild-fifth-0420-"
        f"nomount-config-{data.get('build_profile', {}).get('nomount_requested_value')}-"
        f"{nomount_contract.pending_identity_label(nomount if nomount is not None else nomount_identity())}-susfs-{susfs_patch_contract.identity_digest(SUSFS_PATCH_IDENTITY)}-open-redirect-y-pending"
    )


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


def reviewed_nomount(plan: dict) -> dict:
    """The family review owns its pair even after the other target advances it."""
    if type(plan.get('schema_version')) is not int or plan['schema_version'] not in (1, 2):
        raise RefreshError('Android15 reviewed NoMount plan schema is malformed')
    if plan['schema_version'] == 1:
        return nomount_contract.LEGACY_CONTRACT
    try:
        transition = plan.get('nomount')
        pair = transition['new']
        nomount_refresh.validate_transition(transition, pair, applied=True)
        return pair
    except (KeyError, TypeError, nomount_contract.ContractError) as error:
        raise RefreshError('Android15 reviewed NoMount pair is malformed') from error


def committed_nomount() -> dict:
    path = NOMOUNT_CONTRACT.resolve().parents[2] / 'reproducibility/android15-6.6-component-refresh.json'
    try:
        return reviewed_nomount(json.loads(path.read_text()))
    except (OSError, ValueError) as error:
        raise RefreshError('Android15 reviewed NoMount identity is unavailable') from error


def calibration_state(data: dict, nomount=None, *, current_epoch=None) -> str:
    calibration = data.get("candidate_calibration")
    base_keys = {
        "expected_compiled_config_sha256", "observed_normal_image_sha256", "source"
    }
    if not isinstance(calibration, dict) or set(calibration) not in {
        frozenset(base_keys), frozenset(base_keys | {"recalibration_request"}),
        frozenset(base_keys | {"build_epoch"})
    }:
        raise RefreshError("compiled-config calibration state is malformed")
    expected = str(calibration.get("expected_compiled_config_sha256", ""))
    image = str(calibration.get("observed_normal_image_sha256", ""))
    source = str(calibration.get("source", ""))
    if not HEX64.fullmatch(expected) or not HEX64.fullmatch(image):
        raise RefreshError("compiled-config calibration state hash is malformed")
    frozen_source = re.fullmatch(
        r"forgejo(?:-refresh)?-run-[0-9]+-commit-[0-9a-f]{40}", source
    ) is not None
    epoch = calibration.get("build_epoch")
    if epoch is not None:
        try:
            refresh_source_contract.gki.observed_build_identity(
                data, data["build_identity"]["kernel_release"], epoch, "0" * 40)
        except (ValueError, RuntimeError) as error:
            raise RefreshError("calibration build epoch is malformed") from error
        if expected == ZERO_SHA256 or image == ZERO_SHA256 or not frozen_source:
            raise RefreshError("calibration build epoch requires frozen evidence")
    request = calibration.get("recalibration_request")
    if request is not None:
        if request not in {BUILD_CONTRACT_RECALIBRATION_REQUEST, "android15-6.6-wild-default-identity-v1"}:
            raise RefreshError("build-contract recalibration request is malformed")
        if expected == ZERO_SHA256 or image == ZERO_SHA256 or not frozen_source:
            raise RefreshError("build-contract recalibration request is inconsistent")
        return "stale"
    if expected == ZERO_SHA256 and image == ZERO_SHA256 and source == pending_calibration_source(data, nomount):
        return "pending"
    if nomount is None:
        pair = committed_nomount()
        if pair != nomount_identity():
            if ((expected != ZERO_SHA256 and image != ZERO_SHA256 and frozen_source)
                    or (expected == ZERO_SHA256 and image == ZERO_SHA256
                        and source == pending_calibration_source(data, pair))):
                return "stale"
    if expected != ZERO_SHA256 and image != ZERO_SHA256 and frozen_source:
        if current_epoch is not None and epoch is not None and epoch != current_epoch:
            return "stale"
        return "frozen"
    raise RefreshError("compiled-config calibration state is inconsistent")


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
                                  stderr=subprocess.PIPE, check=True, env=clean_env)
        except subprocess.CalledProcessError as error:
            if attempt == attempts:
                command_text = " ".join(command)
                detail = error.stderr.decode(errors="replace").strip()
                raise RefreshError(
                    f"command failed ({command_text}): {detail}"
                ) from error
            time.sleep(30)
    raise AssertionError("unreachable retry state")



def sha256_bytes(value: bytes) -> str: return hashlib.sha256(value).hexdigest()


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
    try:
        with candidate.open("xb") as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.replace(candidate, path)
    finally:
        candidate.unlink(missing_ok=True)


def transactional_write(updates: dict[pathlib.Path, bytes | None]) -> None:
    """Grouped in-process rollback; deliberately not claimed crash-atomic."""
    originals = {path: path.read_bytes() if path.exists() else None for path in updates}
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
        except Exception as rollback_error:
            raise RefreshError(f"multi-file write failed and rollback also failed: {rollback_error}") from error
        raise


def validate_config(data: dict, nomount=None) -> None:
    if "android_userspace" in data:
        raise RefreshError("generic GKI must not declare android_userspace")
    deps = data.get("dependencies")
    if not isinstance(deps, dict) or set(deps) != set(COMPONENTS):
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
    identity = data.get("kernelsu_identity")
    if not isinstance(identity, dict) or set(identity) != {"version", "tag", "tag_object", "tag_commit"} or not isinstance(identity.get("version"), int):
        raise RefreshError("KernelSU identity is malformed")
    for key in ("tag_object", "tag_commit"):
        if not HEX40.fullmatch(str(identity.get(key, ""))): raise RefreshError(f"KernelSU {key} is malformed")
    if re.fullmatch(r"v\d+\.\d+\.\d+", str(identity.get("tag", ""))) is None:
        raise RefreshError("KernelSU tag is malformed")
    official_sync = data.get("kernelsu_official_sync")
    if (not isinstance(official_sync, dict)
            or set(official_sync) != set(KERNELSU_OFFICIAL_SYNC_FIXED) | {"commit"}
            or any(official_sync.get(key) != value
                   for key, value in KERNELSU_OFFICIAL_SYNC_FIXED.items())):
        raise RefreshError("KernelSU official-sync/manager identity is malformed")
    if (not HEX40.fullmatch(str(official_sync.get("commit", "")))
            or official_sync["commit"] != deps["kernelsu_base"]):
        raise RefreshError("KernelSU official-sync/base identity diverged")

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
    expected_toolchain = {
        "name": "clang-r510928",
        "selection": "manifest-prebuilt",
        "source_repository_commit": "62dc563017359bca29c4a08f5f27d8ecae763462",
        "toolchain_tree": "59e32846f81c481717f686f631936c12b3ce3445",
        "llvm_commit": "477610d4d0d988e69dbc3fae4fe86bff3f07f2b5",
        "clang_sha256": "dc739fc44bb889146bd47732912cad457200af7de7c2fb5a7509b7a9974d6d67",
        "clang_binary_sha256": "76a620d8177fb973af7470a54d3b57f328e8dc1693d6017dab0d1496435fe271",
        "lld_sha256": "27fdf99341929eab1f615a3172169b8dadd117b76a05b0abfa0a21873d1626a0",
        "clang_version": "Android (11368308, +pgo, +bolt, +lto, +mlgo, based on r510928) clang version 18.0.0 (https://android.googlesource.com/toolchain/llvm-project 477610d4d0d988e69dbc3fae4fe86bff3f07f2b5)",
        "lld_version": "LLD 18.0.0 (compatible with GNU linkers)"
    }
    if (toolchain != expected_toolchain
            or data.get("build_profile", {}).get("lto_mode") != "full"):
        raise RefreshError("fixed official Clang 18 Full LTO boundary changed")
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
        "toolchain": "clang-r510928",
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


def validate_plan(plan: dict, data: dict, *, applied: bool = False, nomount=None, workspace=None) -> None:
    validate_config(data, nomount)
    if type(plan.get("schema_version")) is not int or plan["schema_version"] not in (1, 2) or not HEX40.fullmatch(str(plan.get("base_repository_commit", ""))):
        raise RefreshError("refresh plan header is malformed")
    base_plan_keys = {"schema_version", "base_repository_commit", "calibration_required", "changes_detected", "policy", "components",
                      "kernelsu", "selected_source", "resolved_manifest", "official_toolchain"}
    try:
        susfs_patch_contract.validate_plan_identity(plan, workspace if workspace is not None else pathlib.Path(__file__).resolve().parents[1], historical=True)
    except susfs_patch_contract.ContractError as error:
        raise RefreshError(str(error)) from error
    source_transition = plan.get("source_transition")
    recalibration_requested = plan.get("recalibration_requested", False)
    if "recalibration_requested" in plan and recalibration_requested is not True:
        raise RefreshError("build-contract recalibration decision is malformed")
    expected_plan_keys = base_plan_keys | ({"source_transition"} if source_transition is not None else set()) | ({"recalibration_requested"} if recalibration_requested else set())
    if refresh_source_contract.DROIDSPACES_FIELD in plan:
        expected_plan_keys.add(refresh_source_contract.DROIDSPACES_FIELD)
    nomount_changed = False
    if plan["schema_version"] == 2:
        expected_plan_keys.add("nomount")
        try:
            nomount_changed = nomount_refresh.validate_transition(
                plan.get("nomount"), nomount if nomount is not None else nomount_identity(), applied=applied)
        except nomount_contract.ContractError as error:
            raise RefreshError(str(error)) from error
    selected_source_policy = (
        "pinned-live-lts-head-bounded-forward-retarget"
        if source_transition is not None
        else "pinned-live-lts-head-fail-if-branch-advances"
    )
    expected_policy = {"selected_source": selected_source_policy,
                       "toolchain": "immutable-official-clang-r510928-fulllto", "rewrites": "fail-closed"}
    if "susfs_patches" in plan:
        expected_plan_keys.add("susfs_patches")
    if official_freshness.FIELD in plan:
        expected_plan_keys.add(official_freshness.FIELD)
        try:
            official_freshness.validate_plan(plan)
        except (ValueError, KeyError, TypeError) as error:
            raise RefreshError(str(error)) from error
    if set(plan) != expected_plan_keys or plan.get("policy") != expected_policy:
        raise RefreshError("refresh plan schema or policy is malformed")
    parts = plan.get("components")
    if not isinstance(parts, dict) or set(parts) != set(COMPONENTS):
        raise RefreshError("refresh plan component set is incomplete or unexpected")
    try:
        refresh_source_contract.validate_droidspaces_evidence(plan, data['droidspaces_contract'], applied=applied)
    except refresh_source_contract.ContractError as error:
        raise RefreshError(str(error)) from error
    allowed = {"unchanged", "forward", "equivalent-tree"}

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
    for name, item in parts.items():
        special_relations = {kernel_patches_freshness.BRIDGE_RELATION} if name == "kernel_patches" else set()
        if name in {"kernelsu_next", "kernelsu_base"}:
            special_relations.add(official_freshness.REWRITE_RELATION)
        if name == "kernelsu_next":
            special_relations |= {
                "equivalent-integrated-kernel-tree",
                PAIRED_KERNELSU_FORWARD_RELATION,
                INTEGRATION_ONLY_FORWARD_RELATION,
                INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
                REVIEWED_KERNELSU_REWRITE["relation"],
            }
        if not isinstance(item, dict) or item.get("relation") not in (allowed | special_relations):
            raise RefreshError(f"unsafe relation for {name}")
        expected_pin = item.get("new" if applied else "old")
        if expected_pin != data["dependencies"][name] or not HEX40.fullmatch(str(item.get("new", ""))):
            raise RefreshError(f"stale or malformed plan pin for {name}")
        if any(item.get(key) != COMPONENTS[name][key] for key in ("name", "url", "ref")):
            raise RefreshError(f"component metadata changed for {name}")
        relation = item["relation"]
        if relation in allowed:
            expected_item_keys = {"name", "url", "ref", "old", "new", "relation", "old_tree", "new_tree",
                                  "new_subject", "changed_paths", "forward_commit_count", "reverse_commit_count"}
            if name == "kernelsu_next":
                expected_item_keys |= {"old_integrated_kernel_tree", "new_integrated_kernel_tree", "integrated_kernel_changed_paths"}
            if set(item) != expected_item_keys or not isinstance(item.get("new_subject"), str):
                raise RefreshError(f"{name} relation evidence schema is malformed")
            checked_standard_evidence(item, relation, name)
            if name == "kernelsu_next":
                if not all(HEX40.fullmatch(str(item.get(key, ""))) for key in ("old_integrated_kernel_tree", "new_integrated_kernel_tree")):
                    raise RefreshError("KernelSU integrated-kernel tree evidence is malformed")
                checked_paths(item.get("integrated_kernel_changed_paths"), "KernelSU integrated kernel")
        elif relation == kernel_patches_freshness.BRIDGE_RELATION:
            expected = {"name", "url", "ref", "old", "new", "relation", "old_tree", "new_tree", "new_subject",
                        "changed_paths", "forward_commit_count", "reverse_commit_count", "semantic_bridge"}
            if set(item) != expected or item["reverse_commit_count"] is not None:
                raise RefreshError("kernel_patches bridge schema is malformed")
            try:
                kernel_patches_freshness.validate_bridge_evidence(item, pathlib.Path(__file__).resolve().parents[1], "android15-6.6")
            except kernel_patches_freshness.SemanticFreshnessError as error:
                raise RefreshError(str(error)) from error
        elif relation == "equivalent-integrated-kernel-tree":
            expected_item_keys = {"name", "url", "ref", "old", "new", "relation", "old_tree", "new_tree",
                                  "new_subject", "changed_paths", "forward_commit_count", "reverse_commit_count",
                                  "old_integrated_kernel_tree", "new_integrated_kernel_tree",
                                  "integrated_kernel_changed_paths"}
            if set(item) != expected_item_keys or not isinstance(item.get("new_subject"), str):
                raise RefreshError("KernelSU integrated-kernel evidence schema is malformed")
            checked_paths(item.get("changed_paths"), name)
            checked_paths(item.get("integrated_kernel_changed_paths"), "KernelSU integrated kernel")
            if not all(isinstance(item.get(key), int) and not isinstance(item.get(key), bool) and item[key] >= 0
                       for key in ("forward_commit_count", "reverse_commit_count")):
                raise RefreshError("KernelSU integrated-kernel ancestry counts are malformed")
            if not all(HEX40.fullmatch(str(item.get(key, ""))) for key in ("old_tree", "new_tree")):
                raise RefreshError("KernelSU integration tree evidence is malformed")
            if (item.get("old_integrated_kernel_tree") != item.get("new_integrated_kernel_tree")
                    or not HEX40.fullmatch(str(item.get("old_integrated_kernel_tree", "")))
                    or item["integrated_kernel_changed_paths"]):
                raise RefreshError("KernelSU integrated-kernel equivalence is malformed")
        elif relation in {
            PAIRED_KERNELSU_FORWARD_RELATION,
            INTEGRATION_ONLY_FORWARD_RELATION,
            INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
        }:
            integration_only = relation in {
                INTEGRATION_ONLY_FORWARD_RELATION,
                INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
            }
            equivalent_rewrite = (
                relation == INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION
            )
            expected_item_keys = {
                "name", "url", "ref", "old", "new", "relation",
                *(INTEGRATION_ONLY_EQUIVALENT_TREE_EVIDENCE_KEYS
                  if equivalent_rewrite else (INTEGRATION_ONLY_EVIDENCE_KEYS
                  if integration_only else PAIRED_KERNELSU_EVIDENCE_KEYS)),
            }
            if set(item) != expected_item_keys or not isinstance(item.get("new_subject"), str):
                raise RefreshError("paired KernelSU update evidence schema is malformed")
            for label, key in (
                    (name, "changed_paths"),
                    ("KernelSU integrated kernel", "integrated_kernel_changed_paths"),
                    ("KernelSU base", "base_changed_paths"),
                    ("KernelSU base kernel", "base_kernel_changed_paths")):
                checked_paths(item.get(key), label)
                if key == "changed_paths" and not equivalent_rewrite and not item[key]:
                    raise RefreshError(f"{label} forward scope is empty")
            if integration_only:
                if item["base_changed_paths"] or item["base_kernel_changed_paths"]:
                    raise RefreshError("integration-only KernelSU base scope changed")
            elif not item["base_changed_paths"]:
                raise RefreshError("KernelSU base forward scope is empty")
            if not all(HEX40.fullmatch(str(item.get(key, ""))) for key in (
                    "old_tree", "new_tree", "old_integrated_kernel_tree",
                    "new_integrated_kernel_tree", "old_base", "new_base",
                    "old_base_tree", "new_base_tree", "old_base_kernel_tree",
                    "new_base_kernel_tree", "old_integration_merge_base",
                    "new_integration_merge_base", "base_merge_base")):
                raise RefreshError("paired KernelSU update tree/ancestry evidence is malformed")
            if item["old"] == item["new"]:
                raise RefreshError("paired KernelSU update does not change consumed content")
            if equivalent_rewrite:
                if (item["old_tree"] != item["new_tree"]
                        or item["old_integrated_kernel_tree"]
                        != item["new_integrated_kernel_tree"]
                        or item["changed_paths"]
                        or item["integrated_kernel_changed_paths"]):
                    raise RefreshError(
                        "integration-only equivalent-tree content changed"
                    )
            elif item["old_tree"] == item["new_tree"]:
                raise RefreshError("paired KernelSU update does not change consumed content")
            if (item["old_integration_merge_base"] != item["old_base"]
                    or item["new_integration_merge_base"] != item["new_base"]
                    or item["old_official_sync_commit"] != item["old_base"]
                    or item["new_official_sync_commit"] != item["new_base"]):
                raise RefreshError("paired KernelSU update ancestry is incoherent")
            if integration_only:
                relation_merge_base_key = (
                    "rewrite_merge_base" if equivalent_rewrite
                    else "integration_forward_merge_base"
                )
                relation_merge_base = item.get(relation_merge_base_key)
                if (not HEX40.fullmatch(str(relation_merge_base or ""))
                        or (equivalent_rewrite
                            and relation_merge_base in {item["old"], item["new"]})
                        or (not equivalent_rewrite
                            and relation_merge_base != item["old"])
                        or item["old_base"] != item["new_base"]
                        or item["old_base_tree"] != item["new_base_tree"]
                        or item["old_base_kernel_tree"] != item["new_base_kernel_tree"]
                        or item["base_merge_base"] != item["old_base"]):
                    raise RefreshError("integration-only KernelSU base identity changed")
            elif (item["old_base"] == item["new_base"]
                    or item["old_base_tree"] == item["new_base_tree"]
                    or item["base_merge_base"] != item["old_base"]):
                raise RefreshError("paired KernelSU update ancestry is incoherent")
            for key in ("forward_commit_count", "reverse_commit_count", "base_forward_commit_count"):
                if not isinstance(item.get(key), int) or isinstance(item[key], bool):
                    raise RefreshError("paired KernelSU update ancestry counts are malformed")
            if integration_only:
                if (item["forward_commit_count"] <= 0
                        or (equivalent_rewrite
                            and (item["reverse_commit_count"] <= 0
                                 or item["forward_commit_count"]
                                 != item["reverse_commit_count"]))
                        or (not equivalent_rewrite
                            and item["reverse_commit_count"] != 0)
                        or item["base_forward_commit_count"] != 0):
                    raise RefreshError("integration-only KernelSU ancestry counts are malformed")
            elif any(item[key] <= 0 for key in (
                    "forward_commit_count", "reverse_commit_count",
                    "base_forward_commit_count")):
                raise RefreshError("paired KernelSU update ancestry counts are malformed")
            for key in ("old_integration_commits", "new_integration_commits"):
                commits = item.get(key)
                if (not isinstance(commits, list) or not commits
                        or len(commits) != len(set(commits))
                        or any(not HEX40.fullmatch(str(commit)) for commit in commits)):
                    raise RefreshError("paired KernelSU update commit inventory is malformed")
            base_commits = item.get("base_forward_commits")
            if (not isinstance(base_commits, list)
                    or len(base_commits) != len(set(base_commits))
                    or any(not HEX40.fullmatch(str(commit)) for commit in base_commits)
                    or (not integration_only and not base_commits)):
                raise RefreshError("paired KernelSU update commit inventory is malformed")
            old_subjects = item.get("old_integration_subjects")
            new_subjects = item.get("new_integration_subjects")
            old_patch_ids = item.get("old_integration_patch_ids")
            new_patch_ids = item.get("new_integration_patch_ids")
            for side in ("old", "new"):
                commits = item[f"{side}_integration_commits"]
                if (item.get(f"{side}_integration_commits_sha256") != sha256_lines(commits)
                        or item.get(f"{side}_integration_commit_count") != len(commits)
                        or commits[-1] != item[side]):
                    raise RefreshError("paired KernelSU update commit inventory is inconsistent")
            if (not isinstance(old_subjects, list) or not old_subjects
                    or not isinstance(new_subjects, list) or not new_subjects
                    or any(not isinstance(subject, str) or not subject or "\x00" in subject
                           for subject in old_subjects + new_subjects)
                    or len(old_subjects) != len(item["old_integration_commits"])
                    or len(new_subjects) != len(item["new_integration_commits"])
                    or item.get("old_integration_subjects_sha256") != sha256_lines(old_subjects)
                    or item.get("new_integration_subjects_sha256") != sha256_lines(new_subjects)
                    or item.get("old_integration_subject_count") != len(old_subjects)
                    or item.get("new_integration_subject_count") != len(new_subjects)
                    or item.get("new_subject") != new_subjects[-1]
                    or len(item["base_forward_commits"]) != item["base_forward_commit_count"]
                    or item.get("base_forward_commits_sha256") != sha256_lines(
                        item["base_forward_commits"])
                    or (not integration_only
                        and item["base_forward_commits"][-1] != item["new_base"])):
                raise RefreshError("paired KernelSU update series evidence is malformed")
            if integration_only:
                if equivalent_rewrite:
                    rewrite_merge_base = item["rewrite_merge_base"]
                    full_series_rewrite = rewrite_merge_base == item["old_base"]
                    if (len(item["old_integration_commits"])
                            != len(item["new_integration_commits"])
                            or not integration_rewrite_subjects_allowed(
                                old_subjects, new_subjects,
                                full_series_rewrite=full_series_rewrite)
                            or (not full_series_rewrite
                                and rewrite_merge_base not in item["old_integration_commits"])
                            or (not full_series_rewrite
                                and rewrite_merge_base not in item["new_integration_commits"])):
                        raise RefreshError(
                            "integration-only equivalent-tree series evidence is malformed"
                        )
                    if full_series_rewrite:
                        if (item["forward_commit_count"]
                                != len(item["new_integration_commits"])
                                or item["reverse_commit_count"]
                                != len(item["old_integration_commits"])):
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
                        if (old_rewrite_index != new_rewrite_index
                                or item["old_integration_commits"][:old_rewrite_index + 1]
                                != item["new_integration_commits"][:new_rewrite_index + 1]
                                or item["forward_commit_count"]
                                != len(item["new_integration_commits"])
                                - new_rewrite_index - 1
                                or item["reverse_commit_count"]
                                != len(item["old_integration_commits"])
                                - old_rewrite_index - 1):
                            raise RefreshError(
                                "integration-only equivalent-tree rewrite evidence is malformed"
                            )
                elif (item["new_integration_commits"][:len(item["old_integration_commits"])]
                        != item["old_integration_commits"]
                        or item["new_integration_subjects"][:len(old_subjects)] != old_subjects
                        or item["forward_commit_count"] != (
                            len(item["new_integration_commits"])
                            - len(item["old_integration_commits"]))
                        or item["reverse_commit_count"] != 0):
                    raise RefreshError("integration-only KernelSU series evidence is malformed")
            elif (item["reverse_commit_count"] != len(item["old_integration_commits"])
                    or item["forward_commit_count"] != (
                        len(item["base_forward_commits"])
                        + len(item["new_integration_commits"]))):
                raise RefreshError("paired KernelSU update series evidence is malformed")
            if (not isinstance(old_patch_ids, list) or not old_patch_ids
                    or not isinstance(new_patch_ids, list)
                    or any(not HEX40.fullmatch(str(patch_id))
                           for patch_id in old_patch_ids + new_patch_ids)
                    or len(old_patch_ids) != len(item["old_integration_commits"])
                    or len(new_patch_ids) != len(item["new_integration_commits"])
                    or item.get("old_integration_patch_id_count") != len(old_patch_ids)
                    or item.get("new_integration_patch_id_count") != len(new_patch_ids)
                    or item.get("old_integration_patch_ids_sha256") != sha256_lines(old_patch_ids)
                    or item.get("new_integration_patch_ids_sha256") != sha256_lines(new_patch_ids)):
                raise RefreshError("paired KernelSU update patch identities are malformed")
            if (integration_only and not equivalent_rewrite
                    and new_patch_ids[:len(old_patch_ids)] != old_patch_ids):
                raise RefreshError("integration-only KernelSU patch evidence is malformed")
            if equivalent_rewrite and old_patch_ids != new_patch_ids:
                raise RefreshError(
                    "integration-only equivalent-tree patch evidence is malformed"
                )
            expected_comparison = integration_series_comparison(
                old_subjects, new_subjects, old_patch_ids, new_patch_ids
            )
            if item.get("integration_series_comparison") != expected_comparison:
                raise RefreshError("paired KernelSU update series comparison is inconsistent")
            official_ref = f"refs/heads/{KERNELSU_OFFICIAL_SYNC_FIXED['branch']}"
            if (item.get("official_sync_repository") !=
                    KERNELSU_OFFICIAL_SYNC_FIXED["repository"]
                    or item.get("official_sync_ref") != official_ref
                    or item.get("official_sync_remote_head") != plan.get(official_freshness.FIELD, {}).get("observed_official_head", item["new_base"])):
                raise RefreshError("paired KernelSU official-sync evidence is malformed")
            base_item = parts["kernelsu_base"]
            if (item["old_base"] != base_item.get("old")
                    or item["new_base"] != base_item.get("new")
                    or item["old_base_tree"] != base_item.get("old_tree")
                    or item["new_base_tree"] != base_item.get("new_tree")
                    or item["base_changed_paths"] != base_item.get("changed_paths")
                    or item["base_forward_commit_count"] != base_item.get("forward_commit_count")
                    or base_item.get("relation") != (
                        "unchanged" if integration_only else "forward")):
                raise RefreshError("paired KernelSU update differs from base component evidence")
        elif relation == official_freshness.REWRITE_RELATION:
            try:
                official_freshness.validate_plan(plan)
            except (ValueError, KeyError, TypeError) as error:
                raise RefreshError(str(error)) from error
        elif relation == REVIEWED_KERNELSU_REWRITE["relation"]:
            expected_item = {**COMPONENTS[name], **REVIEWED_KERNELSU_REWRITE}
            if item != expected_item:
                raise RefreshError("refresh plan does not contain the exact reviewed KernelSU rewrite")
    kernelsu_changed = (
        parts["kernelsu_next"]["old"] != parts["kernelsu_next"]["new"]
        or parts["kernelsu_base"]["old"] != parts["kernelsu_base"]["new"]
    )
    if (kernelsu_changed
            and parts["kernelsu_next"]["relation"] not in {
                PAIRED_KERNELSU_FORWARD_RELATION,
                INTEGRATION_ONLY_FORWARD_RELATION,
                INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
                REVIEWED_KERNELSU_REWRITE["relation"],
                official_freshness.REWRITE_RELATION,
            }):
        raise RefreshError("changed KernelSU tuple did not pass the paired audit")
    source_candidate = (
        validate_source_transition(source_transition, data, applied=applied)
        if source_transition is not None else data
    )
    expected_source = selected_source_identity(source_candidate)
    if plan.get("selected_source") != expected_source:
        raise RefreshError("plan selected live LTS source is inconsistent")
    if plan.get("resolved_manifest") != source_candidate["resolved_manifest"]:
        raise RefreshError("plan resolved manifest is inconsistent")
    if plan.get("official_toolchain") != data["official_toolchain"]:
        raise RefreshError("plan changed the fixed toolchain")
    ksu = plan.get("kernelsu", {})
    identity = data["kernelsu_identity"]
    if ksu.get("merge_base") != parts["kernelsu_base"]["new"]:
        raise RefreshError("KernelSU source/base pair is incoherent")
    expected_identity = ((ksu.get("expected_version"), ksu.get("version_tag"), ksu.get("version_tag_object"), ksu.get("version_tag_commit"))
                         if applied else
                         (ksu.get("current_version"), ksu.get("current_tag"), ksu.get("current_tag_object"), ksu.get("current_tag_commit")))
    if (identity.get("version"), identity.get("tag"), identity.get("tag_object"), identity.get("tag_commit")) != expected_identity:
        raise RefreshError("KernelSU current identity is stale")
    if not isinstance(ksu.get("expected_version"), int) or ksu["expected_version"] < 30000:
        raise RefreshError("KernelSU derived version is invalid")
    if re.fullmatch(r"v\d+\.\d+\.\d+", str(ksu.get("version_tag", ""))) is None:
        raise RefreshError("KernelSU derived tag is malformed")
    if not all(HEX40.fullmatch(str(ksu.get(k, ""))) for k in ("version_tag_object", "version_tag_commit")):
        raise RefreshError("KernelSU derived tag identity is malformed")
    ksu_item = parts["kernelsu_next"]
    relation_keys = ({
        "equivalent-integrated-kernel-tree": ("old_tree", "new_tree", "changed_paths", "forward_commit_count",
                                               "reverse_commit_count", "new_subject", "old_integrated_kernel_tree",
                                               "new_integrated_kernel_tree", "integrated_kernel_changed_paths"),
        PAIRED_KERNELSU_FORWARD_RELATION: PAIRED_KERNELSU_EVIDENCE_KEYS,
        INTEGRATION_ONLY_FORWARD_RELATION: INTEGRATION_ONLY_EVIDENCE_KEYS,
        INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION:
            INTEGRATION_ONLY_EQUIVALENT_TREE_EVIDENCE_KEYS,
        REVIEWED_KERNELSU_REWRITE["relation"]: tuple(
            key for key in REVIEWED_KERNELSU_REWRITE if key not in {"old", "new", "relation"}),
        official_freshness.REWRITE_RELATION: official_freshness.REWRITE_EVIDENCE_KEYS,
    }.get(ksu_item["relation"], ("old_tree", "new_tree", "changed_paths",
                                  "forward_commit_count", "reverse_commit_count", "new_subject",
                                  "old_integrated_kernel_tree", "new_integrated_kernel_tree",
                                  "integrated_kernel_changed_paths")))
    if ksu_item["relation"] == official_freshness.REWRITE_RELATION and "selected" in ksu_item:
        relation_keys = (*relation_keys, "selected")
    basic_ksu_keys = {"merge_base", "expected_version", "current_version", "current_tag", "current_tag_object", "current_tag_commit",
                      "version_tag", "version_tag_object", "version_tag_commit"}
    if set(ksu) != basic_ksu_keys | set(relation_keys):
        raise RefreshError("KernelSU plan evidence schema is malformed")
    if any(ksu.get(key) != ksu_item.get(key) for key in relation_keys):
        raise RefreshError("KernelSU plan evidence is not internally consistent")
    if ksu_item["relation"] == official_freshness.REWRITE_RELATION:
        if not official_freshness.exact({key: ksu[key] for key in relation_keys},
                                        {key: ksu_item[key] for key in relation_keys}):
            raise RefreshError("authorized KernelSU rewrite evidence types changed")
        authorization = official_freshness.reviewed_rewrite()
        for side, prefix, version_key in (("old", "current", "current_version"),
                                          ("new", "version", "expected_version")):
            actual = {"version": ksu[version_key], "tag": ksu[prefix + "_tag"],
                      "tag_object": ksu[prefix + "_tag_object"], "tag_commit": ksu[prefix + "_tag_commit"]}
            if not official_freshness.exact(actual, authorization[side]["proof"]["identity"]):
                raise RefreshError("authorized KernelSU rewrite identity changed")
    if ksu_item["relation"] == PAIRED_KERNELSU_FORWARD_RELATION:
        if (ksu["expected_version"] <= ksu["current_version"]
                or ksu["expected_version"] - ksu["current_version"]
                != ksu_item["base_forward_commit_count"]):
            raise RefreshError("paired KernelSU version transition is not strictly forward")
    if ksu_item["relation"] in {
            INTEGRATION_ONLY_FORWARD_RELATION,
            INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
    }:
        if ((ksu["expected_version"], ksu["version_tag"],
             ksu["version_tag_object"], ksu["version_tag_commit"])
                != (ksu["current_version"], ksu["current_tag"],
                    ksu["current_tag_object"], ksu["current_tag_commit"])):
            raise RefreshError("integration-only KernelSU identity changed with unchanged base")
    if ksu_item["relation"] == REVIEWED_KERNELSU_REWRITE["relation"]:
        transition = REVIEWED_KERNELSU_REWRITE
        if ((ksu["current_version"], ksu["current_tag"], ksu["current_tag_object"], ksu["current_tag_commit"])
                != (transition["old_version"], transition["old_tag"], transition["old_tag_object"], transition["old_tag_commit"])
                or (ksu["expected_version"], ksu["version_tag"], ksu["version_tag_object"], ksu["version_tag_commit"])
                != (transition["new_version"], transition["new_tag"], transition["new_tag_object"], transition["new_tag_commit"])):
            raise RefreshError("reviewed KernelSU rewrite identity is inconsistent")
    state = calibration_state(data, nomount, current_epoch=(
        None if applied else refresh_source_contract.gki.wild_build_epoch(data)))
    if not applied and recalibration_requested != (state in {"pending", "stale"}):
        raise RefreshError("build-contract recalibration request does not match config state")
    # Run 637's completed plan also requested recalibration (for the preceding
    # build contract). It remains historical evidence while NoMount is stale.
    historical_stale = (
        state == "stale"
        and data["candidate_calibration"]["source"] ==
        "forgejo-refresh-run-637-commit-c478b16a65e33bf250d29f11ea082f9641712495"
        and hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        == "0cce704346af0935811464b7f793ba9ae43d27607cce1383e7e7640a96486a84"
    )
    # Run 690 remains historical evidence only for this exact restoration.
    historical_stale = historical_stale or (
        state == "stale"
        and data["candidate_calibration"].get("recalibration_request")
        == BUILD_CONTRACT_RECALIBRATION_REQUEST
        and data["candidate_calibration"]["source"] ==
        "forgejo-refresh-run-690-commit-b127526930bf683c1115d6fc03f6e29285c22953"
        and hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        == "b7809ab5cb60b64f03114434c06db4a24efda6818e1be9687ad4b69707187fff"
    )
    historical_stale = historical_stale or (
        state == "stale"
        and data["candidate_calibration"].get("recalibration_request") == "android15-6.6-wild-default-identity-v1"
        and data["candidate_calibration"]["source"] == "forgejo-refresh-run-709-commit-5b767a9c58d19c2ddaaad4e6734bc4c83d006c10"
        and hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        == "a2926b50e34645b36494bc4bdfeb2787152f5aad561adf91fef50990f24acad0"
    )
    if applied and recalibration_requested and state not in {"pending", "frozen"} and not historical_stale:
        raise RefreshError("applied build-contract recalibration state is invalid")
    changed = (nomount_changed or recalibration_requested or source_transition is not None or
               any(x["old"] != x["new"] for x in parts.values()) or
               ksu["current_version"] != ksu["expected_version"] or ksu["current_tag"] != ksu["version_tag"] or
               ksu["current_tag_object"] != ksu["version_tag_object"] or ksu["current_tag_commit"] != ksu["version_tag_commit"])
    if plan.get("changes_detected") is not changed: raise RefreshError("change decision is inconsistent")
    required = nomount_changed or state in {"pending", "stale"} or recalibration_requested or source_transition is not None or calibration_required_for_components(parts) or (
        ksu["current_version"] != ksu["expected_version"]
        or ksu["current_tag"] != ksu["version_tag"]
        or ksu["current_tag_object"] != ksu["version_tag_object"]
        or ksu["current_tag_commit"] != ksu["version_tag_commit"]
    )
    if plan.get("calibration_required") is not required:
        raise RefreshError("consumed-content calibration decision is inconsistent")


def committed_component_contract(plan: dict, data: dict, *, nomount=None) -> dict:
    """Return the exact committed component tuple after validating its review evidence."""
    pair = reviewed_nomount(plan) if nomount is None else nomount
    validate_plan(plan, data, applied=True, nomount=pair)
    expected = {
        "dependencies": {name: plan["components"][name]["new"] for name in COMPONENTS},
        "kernelsu_identity": {
            "version": plan["kernelsu"]["expected_version"],
            "tag": plan["kernelsu"]["version_tag"],
            "tag_object": plan["kernelsu"]["version_tag_object"],
            "tag_commit": plan["kernelsu"]["version_tag_commit"],
        },
    }
    actual = {
        "dependencies": data.get("dependencies"),
        "kernelsu_identity": data.get("kernelsu_identity"),
    }
    if actual != expected:
        raise RefreshError("committed component tuple differs from reviewed refresh evidence")
    if (selected_source_identity(data) != plan.get("selected_source")
            or data.get("resolved_manifest") != plan.get("resolved_manifest")):
        raise RefreshError("committed source/manifest differs from reviewed refresh evidence")
    return expected


def audit_context_retirement(prior: dict, old: str, old_base: str,
                             new: str, new_base: str) -> tuple[str, dict]:
    """Reprove the immutable selection before checking its ordinary successor."""
    freshness = official_freshness
    freshness.validate_recorded(prior, old, old_base, prior["identity"])
    context = prior["reviewed_integration"]
    freshness.validate_rewrite_context(context, old, old_base)
    if (old, old_base) == (new, new_base):
        raise RefreshError("persisted KernelSU selected integration evidence changed")
    fork = freshness.snapshot(freshness.FORK, True)
    official = freshness.snapshot(freshness.OFFICIAL, False)
    if fork["refs"]["refs/heads/dev-susfs"] != new:
        raise RefreshError("KernelSU retirement successor changed")
    with tempfile.TemporaryDirectory(prefix="kernelsu-retirement-") as directory:
        fork_repo = pathlib.Path(directory) / "fork.git"
        official_repo = pathlib.Path(directory) / "official.git"
        freshness.fetch(fork_repo, freshness.FORK, fork, True)
        freshness.fetch(official_repo, freshness.OFFICIAL, official, False)
        ensure_audit_commit(fork_repo, freshness.FORK, old)
        freshness.reprove_rewrite(fork_repo, official_repo, context, old, old_base,
                                  freshness.FORK, freshness.OFFICIAL)
        reconstructed = freshness.prove(
            fork_repo, official_repo, old, old_base, prior["observed_official_head"],
            prior.get("observed_fork_dev_head", old_base))
        reconstructed = freshness.historical_proof(reconstructed, prior["schema_version"])
        reconstructed["reviewed_integration"] = context
        if not freshness.exact(reconstructed, prior):
            raise RefreshError("KernelSU retirement predecessor proof changed")
        for repo, previous, head in (
                (fork_repo, prior.get("observed_fork_dev_head", old_base), fork["refs"]["refs/heads/dev"]),
                (official_repo, prior["observed_official_head"], official["refs"]["refs/heads/dev"])):
            if freshness.git(repo, "merge-base", "--all", previous, head) != previous:
                raise RefreshError("KernelSU retirement rewrote the predecessor observation")
        relation, evidence = paired_forward_kernelsu_relation(fork_repo, old, new, old_base, new_base)
        if relation not in {INTEGRATION_ONLY_FORWARD_RELATION, PAIRED_KERNELSU_FORWARD_RELATION}:
            raise RefreshError("KernelSU context retirement requires an ordinary forward transition")
    if (freshness.snapshot(freshness.FORK, True) != fork
            or freshness.snapshot(freshness.OFFICIAL, False) != official):
        raise RefreshError("KernelSU refs moved during context retirement")
    return relation, evidence


def reprove_official_plan(plan: dict, report_path: pathlib.Path, *, applying=False) -> dict:
    context = official_freshness.rewrite_plan_context(plan)
    if context is not None:
        prior = official_freshness.prior_observation(
            report_path, report_path.with_name("android15-6.6-component-refresh-approval.json"))
        if prior is None:
            raise RefreshError("authorized KernelSU rewrite requires its persisted predecessor")
        old = official_freshness.reviewed_rewrite()["old"]["proof"]
        if applying or prior["integration"] == old["integration"]:
            if not official_freshness.exact(prior, context["predecessor"]):
                raise RefreshError("authorized KernelSU persisted predecessor changed")
        else:
            official_freshness.validate_recorded(prior, *official_freshness.plan_tuple(plan))
        previous_head = prior["observed_official_head"]
    else:
        prior = official_freshness.prior_observation(
            report_path, report_path.with_name("android15-6.6-component-refresh-approval.json"))
        if prior is not None and "reviewed_integration" in prior:
            if not official_freshness.exact(prior["reviewed_integration"],
                    plan.get(official_freshness.FIELD, {}).get("reviewed_integration")):
                if "reviewed_integration" in plan.get(official_freshness.FIELD, {}):
                    raise RefreshError("persisted KernelSU selected integration evidence changed")
                item = plan["components"]["kernelsu_next"]
                base = plan["components"]["kernelsu_base"]
                relation, evidence = audit_context_retirement(
                    prior, item["old"], base["old"], item["new"], base["new"])
                if item["relation"] != relation or any(
                        not official_freshness.exact(item.get(key), value)
                        for key, value in evidence.items()):
                    raise RefreshError("KernelSU retirement forward evidence changed")
        previous_head = None if prior is None else prior["observed_official_head"]
    return official_freshness.reprove_plan(plan, previous_head=previous_head)


def apply_plan(config_path: pathlib.Path, report_path: pathlib.Path, plan: dict, *, asset_dir=None) -> bool:
    if plan.get("schema_version") != 2:
        raise RefreshError("new refresh applications require a NoMount-bound plan")
    require_susfs_patch_plan(plan)
    original = json.loads(config_path.read_text())
    validate_plan(plan, original)
    nomount_refresh.reprove_snapshot(plan["nomount"], ls_remote)
    refresh_source_contract.validate_droidspaces_evidence(plan, original['droidspaces_contract'], require=True)
    refresh_source_contract.reprove_droidspaces(plan)
    reprove_official_plan(plan, report_path, applying=True)
    if not plan["changes_detected"] and not plan["calibration_required"]: return False
    updated = json.loads(json.dumps(original))
    for name, item in plan["components"].items(): updated["dependencies"][name] = item["new"]
    ksu = plan["kernelsu"]
    updated["kernelsu_identity"].update(
        version=ksu["expected_version"], tag=ksu["version_tag"],
        tag_object=ksu["version_tag_object"], tag_commit=ksu["version_tag_commit"])
    updated["kernelsu_official_sync"]["commit"] = plan["components"]["kernelsu_base"]["new"]
    updated["droidspaces_contract"]["source_commit"] = plan["components"]["droidspaces"]["new"]
    updated['droidspaces_contract']['document'] = {
        key: plan[refresh_source_contract.DROIDSPACES_FIELD]['new']['document'][key]
        for key in ('path', 'sha256')}
    updated["droidspaces_contract"]["config_groups"] = plan[
        refresh_source_contract.DROIDSPACES_FIELD]["new"]["projection"]["config_groups"]
    writes = {}
    candidate_nomount = nomount_identity()
    if plan["schema_version"] == 2:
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
        updated["candidate_calibration"].pop("recalibration_request", None)
        updated["candidate_calibration"].pop("build_epoch", None)
        updated["candidate_calibration"]["expected_compiled_config_sha256"] = ZERO_SHA256
        updated["candidate_calibration"]["observed_normal_image_sha256"] = ZERO_SHA256
        updated["candidate_calibration"]["source"] = pending_calibration_source(updated, candidate_nomount)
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
        if plan["schema_version"] == 2:
            approval["nomount"] = candidate_nomount
        writes[approval_path] = (json.dumps(approval, indent=2, sort_keys=True) + "\n").encode()
    transactional_write(writes)
    return True


def parse_calibration(path, plan_path, repository_commit, run_id, run_attempt, config, config_sha256):
    result = json.loads(path.read_text()); plan_data = json.loads(plan_path.read_text())
    if result.get("schema_version") != 1 or result.get("kind") != "android15-6.6-calibration": raise RefreshError("calibration kind is invalid")
    if result.get("candidate_repository_commit") != repository_commit or result.get("base_repository_commit") != plan_data.get("base_repository_commit"): raise RefreshError("calibration candidate/base mismatch")
    if result.get("candidate_config_sha256") != config_sha256:
        raise RefreshError("calibration candidate config mismatch")
    if result.get("refresh_plan_sha256") != sha256_bytes(plan_path.read_bytes()): raise RefreshError("calibration plan hash mismatch")
    if str(result.get("forgejo_run_id")) != run_id or str(result.get("forgejo_run_attempt")) != run_attempt: raise RefreshError("calibration run identity mismatch")
    if result.get("freshness") != {"pre_build": "passed", "post_compile": "passed", "pre_package": "passed"}: raise RefreshError("freshness gates failed")
    if official_freshness.FIELD in plan_data:
        official_freshness.validate_phases(result.get(official_freshness.FIELD), *official_freshness.plan_tuple(plan_data), recorded=plan_data[official_freshness.FIELD])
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
    if result.get("susfs_patches") != SUSFS_PATCH_IDENTITY:
        raise RefreshError("calibration SUSFS patch identity mismatch")
    if result.get("nomount_requested_value") != config["build_profile"]["nomount_requested_value"]:
        raise RefreshError("calibration NoMount requested value mismatch")
    if result.get("nomount") != nomount_identity():
        raise RefreshError("calibration NoMount source/module identity mismatch")
    if plan_data.get("schema_version") == 2:
        nomount_refresh.validate_transition(plan_data.get("nomount"), nomount_identity(), applied=True)
        nomount_refresh.reprove_snapshot(plan_data["nomount"], ls_remote)
    ksu, expected = result.get("kernelsu"), plan_data["kernelsu"]
    if ksu != {"version": expected["expected_version"], "tag": expected["version_tag"], "tag_object": expected["version_tag_object"], "tag_commit": expected["version_tag_commit"]}: raise RefreshError("calibration KernelSU identity mismatch")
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
    refresh_source_contract.validate_droidspaces_evidence(plan_data, data['droidspaces_contract'], applied=True, require=True)
    official_freshness.reprove_calibration(plan_data, json.loads(result_path.read_text()))
    if plan_data.get("schema_version") != 2:
        raise RefreshError("new calibrations require a NoMount-bound plan")
    if plan_data.get("schema_version") == 2:
        validate_plan(plan_data, data, applied=True)
        nomount_contract.cached_asset(nomount_identity())
    if calibration_state(data) != "pending": raise RefreshError("candidate is not calibration-pending")
    hashes = parse_calibration(result_path, plan_path, repository_commit, run_id, run_attempt,
                               data, sha256_bytes(config_path.read_bytes()))
    data["candidate_calibration"]["expected_compiled_config_sha256"] = hashes["normalized_config_sha256"]
    data["candidate_calibration"]["observed_normal_image_sha256"] = hashes["normal_image_sha256"]
    data["candidate_calibration"]["source"] = f"forgejo-refresh-run-{run_id}-commit-{repository_commit}"
    data["candidate_calibration"]["build_epoch"] = json.loads(result_path.read_text())["observed_build_identity"]["build_epoch"]
    approval = {"schema_version": 1, "approving_actor": approving_actor, "forgejo_run_id": int(run_id),
                "forgejo_run_attempt": int(run_attempt), "candidate_repository_commit": repository_commit,
                "refresh_plan_sha256": expected_plan_sha256, "calibration_sha256": sha256_bytes(result_path.read_bytes()),
                "selected_source": selected_source_identity(data)}
    if plan_data.get("schema_version") == 2:
        approval["nomount"] = nomount_identity()
    transactional_write({config_path: (json.dumps(data, indent=2) + "\n").encode(),
                         approval_path: (json.dumps(approval, indent=2, sort_keys=True) + "\n").encode()})


def git_text(repository: pathlib.Path, *args: str) -> str:
    return run(["git", f"--git-dir={repository}", *args]).stdout.decode().strip()


def ls_remote(url: str, ref: str) -> str:
    lines = run(["git", "ls-remote", "--refs", url, ref]).stdout.decode().splitlines()
    if len(lines) != 1 or lines[0].split()[1:] != [ref] or not HEX40.fullmatch(lines[0].split()[0]):
        raise RefreshError(f"live ref absent or ambiguous: {url} {ref}")
    return lines[0].split()[0]


def remote_tag_identity(url: str, tag: str) -> tuple[str, str]:
    ref = f"refs/tags/{tag}"
    values = {}
    for line in run(["git", "ls-remote", url, ref, ref + "^{}"] ).stdout.decode().splitlines():
        fields = line.split()
        if len(fields) != 2 or fields[1] not in {ref, ref + "^{}"} or not HEX40.fullmatch(fields[0]):
            raise RefreshError("malformed KernelSU tag response")
        values[fields[1]] = fields[0]
    if ref not in values: raise RefreshError("KernelSU version tag is absent")
    return values[ref], values.get(ref + "^{}", values[ref])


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

def ensure_audit_commit(repository: pathlib.Path, url: str, commit: str) -> None:
    try:
        run(["git", f"--git-dir={repository}", "cat-file", "-e", f"{commit}^{{commit}}"])
    except RefreshError:
        run(["git", f"--git-dir={repository}", "fetch", "--force", "--no-tags", url, commit])
    if git_text(repository, "rev-parse", f"{commit}^{{commit}}") != commit:
        raise RefreshError(f"reviewed KernelSU rewrite commit could not be audited: {commit}")


def reviewed_kernelsu_blob_evidence(repository: pathlib.Path, old: str,
                                     new: str) -> dict[str, str]:
    transition = REVIEWED_KERNELSU_REWRITE
    if (old, new) != (transition["old"], transition["new"]):
        raise RefreshError("KernelSU blob audit is not for the exact reviewed commits")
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
    evidence = {key: git_text(repository, "rev-parse", spec)
                for key, spec in specs.items()}
    expected = {key: transition[key] for key in specs}
    if evidence != expected:
        raise RefreshError("KernelSU blob evidence differs from the exact reviewed commits")
    return evidence


def reviewed_kernelsu_rewrite_relation(repository: pathlib.Path, url: str, old: str,
                                        new: str, old_base: str, new_base: str) -> tuple[str, dict]:
    transition = REVIEWED_KERNELSU_REWRITE
    if (old, new, old_base, new_base) != (
            transition["old"], transition["new"], transition["old_base"], transition["new_base"]):
        raise RefreshError("non-forward KernelSU rewrite is not the exact reviewed transition")
    for commit in (old, new, old_base, new_base):
        ensure_audit_commit(repository, url, commit)
    blob_evidence = reviewed_kernelsu_blob_evidence(repository, old, new)

    old_subjects = git_text(repository, "log", "--reverse", "--format=%s", f"{old_base}..{old}").splitlines()
    new_subjects = git_text(repository, "log", "--reverse", "--format=%s", f"{new_base}..{new}").splitlines()
    old_commits = git_text(repository, "rev-list", "--reverse", f"{old_base}..{old}").splitlines()
    new_commits = git_text(repository, "rev-list", "--reverse", f"{new_base}..{new}").splitlines()
    base_commits = git_text(repository, "rev-list", "--reverse", f"{old_base}..{new_base}").splitlines()
    changed_paths = git_text(repository, "diff", "--name-status", old, new).splitlines()
    base_changed_paths = git_text(repository, "diff", "--name-status", old_base, new_base).splitlines()
    kernel_changed_paths = git_text(repository, "diff", "--name-status", f"{old}:kernel", f"{new}:kernel").splitlines()
    old_apk_text = git_text(repository, "show", f"{old}:kernel/manager/apk_sign.c")
    new_apk_text = git_text(repository, "show", f"{new}:kernel/manager/apk_sign.c")
    lkm_image_text = git_text(repository, "show", f"{new}:userspace/ksud/src/lkm_image.rs")
    lkm_bootstrap_text = git_text(repository, "show", f"{new}:userspace/ksud/src/lkm_image_bootstrap.S")

    evidence = {
        "old": old, "new": new, "old_base": old_base, "new_base": new_base,
        "old_version": transition["old_version"], "new_version": transition["new_version"],
        "old_tag": transition["old_tag"], "old_tag_object": transition["old_tag_object"],
        "old_tag_commit": transition["old_tag_commit"], "new_tag": transition["new_tag"],
        "new_tag_object": transition["new_tag_object"], "new_tag_commit": transition["new_tag_commit"],
        "relation": transition["relation"],
        "old_tree": git_text(repository, "rev-parse", f"{old}^{{tree}}"),
        "new_tree": git_text(repository, "rev-parse", f"{new}^{{tree}}"),
        "old_base_tree": git_text(repository, "rev-parse", f"{old_base}^{{tree}}"),
        "new_base_tree": git_text(repository, "rev-parse", f"{new_base}^{{tree}}"),
        "new_subject": git_text(repository, "log", "-1", "--format=%s", new),
        "changed_paths": changed_paths, "changed_paths_sha256": sha256_lines(changed_paths),
        "base_changed_paths": base_changed_paths, "base_changed_paths_sha256": sha256_lines(base_changed_paths),
        "old_integrated_kernel_tree": git_text(repository, "rev-parse", f"{old}:kernel"),
        "new_integrated_kernel_tree": git_text(repository, "rev-parse", f"{new}:kernel"),
        "integrated_kernel_changed_paths": kernel_changed_paths,
        "integrated_kernel_changed_paths_sha256": sha256_lines(kernel_changed_paths),
        "rewrite_merge_base": git_text(repository, "merge-base", old, new),
        "old_integration_merge_base": git_text(repository, "merge-base", old, old_base),
        "new_integration_merge_base": git_text(repository, "merge-base", new, new_base),
        "base_merge_base": git_text(repository, "merge-base", old_base, new_base),
        "old_integration_commit_count": len(old_commits), "new_integration_commit_count": len(new_commits),
        "base_forward_commit_count": len(base_commits),
        "integration_subjects_sha256": sha256_lines(new_subjects),
        "old_integration_commits_sha256": sha256_lines(old_commits),
        "new_integration_commits_sha256": sha256_lines(new_commits),
        "base_forward_commits_sha256": sha256_lines(base_commits),
        **blob_evidence,
        "forward_commit_count": None, "semantic_assertions": transition["semantic_assertions"],
    }
    if old_subjects != new_subjects:
        raise RefreshError("reviewed KernelSU integration subjects no longer match")
    for path, key in (("kernel/setup.sh", "setup_blob"), ("kernel/Kbuild", "kbuild_blob"),
                      ("kernel/Kconfig", "kconfig_blob")):
        if git_text(repository, "rev-parse", f"{old}:{path}") != evidence[key]:
            raise RefreshError(f"reviewed KernelSU integration behavior changed: {path}")
    if ("has_v1_signature_file" not in old_apk_text or "has_v1_signature_file" in new_apk_text
            or "v2_signing_blocks != 1" not in new_apk_text
            or "Unexpected v3 signature scheme found!" not in new_apk_text
            or "zip64_locator_magic == 0x07064b50" not in new_apk_text):
        raise RefreshError("reviewed KernelSU signature-verification semantics changed")
    if ("find_btf_candidates" not in lkm_image_text or "bl ksu_ext_load_module" not in lkm_bootstrap_text
            or any(marker in lkm_bootstrap_text for marker in (
                "ksu_ext_capable", "ksu_ext_modules_disabled", "ksu_ext_security_kernel_load_data",
                "ksu_ext_security_kernel_post_load_data"))):
        raise RefreshError("reviewed KernelSU LKM-injection semantics changed")
    if evidence != transition:
        raise RefreshError("KernelSU rewrite evidence differs from the exact reviewed transition")
    return transition["relation"], {
        key: value for key, value in evidence.items() if key not in {"old", "new", "relation"}
    }


def validate_reviewed_kernelsu_identity_transition(old: str, new: str, old_base: str, new_base: str,
                                                    old_identity: dict, old_tag_identity: tuple[str, str, str],
                                                    new_identity: tuple[int, str, str, str]) -> None:
    transition = REVIEWED_KERNELSU_REWRITE
    actual = {
        "old": old, "new": new, "old_base": old_base, "new_base": new_base,
        "old_version": old_identity.get("version"), "old_tag": old_identity.get("tag"),
        "old_tag_object": old_identity.get("tag_object"), "old_tag_commit": old_identity.get("tag_commit"),
        "new_version": new_identity[0], "new_tag": new_identity[1],
        "new_tag_object": new_identity[2], "new_tag_commit": new_identity[3],
    }
    expected = {key: transition[key] for key in actual}
    if actual != expected:
        raise RefreshError("KernelSU rewrite is not the exact reviewed Android15 identity transition")
    if old_tag_identity != (transition["old_tag"], transition["old_tag_object"], transition["old_tag_commit"]):
        raise RefreshError("reviewed KernelSU legacy tag identity changed")


def validate_committed_kernelsu_identity(identity: dict, version: int, tag: str,
                                          tag_object: str, tag_commit: str) -> None:
    if (version, tag, tag_object, tag_commit) != (
            identity.get("version"), identity.get("tag"),
            identity.get("tag_object"), identity.get("tag_commit")):
        raise RefreshError("committed KernelSU source/base/tag/version tuple is incoherent")


def parsed_git_count(value: str, label: str) -> int:
    if re.fullmatch(r"[0-9]+", value) is None:
        raise RefreshError(f"{label} count is malformed")
    return int(value)


def derive_kernelsu_version(repository: pathlib.Path, base: str) -> int:
    return 30000 + parsed_git_count(
        git_text(repository, "rev-list", "--count", base), "KernelSU version"
    )


def stable_patch_ids(repository: pathlib.Path, commits: list[str]) -> list[str]:
    """Return one deterministic stable patch-id for every ordered commit."""
    identities = []
    for commit in commits:
        patch = run([
            "git", f"--git-dir={repository}", "show", "--no-ext-diff", "--no-renames",
            "--full-index", "--binary", "--pretty=format:%H", commit,
        ]).stdout
        fields = run(["git", "patch-id", "--stable"], input_bytes=patch).stdout.decode().split()
        if (len(fields) != 2 or not HEX40.fullmatch(fields[0])
                or fields[1] != commit):
            raise RefreshError(f"KernelSU integration patch identity is unverifiable: {commit}")
        identities.append(fields[0])
    return identities


def verify_official_kernelsu_base(repository: pathlib.Path, base: str,
                                  integration: str | None = None, *, previous_head=None, rewrite=None) -> dict:
    """Bind the integration/sync pair to separately observed dev heads."""
    if integration is None:
        integration = official_freshness.snapshot(official_freshness.FORK, True)["refs"]["refs/heads/dev-susfs"]
    try:
        proof = official_freshness.verify_remote(integration, base, previous_head=previous_head,
                                                 **({"rewrite": rewrite} if rewrite is not None else {}))
    except official_freshness.FreshnessError as error:
        raise RefreshError(str(error)) from error
    return {
        "official_sync_repository": KERNELSU_OFFICIAL_SYNC_FIXED["repository"],
        "official_sync_ref": "refs/heads/dev",
        "official_sync_remote_head": proof["observed_official_head"],
        official_freshness.FIELD: proof,
    }


def assert_selected_source_exact(data, workspace):
    ref = data["source_branch_ref"]
    response = run(["git", "ls-remote", "--refs",
                    "https://android.googlesource.com/kernel/common.git", ref]).stdout
    run([sys.executable, str(workspace / "tools/android15_6_6_release_resolver.py"),
         "--expected-branch-ref", ref,
         "--expected-head", data["selected_head_commit"]], input_bytes=response)


def paired_forward_kernelsu_relation(repository: pathlib.Path, old: str, new: str,
                                      old_base: str, new_base: str) -> tuple[str, dict]:
    """Inventory both integration series for an exact paired forward update."""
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
    if (old_integration_merge_base != old_base
            or new_integration_merge_base != new_base):
        raise RefreshError("KernelSU integration/base ancestry is incoherent")

    old_commits = git_text(repository, "rev-list", "--reverse", f"{old_base}..{old}").splitlines()
    new_commits = git_text(repository, "rev-list", "--reverse", f"{new_base}..{new}").splitlines()
    base_commits = git_text(repository, "rev-list", "--reverse", f"{old_base}..{new_base}").splitlines()
    old_subjects = git_text(repository, "log", "--reverse", "--format=%s", f"{old_base}..{old}").splitlines()
    new_subjects = git_text(repository, "log", "--reverse", "--format=%s", f"{new_base}..{new}").splitlines()
    if not old_commits or not new_commits:
        raise RefreshError("KernelSU integration-only series is empty")
    if (old_commits[-1] != old or new_commits[-1] != new
            or len(old_subjects) != len(old_commits)
            or len(new_subjects) != len(new_commits)
            or any(not subject or "\x00" in subject
                   for subject in old_subjects + new_subjects)):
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
    integrated_kernel_changed_paths = git_text(
        repository, "diff", "--name-status", old_kernel, new_kernel
    ).splitlines()
    base_changed_paths = git_text(
        repository, "diff", "--name-status", old_base, new_base
    ).splitlines()
    base_kernel_changed_paths = git_text(
        repository, "diff", "--name-status", old_base_kernel, new_base_kernel
    ).splitlines()
    if (old_tree == new_tree or old_base_tree == new_base_tree
            or not changed_paths or not base_changed_paths):
        raise RefreshError("KernelSU paired forward update has unexpected source scope")

    forward_count = parsed_git_count(
        git_text(repository, "rev-list", "--count", f"{old}..{new}"),
        "KernelSU integration forward relation",
    )
    reverse_count = parsed_git_count(
        git_text(repository, "rev-list", "--count", f"{new}..{old}"),
        "KernelSU integration reverse relation",
    )
    if (forward_count != len(base_commits) + len(new_commits)
            or reverse_count != len(old_commits)):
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
        "integrated_kernel_changed_paths": integrated_kernel_changed_paths,
        "old_base": old_base,
        "new_base": new_base,
        "old_base_tree": old_base_tree,
        "new_base_tree": new_base_tree,
        "old_base_kernel_tree": old_base_kernel,
        "new_base_kernel_tree": new_base_kernel,
        "base_changed_paths": base_changed_paths,
        "base_kernel_changed_paths": base_kernel_changed_paths,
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
    """Audit a strict descendant or exact equivalent rewrite on one fixed base."""
    rewrite_merge_base = git_text(repository, "merge-base", old, new)
    old_integration_merge_base = git_text(repository, "merge-base", old, base)
    new_integration_merge_base = git_text(repository, "merge-base", new, base)
    base_merge_base = git_text(repository, "merge-base", base, base)
    if (old_integration_merge_base != base
            or new_integration_merge_base != base
            or base_merge_base != base):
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
    if (old_commits[-1] != old or new_commits[-1] != new
            or len(old_subjects) != len(old_commits)
            or len(new_subjects) != len(new_commits)
            or any(not subject or "\x00" in subject
                   for subject in old_subjects + new_subjects)):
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
    integrated_kernel_changed_paths = git_text(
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
        if (rewrite_merge_base == new
                or (not full_series_rewrite and rewrite_merge_base not in old_commits)
                or (not full_series_rewrite and rewrite_merge_base not in new_commits)
                or old_tree != new_tree
                or old_kernel != new_kernel
                or changed_paths
                or integrated_kernel_changed_paths
                or len(old_commits) != len(new_commits)
                or not integration_rewrite_subjects_allowed(
                    old_subjects, new_subjects,
                    full_series_rewrite=full_series_rewrite)
                or old_patch_ids != new_patch_ids
                or forward_count <= 0
                or reverse_count <= 0
                or forward_count != reverse_count):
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
            if (old_rewrite_index != new_rewrite_index
                    or old_commits[:old_rewrite_index + 1]
                    != new_commits[:new_rewrite_index + 1]
                    or forward_count != len(new_commits) - new_rewrite_index - 1
                    or reverse_count != len(old_commits) - old_rewrite_index - 1):
                raise RefreshError(
                    "KernelSU equivalent-tree rewrite history is unverifiable"
                )
        relation = INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION
        series_comparison = integration_series_comparison(
            old_subjects, new_subjects, old_patch_ids, new_patch_ids
        )
    else:
        if (old_tree == new_tree
                or not changed_paths
                or new_commits[:len(old_commits)] != old_commits
                or new_subjects[:len(old_subjects)] != old_subjects
                or new_patch_ids[:len(old_patch_ids)] != old_patch_ids
                or forward_count <= 0
                or reverse_count != 0
                or forward_count != len(new_commits) - len(old_commits)):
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
        "integrated_kernel_changed_paths": integrated_kernel_changed_paths,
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


def discover(config_path: pathlib.Path, audit_root: pathlib.Path, output_path: pathlib.Path) -> dict:
    workspace = config_path.resolve().parents[2]
    ensure_disk_backed(audit_root)
    if audit_root.exists() or audit_root.is_symlink(): raise RefreshError("audit directory already exists")
    audit_root.mkdir(parents=True, mode=0o700)
    data = json.loads(config_path.read_text()); validate_config(data)
    nomount = nomount_refresh.discover(workspace, output_path.parent, ls_remote)
    nomount_changed = nomount["old"] != nomount["new"]
    patch_identity = susfs_patch_contract.discover(workspace, audit_root / "susfs-patches.git")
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
    kernelsu_relation_evidence = None
    rewrite_context = None
    for index, (name, meta) in enumerate(COMPONENTS.items()):
        old, new = data["dependencies"][name], live[name]
        repo = audit_root / f"{index:02d}-{name}.git"
        fetch_audit_repository(repo, meta["url"], meta["ref"], old, observed_heads[name])
        if name == "kernel_patches":
            new = retain_kernel_patches_pin_if_semantically_current(
                repo, meta["url"], old, new, workspace)
        official_sync_evidence = None
        if name == "kernelsu_next":
            ensure_audit_commit(repo, meta["url"], observed_heads["kernelsu_base"])
            sync = git_text(repo, "merge-base", "--all", new, observed_heads["kernelsu_base"])
            if not HEX40.fullmatch(sync):
                raise RefreshError("KernelSU integration/fork synchronization point is ambiguous")
            live["kernelsu_base"] = sync
            authorization = official_freshness.reviewed_rewrite()
            if (old, data["dependencies"]["kernelsu_base"], sync) == (
                    authorization["old"]["proof"]["integration"],
                    authorization["old"]["proof"]["sync_commit"], authorization["new"]["proof"]["sync_commit"]):
                rewrite_context = {
                    "family": "android15-6.6", "authorization_sha256": official_freshness.REWRITE_SHA256,
                    "predecessor": official_freshness.prior_observation(
                        workspace / "reproducibility/android15-6.6-component-refresh.json"),
                }
                if new != authorization["new"]["proof"]["integration"]:
                    ensure_audit_commit(repo, meta["url"], authorization["new"]["proof"]["integration"])
                    rewrite_context["selected"] = official_freshness.selected_integration(repo, new)
                authorization = official_freshness.validate_rewrite_context(rewrite_context, new, sync)
            prior = official_freshness.prior_observation(
                workspace / "reproducibility/android15-6.6-component-refresh.json")
            observed_context = rewrite_context or (prior or {}).get("reviewed_integration")
            if (rewrite_context is None and observed_context is not None
                    and (old, data["dependencies"]["kernelsu_base"]) != (new, sync)):
                audit_context_retirement(
                    prior, old, data["dependencies"]["kernelsu_base"], new, sync)
                observed_context = None
            official_sync_evidence = verify_official_kernelsu_base(
                repo, live["kernelsu_base"], new,
                previous_head=official_freshness.prior_official_head(workspace / "reproducibility/android15-6.6-component-refresh.json"),
                **({"rewrite": observed_context} if observed_context is not None else {}),
            )
            official_kernel_proof = official_sync_evidence.pop(official_freshness.FIELD)
            if official_kernel_proof.get("observed_fork_dev_head", sync) != observed_heads["kernelsu_base"]:
                raise RefreshError("KernelSU fork dev head moved during review")
        if name in {"kernelsu_next", "kernelsu_base"} and rewrite_context is not None:
            if name == "kernelsu_next":
                for side in ("old", "new"):
                    for pin in ("integration", "sync_commit"):
                        ensure_audit_commit(repo, meta["url"], authorization[side]["proof"][pin])
                official_freshness.audit_rewrite_pair(repo, authorization)
            component = official_freshness.rewrite_component(authorization, name, rewrite_context)
            relation = component.pop("relation")
            evidence = {key: value for key, value in component.items() if key not in {"old", "new"}}
        elif (name == "kernelsu_next"
                and (old, new) == (REVIEWED_KERNELSU_REWRITE["old"], REVIEWED_KERNELSU_REWRITE["new"])):
            old_base, new_base = data["dependencies"]["kernelsu_base"], live["kernelsu_base"]
            relation, evidence = reviewed_kernelsu_rewrite_relation(
                repo, meta["url"], old, new, old_base, new_base)
        elif (name == "kernelsu_next" and (
                old != new
                or data["dependencies"]["kernelsu_base"] != live["kernelsu_base"])):
            old_base = data["dependencies"]["kernelsu_base"]
            new_base = live["kernelsu_base"]
            for commit in (old_base, new_base):
                ensure_audit_commit(repo, meta["url"], commit)
            relation, evidence = paired_forward_kernelsu_relation(
                repo, old, new, old_base, new_base)
        elif name == "kernel_patches" and old != new and not kernel_patches_freshness.forward_relation(repo, old, new):
            relation, evidence = kernel_patches_freshness.bridge_component_relation(repo, old, new, workspace, "android15-6.6")
            evidence["reverse_commit_count"] = None
        else:
            relation, evidence = relation_for(repo, old, new, name == "kernelsu_next")
        if (name == "kernelsu_next"
                and relation in {
                    PAIRED_KERNELSU_FORWARD_RELATION,
                    INTEGRATION_ONLY_FORWARD_RELATION,
                    INTEGRATION_ONLY_EQUIVALENT_TREE_RELATION,
                }):
            evidence.update(official_sync_evidence or {})
        if name == "kernelsu_next":
            kernelsu_relation_evidence = dict(evidence)
        repositories[name] = repo
        parts[name] = {**meta, "old": old, "new": new, "relation": relation, **evidence}
    repo = repositories["kernelsu_next"]
    run(["git", f"--git-dir={repo}", "fetch", "--force", COMPONENTS["kernelsu_next"]["url"], "+refs/tags/*:refs/tags/*"])
    identity = data["kernelsu_identity"]
    source_inputs = refresh_source_contract.audit(workspace, repositories, parts, "android15-6.6", audit_root)
    atomic_write(audit_root / "source-input-contracts.json",
                 (json.dumps(source_inputs, indent=2, sort_keys=True) + "\n").encode())
    application = susfs_patch_contract.verify_applicability(
        patch_identity, workspace, repositories["susfs"], parts["susfs"]["new"])
    atomic_write(audit_root / "susfs-patch-application.json",
                 (json.dumps(application, indent=2, sort_keys=True) + "\n").encode())
    old_base, old_source = data["dependencies"]["kernelsu_base"], data["dependencies"]["kernelsu_next"]
    old_tag = git_text(repo, "describe", "--tags", "--abbrev=0", old_base)
    old_tag_object = git_text(repo, "rev-parse", f"refs/tags/{old_tag}")
    old_tag_commit = git_text(repo, "rev-parse", f"refs/tags/{old_tag}^{{commit}}")
    if remote_tag_identity(COMPONENTS["kernelsu_next"]["url"], old_tag) != (old_tag_object, old_tag_commit):
        raise RefreshError("committed KernelSU tag moved")
    base = parts["kernelsu_base"]["new"]
    source = parts["kernelsu_next"]["new"]
    tag = git_text(repo, "describe", "--tags", "--abbrev=0", base)
    tag_object, tag_commit = git_text(repo, "rev-parse", f"refs/tags/{tag}"), git_text(repo, "rev-parse", f"refs/tags/{tag}^{{commit}}")
    if remote_tag_identity(COMPONENTS["kernelsu_next"]["url"], tag) != (tag_object, tag_commit): raise RefreshError("KernelSU tag moved")
    merge_base = git_text(repo, "merge-base", source, base)
    if merge_base != base: raise RefreshError("KernelSU integration is not based on dev tip")
    version = derive_kernelsu_version(repo, base)
    if parts["kernelsu_next"]["relation"] == REVIEWED_KERNELSU_REWRITE["relation"]:
        validate_reviewed_kernelsu_identity_transition(
            old_source, source, old_base, base, identity,
            (old_tag, old_tag_object, old_tag_commit), (version, tag, tag_object, tag_commit))
    else:
        old_version = derive_kernelsu_version(repo, old_base)
        validate_committed_kernelsu_identity(
            identity, old_version, old_tag, old_tag_object, old_tag_commit)
    for name, meta in COMPONENTS.items():
        observed = ls_remote(meta["url"], meta["ref"])
        if observed != observed_heads[name]: raise RefreshError(f"ref moved during review: {name}")
    official_ref = f"refs/heads/{KERNELSU_OFFICIAL_SYNC_FIXED['branch']}"
    if ls_remote(KERNELSU_OFFICIAL_SYNC_FIXED["repository"], official_ref) != official_kernel_proof["observed_official_head"]:
        raise RefreshError("KernelSU official dev head moved during review")
    if remote_tag_identity(COMPONENTS["kernelsu_next"]["url"], old_tag) != (
            old_tag_object, old_tag_commit):
        raise RefreshError("committed KernelSU tag moved during review")
    if remote_tag_identity(COMPONENTS["kernelsu_next"]["url"], tag) != (
            tag_object, tag_commit):
        raise RefreshError("KernelSU tag moved during review")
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
               any(x["old"] != x["new"] for x in parts.values()) or version != identity["version"] or
               (tag, tag_object, tag_commit) != (identity["tag"], identity["tag_object"], identity["tag_commit"]))
    head = run(["git", "-C", str(workspace), "rev-parse", "HEAD"]).stdout.decode().strip()
    calibration_required = nomount_changed or calibration in {"pending", "stale"} or source_transition is not None or calibration_required_for_components(parts) or (
        version != identity["version"] or
        (tag, tag_object, tag_commit) != (identity["tag"], identity["tag_object"], identity["tag_commit"])
    )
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
    plan = {"schema_version": 2, "base_repository_commit": head, "nomount": nomount,
            "calibration_required": calibration_required, "changes_detected": changed,
            "policy": {"selected_source": (
                           "pinned-live-lts-head-bounded-forward-retarget"
                           if source_transition is not None
                           else "pinned-live-lts-head-fail-if-branch-advances"),
                       "toolchain": "immutable-official-clang-r510928-fulllto", "rewrites": "fail-closed"},
            "components": parts,
            refresh_source_contract.DROIDSPACES_FIELD: source_inputs[refresh_source_contract.DROIDSPACES_FIELD],
            "susfs_patches": patch_identity,
            official_freshness.FIELD: official_kernel_proof,
            "kernelsu": {"merge_base": merge_base, "expected_version": version, "current_version": identity["version"],
                          "current_tag": identity["tag"], "current_tag_object": identity["tag_object"], "current_tag_commit": identity["tag_commit"],
                          "version_tag": tag, "version_tag_object": tag_object, "version_tag_commit": tag_commit,
                          **(kernelsu_relation_evidence or {})},
            "selected_source": selected_source_identity(source_candidate),
            "resolved_manifest": source_candidate["resolved_manifest"], "official_toolchain": data["official_toolchain"],
            **({"recalibration_requested": True} if recalibration_requested else {}),
            **({"source_transition": source_transition} if source_transition is not None else {})}
    susfs_patch_contract.assert_live(patch_identity, susfs_patch_contract.remote_head(), workspace)
    nomount_refresh.assert_transition_live(nomount, ls_remote)
    validate_plan(plan, data, workspace=workspace)
    atomic_write(output_path, (json.dumps(plan, indent=2, sort_keys=True) + "\n").encode()); return plan


def relation_for(repository, old, new, allow_kernel_equivalence):
    old_kernel = new_kernel = None
    old_tree = git_text(repository, "rev-parse", f"{old}^{{tree}}")
    new_tree = git_text(repository, "rev-parse", f"{new}^{{tree}}")
    evidence = {"old_tree": old_tree, "new_tree": new_tree,
                "new_subject": git_text(repository, "log", "-1", "--format=%s", new),
                "changed_paths": git_text(repository, "diff", "--name-status", old, new).splitlines()}
    if allow_kernel_equivalence:
        old_kernel, new_kernel = git_text(repository, "rev-parse", f"{old}:kernel"), git_text(repository, "rev-parse", f"{new}:kernel")
        evidence.update(old_integrated_kernel_tree=old_kernel, new_integrated_kernel_tree=new_kernel,
                        integrated_kernel_changed_paths=git_text(repository, "diff", "--name-status", old_kernel, new_kernel).splitlines())
    if old == new:
        evidence.update(forward_commit_count=0, reverse_commit_count=0); return "unchanged", evidence
    forward_count = int(git_text(repository, "rev-list", "--count", f"{old}..{new}"))
    reverse_count = int(git_text(repository, "rev-list", "--count", f"{new}..{old}"))
    evidence.update(forward_commit_count=forward_count, reverse_commit_count=reverse_count)
    if old_tree == new_tree: return "equivalent-tree", evidence
    ancestor = subprocess.run(["git", f"--git-dir={repository}", "merge-base", "--is-ancestor", old, new], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    if ancestor == 0:
        return "forward", evidence
    if allow_kernel_equivalence:
        if isinstance(old_kernel, str) and old_kernel == new_kernel:
            return "equivalent-integrated-kernel-tree", evidence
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


def main() -> int:
    parser = argparse.ArgumentParser(); parser.add_argument("--root", type=pathlib.Path, default=pathlib.Path.cwd())
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("discover"); d.add_argument("--audit-dir", type=pathlib.Path, required=True); d.add_argument("--output", type=pathlib.Path, required=True)
    a = sub.add_parser("apply"); a.add_argument("--plan", type=pathlib.Path, required=True); a.add_argument("--expected-plan-sha256", required=True)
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
            if plan_data.get("schema_version") != 2:
                raise RefreshError("new refresh applications require a NoMount-bound plan")
            print("changed" if apply_plan(cfg, root / "reproducibility/android15-6.6-component-refresh.json", plan_data, asset_dir=args.plan.parent) else "unchanged")
        elif args.command == "calibration-state":
            data = json.loads(cfg.read_text())
            print(calibration_state(data, current_epoch=(args.build_epoch if args.build_epoch is not None
                  else refresh_source_contract.gki.wild_build_epoch(data))))
        elif args.command == "validate-plan":
            validate_plan(json.loads(args.plan.read_text()), json.loads(cfg.read_text()), applied=True)
            reprove_official_plan(json.loads(args.plan.read_text()), root / "reproducibility/android15-6.6-component-refresh.json")
            print("valid")
        elif args.command == "freeze":
            freeze_calibration(cfg, args.result, args.plan, root / "reproducibility/android15-6.6-component-refresh-approval.json", head, os.environ["GITHUB_RUN_ID"], os.environ.get("GITHUB_RUN_ATTEMPT", "1"), args.approving_actor, args.expected_plan_sha256)
        else:
            response = json.loads(args.runs.read_text()); match = correlate_child_run(response["workflow_runs"], before_run_id=args.before_run_id, final_sha=args.final_sha, ready_branch=args.ready_branch, parent_run_id=args.parent_run_id, plan_sha256=args.plan_sha256, refresh_changed=args.refresh_changed, calibration_performed=args.calibration_performed)
            if match: print(match["id"])
    except (OSError, KeyError, ValueError, json.JSONDecodeError, RefreshError, nomount_contract.ContractError, susfs_patch_contract.ContractError, refresh_source_contract.ContractError, kernel_patches_freshness.SemanticFreshnessError) as error:
        print(f"ERROR: {error}", file=sys.stderr); return 1
    return 0


if __name__ == "__main__": raise SystemExit(main())
