#!/usr/bin/env python3
"""Validate and expose the canonical generic Android GKI 6.6 contract."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import pathlib
import re

WILD_FEATURE_REFERENCE_COMMIT = "785114abfa66dd8a86aa01a3f61a5942f238f3d7"
WILD_UPDATES_THROUGH_COMMIT = "a5e6daaed1100a0802585e7771ed608a57b1b8b9"
WILD_UPDATES_THROUGH_DATE = "2026-09-01"
BUILD_CONTRACT_RECALIBRATION_REQUEST = "wildkernels-a5e6daa-build-contract-v1"
ZERO_SHA256 = "0" * 64
REFRESH_PLAN = pathlib.Path(__file__).resolve().parents[1] / "reproducibility/android15-6.6-component-refresh.json"
GROUP_ORDER = (
    "gki_required",
    "gki_optional_recommended",
)
EXPECTED_GROUPS = {
    "gki_required": sorted({
        "CONFIG_SYSVIPC", "CONFIG_POSIX_MQUEUE", "CONFIG_IPC_NS", "CONFIG_PID_NS",
        "CONFIG_DEVTMPFS", "CONFIG_NETFILTER_XT_MATCH_ADDRTYPE",
    }),
    "gki_optional_recommended": sorted({
        "CONFIG_USER_NS",
        "CONFIG_IP_NF_TARGET_REJECT", "CONFIG_NETFILTER_XT_TARGET_LOG",
        "CONFIG_NETFILTER_XT_MATCH_RECENT", "CONFIG_IP_SET", "CONFIG_IP_SET_HASH_IP",
        "CONFIG_IP_SET_HASH_NET", "CONFIG_NETFILTER_XT_SET", "CONFIG_TMPFS_POSIX_ACL",
        "CONFIG_TMPFS_XATTR",
    }),
}
EXPECTED_SYMBOL_MAPPINGS = {
    "CONFIG_NETFILTER_XT_TARGET_REJECT": "CONFIG_IP_NF_TARGET_REJECT",
}
EXPECTED_SOURCE_CAPABILITIES = {
    "devpts_newinstance": {
        "path": "fs/devpts/inode.c",
        "required_unique_markers": {
            "filesystem_mount_hook": ".mount\t\t= devpts_mount,",
            "mount_option_handler": "case Opt_newinstance:",
            "mount_option_token": '{Opt_newinstance, "newinstance"},',
            "private_instance_mount": "return mount_nodev(fs_type, flags, data, devpts_fill_super);",
            "private_instance_semantics": "Mount a new (private) instance of devpts.  PTYs created in this",
        },
    },
}
EXPECTED_DOCUMENT = {
    "path": "Documentation/Kernel-Configuration.md",
    "sha256": "a0db7094260c9aad177544cb64002ce4df065a9c4c8f007705578a1a3e27838d",
}
EXPECTED_PATCH = {
    "path": "Documentation/resources/kernel-patches/GKI/below-kernel-6.12/001.GKI-below-6.12-fix_sysvipc_kabi_6_7_8.patch",
    "sha256": "47fc945b2d73d9737d56c0f1c3a74cda0a95c30f9dc1b1abe546fa48940c4460",
    "kernel_series": "below-6.12",
    "kmi_generations": [6, 7, 8],
}
EXPECTED_POLICY = {
    "requested_value": "y",
    "all_requests_built_in": True,
    "ordinary_abi_compare_bypass": False,
    "promotion_requires": "external boot/vendor-module and droidspaces-check validation",
    "build_evidence_claims_runtime_validation": False,
}
EXPECTED_TOOLCHAIN = {
    "name": "zyc-clang-18.0.0git-20240124",
    "selection": "frozen-overlay-at-common-clang-r510928-path",
    "source_repository_commit": "c6c5bc40dbcf6ecd98a0dc530aa774035e37b40b",
    "llvm_commit": "3dea0aa8f4607888d0c32cd7a691d8090b1b73c7",
    "asset_sha256": "e81dce66254ec21b8d7fbbaea7d323a056f6ddee2790d629a22a819acad93e63",
    "clang_sha256": "b5503efa7d5a738eb95af3a60bfd59b580eb1a5324d721f8e064c40d11783697",
    "lld_sha256": "744f3e46fe02a0ff882d9a69f1b20d67ee2d217df38070f018dd7b7c9d23d0b2",
    "clang_version": "ZyC clang version 18.0.0git (https://github.com/llvm/llvm-project 3dea0aa8f4607888d0c32cd7a691d8090b1b73c7)",
    "lld_version": "LLD 18.0.0 (compatible with GNU linkers)",
}
EXPECTED_WILD_RELEASE_REFERENCE = {
    "release": "r5",
    "name": "6.6.102-android15-2025-10-AnyKernel3.zip",
    "sha256": "b1e1022f5ededf9ebb30cd8c8f2abb92c8ce264838908aad636ee5c6d1e7ad7c",
    "compiled_config_sha256": "c66e539ca877fcbcacb5023fde636f2b09b9284b82d5cf7d6a0db522f02a4024",
}
EXPECTED_KERNELSU_OFFICIAL_SYNC_FIXED = {
    "repository": "https://github.com/KernelSU-Next/KernelSU-Next.git",
    "branch": "dev",
    "version_offset": 30000,
    "manager_workflow": "build-manager-ci.yml",
    "manager_run_id": 31454435629,
    "manager_url": "https://github.com/KernelSU-Next/KernelSU-Next/actions/runs/31454435629",
}
class ContractError(RuntimeError):
    pass


def _load_refresh_tool():
    path = pathlib.Path(__file__).with_name("refresh_android15_6_6_components.py")
    spec = importlib.util.spec_from_file_location("gki_6_6_refresh_contract", path)
    if spec is None or spec.loader is None:
        raise ContractError("Android15 component refresh validator is not importable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_committed_refresh_plan() -> dict:
    try:
        value = json.loads(REFRESH_PLAN.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ContractError(f"unable to read committed component refresh evidence: {error}") from error
    if not isinstance(value, dict):
        raise ContractError("committed component refresh evidence is malformed")
    return value


def expected_build_identity(data: dict) -> dict:
    source_short = str(data.get("selected_head_commit", ""))[:7]
    kernel_version = str(data.get("kernel_version", ""))
    return {
        "profile": "daily-driver",
        "label": "gki-android15-6.6-lts-daily",
        "source_short": source_short,
        "kernel_release": f"{kernel_version}-android15-Wild",
        "artifact_stem": (
            f"gki-{kernel_version}-android15-lts-head-{source_short}"
            f"-kmi{data.get('kmi_generation')}-{data.get('page_size_kib')}k-daily-wild"
            f"-experimental-{data.get('official_toolchain', {}).get('name')}-"
            f"{data.get('build_profile', {}).get('lto_mode')}lto"
        ),
    }


def pending_calibration_source(data: dict) -> str:
    return (
        f"experimental-{data.get('official_toolchain', {}).get('name')}-"
        f"{data.get('build_profile', {}).get('lto_mode')}lto-"
        f"{data.get('kernel_version')}-lts-head-"
        f"{str(data.get('selected_head_commit', ''))[:7]}-"
        "droidspaces-contract-daily-identity-"
        "nomount-v2.0.0-b8d2683-pending"
    )


def validate_target(data: dict, refresh_plan: dict | None = None) -> None:
    if not isinstance(data, dict):
        raise ContractError("target schema is malformed")
    boundary = {
        "target": "generic-android-gki-6.6",
        "version": "android15-6.6",
        "kmi_generation": 8,
        "page_size_kib": 4,
    }
    if any(data.get(key) != value for key, value in boundary.items()):
        raise ContractError("Android15/6.6 target boundary identity changed")
    sublevel = data.get("sublevel")
    if (not isinstance(sublevel, int) or isinstance(sublevel, bool) or sublevel < 142
            or data.get("kernel_version") != f"6.6.{sublevel}"):
        raise ContractError("Android15/6.6 dynamic sublevel identity changed")
    if (re.fullmatch(r"[0-9a-f]{40}", str(data.get("selected_head_commit", ""))) is None
            or not isinstance(data.get("source_date_epoch"), int)
            or data["source_date_epoch"] <= 0
            or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                            str(data.get("source_date_iso8601", ""))) is None):
        raise ContractError("Android15/6.6 selected source identity is malformed")
    if data.get("official_toolchain") != EXPECTED_TOOLCHAIN:
        raise ContractError("ZyC toolchain boundary identity changed")
    if data.get("build_profile", {}).get("lto_mode") != "full":
        raise ContractError("Full LTO boundary identity changed")
    if data.get("build_profile", {}).get("image_payloads") != ["Image"]:
        raise ContractError("single-Image payload boundary changed")
    wild_review = {
        "wild_feature_reference_commit": WILD_FEATURE_REFERENCE_COMMIT,
        "wild_updates_through_commit": WILD_UPDATES_THROUGH_COMMIT,
        "wild_updates_through_date": WILD_UPDATES_THROUGH_DATE,
    }
    if any(data.get(key) != value for key, value in wild_review.items()):
        raise ContractError("WildKernels reviewed-through boundary identity changed")
    if data.get("wild_release_reference") != EXPECTED_WILD_RELEASE_REFERENCE:
        raise ContractError("WildKernels release reference identity changed")
    official_sync = data.get("kernelsu_official_sync")
    if (not isinstance(official_sync, dict)
            or set(official_sync) != set(EXPECTED_KERNELSU_OFFICIAL_SYNC_FIXED) | {"commit"}
            or any(official_sync.get(key) != value
                   for key, value in EXPECTED_KERNELSU_OFFICIAL_SYNC_FIXED.items())
            or re.fullmatch(r"[0-9a-f]{40}", str(official_sync.get("commit", ""))) is None):
        raise ContractError("KernelSU official-sync/manager identity changed")
    if official_sync["commit"] != data.get("dependencies", {}).get("kernelsu_base"):
        raise ContractError("KernelSU official-sync/base identity diverged")
    contract = data.get("droidspaces_contract")
    if not isinstance(contract, dict) or set(contract) != {
            "source_commit", "document", "kmi_patch", "policy", "config_groups",
            "source_capabilities", "symbol_mappings"}:
        raise ContractError("DroidSpaces contract schema identity changed")
    if contract.get("source_commit") != data.get("dependencies", {}).get("droidspaces"):
        raise ContractError("DroidSpaces source identity changed")
    if contract.get("document") != EXPECTED_DOCUMENT:
        raise ContractError("DroidSpaces document identity changed")
    if contract.get("kmi_patch") != EXPECTED_PATCH:
        raise ContractError("DroidSpaces KMI patch identity changed")
    if contract.get("source_capabilities") != EXPECTED_SOURCE_CAPABILITIES:
        raise ContractError("DroidSpaces source capability identity changed")
    if contract.get("symbol_mappings") != EXPECTED_SYMBOL_MAPPINGS:
        raise ContractError("DroidSpaces symbol mapping identity changed")

    policy = contract.get("policy")
    if not isinstance(policy, dict) or policy.get("requested_value") != "y":
        raise ContractError("DroidSpaces requests must be built-in y")
    if policy != EXPECTED_POLICY:
        raise ContractError("DroidSpaces policy identity changed")
    groups = contract.get("config_groups")
    if not isinstance(groups, dict) or set(groups) != set(GROUP_ORDER):
        raise ContractError("DroidSpaces config group schema changed")
    seen: set[str] = set()
    for group in GROUP_ORDER:
        symbols = groups.get(group)
        if not isinstance(symbols, list) or not symbols:
            raise ContractError(f"DroidSpaces {group} group schema is malformed")
        if any(not isinstance(symbol, str) or re.fullmatch(r"CONFIG_[A-Z0-9_]+", symbol) is None
               for symbol in symbols):
            raise ContractError(f"DroidSpaces {group} contains a non-CONFIG_ request")
        if len(symbols) != len(set(symbols)) or seen.intersection(symbols):
            raise ContractError("DroidSpaces duplicate config request")
        if symbols != sorted(symbols):
            raise ContractError(f"DroidSpaces {group} list is not deterministic")
        if symbols != EXPECTED_GROUPS[group]:
            raise ContractError(f"DroidSpaces {group} membership changed")
        seen.update(symbols)
    if len(seen) != 16:
        raise ContractError("DroidSpaces contract membership count changed")
    mappings = contract["symbol_mappings"]
    if set(mappings).intersection(seen) or not set(mappings.values()).issubset(seen):
        raise ContractError("DroidSpaces symbol mapping request boundary changed")

    if data.get("build_identity") != expected_build_identity(data):
        raise ContractError("canonical build identity diverges from the target boundary")
    calibration = data.get("candidate_calibration", {})
    base_calibration_keys = {
        "expected_compiled_config_sha256", "observed_normal_image_sha256", "source"
    }
    if set(calibration) not in {
        frozenset(base_calibration_keys),
        frozenset(base_calibration_keys | {"recalibration_request"}),
    }:
        raise ContractError("compiled-config calibration schema changed")
    config_hash = str(calibration.get("expected_compiled_config_sha256", ""))
    image_hash = str(calibration.get("observed_normal_image_sha256", ""))
    source = calibration.get("source")
    if (re.fullmatch(r"[0-9a-f]{64}", config_hash) is None
            or re.fullmatch(r"[0-9a-f]{64}", image_hash) is None):
        raise ContractError("compiled-config calibration identity is malformed")
    recalibration_request = calibration.get("recalibration_request")
    if recalibration_request is not None:
        if recalibration_request != BUILD_CONTRACT_RECALIBRATION_REQUEST:
            raise ContractError("build-contract recalibration request is malformed")
        if (config_hash == ZERO_SHA256 or image_hash == ZERO_SHA256
                or re.fullmatch(
                    r"component-refresh-run-[0-9]+-commit-[0-9a-f]{40}",
                    str(source),
                ) is None):
            raise ContractError("build-contract recalibration request is inconsistent")
    elif config_hash == ZERO_SHA256:
        if source != pending_calibration_source(data) or image_hash != ZERO_SHA256:
            raise ContractError("pending calibration source identity changed")
    elif (image_hash == ZERO_SHA256
          or re.fullmatch(r"component-refresh-run-[0-9]+-commit-[0-9a-f]{40}", str(source)) is None):
        raise ContractError("frozen calibration evidence identity is malformed")

    # The moving component tuple is authoritative only when it matches the
    # immutable, structurally validated reviewed refresh report committed with it.
    plan = _load_committed_refresh_plan() if refresh_plan is None else refresh_plan
    try:
        _load_refresh_tool().committed_component_contract(plan, data)
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        raise ContractError(f"committed component identity/evidence mismatch: {error}") from error


def contract_requests(data: dict) -> list[tuple[str, str, str]]:
    validate_target(data)
    value = data["droidspaces_contract"]["policy"]["requested_value"]
    return [
        (group, symbol, value)
        for group in GROUP_ORDER
        for symbol in data["droidspaces_contract"]["config_groups"][group]
    ]


def _verified_file(checkout: pathlib.Path, item: dict, label: str) -> pathlib.Path:
    relative = pathlib.PurePosixPath(str(item.get("path", "")))
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise ContractError(f"{label} path is unsafe")
    root = checkout.resolve(strict=True)
    path = checkout.joinpath(*relative.parts)
    if path.is_symlink() or not path.is_file():
        raise ContractError(f"{label} must be a regular non-symlink file")
    try:
        path.resolve(strict=True).relative_to(root)
    except ValueError as error:
        raise ContractError(f"{label} path escapes the pinned checkout") from error
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != item.get("sha256"):
        raise ContractError(f"{label} SHA-256 mismatch")
    return path


def verify_pinned_files(checkout: pathlib.Path, contract: dict) -> dict[str, pathlib.Path]:
    return {
        "document": _verified_file(checkout, contract.get("document", {}), "DroidSpaces document"),
        "kmi_patch": _verified_file(checkout, contract.get("kmi_patch", {}), "DroidSpaces KMI patch"),
    }


def verify_source_capabilities(checkout: pathlib.Path, capabilities: dict) -> dict:
    if capabilities != EXPECTED_SOURCE_CAPABILITIES:
        raise ContractError("DroidSpaces source capability identity changed")
    root = checkout.resolve(strict=True)
    evidence = {}
    for name, capability in capabilities.items():
        relative = pathlib.PurePosixPath(capability["path"])
        if relative.is_absolute() or not relative.parts or ".." in relative.parts:
            raise ContractError(f"{name} source path is unsafe")
        path = checkout.joinpath(*relative.parts)
        if path.is_symlink() or not path.is_file():
            raise ContractError(f"{name} source must be a regular non-symlink file")
        try:
            path.resolve(strict=True).relative_to(root)
        except ValueError as error:
            raise ContractError(f"{name} source path escapes the common checkout") from error
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise ContractError(f"unable to read {name} source: {error}") from error
        occurrences = {}
        for marker_name, literal in capability["required_unique_markers"].items():
            count = source.count(literal)
            if count != 1:
                raise ContractError(
                    f"{name} {marker_name} must occur exactly once; observed {count}"
                )
            occurrences[marker_name] = count
        evidence[name] = {
            "path": capability["path"],
            "observed": True,
            "unique_marker_occurrences": occurrences,
        }
    return evidence


def load_target(path: pathlib.Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ContractError(f"unable to read target JSON: {error}") from error
    validate_target(data)
    return data


def main() -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "requests"):
        command = subparsers.add_parser(name)
        command.add_argument("config", type=pathlib.Path)
    verify = subparsers.add_parser("verify-pinned")
    verify.add_argument("config", type=pathlib.Path)
    verify.add_argument("checkout", type=pathlib.Path)
    verify_source = subparsers.add_parser("verify-source")
    verify_source.add_argument("config", type=pathlib.Path)
    verify_source.add_argument("checkout", type=pathlib.Path)
    args = parser.parse_args()
    try:
        data = load_target(args.config)
        if args.command == "requests":
            for group, symbol, value in contract_requests(data):
                print(f"{group}\t{symbol}\t{value}")
        elif args.command == "verify-pinned":
            files = verify_pinned_files(args.checkout, data["droidspaces_contract"])
            print(files["document"])
            print(files["kmi_patch"])
        elif args.command == "verify-source":
            print(json.dumps(verify_source_capabilities(
                args.checkout, data["droidspaces_contract"]["source_capabilities"]
            ), sort_keys=True))
    except ContractError as error:
        raise SystemExit(f"ERROR: {error}") from error
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
