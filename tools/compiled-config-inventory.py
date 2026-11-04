#!/usr/bin/env python3
"""Extract a selected, human-readable config inventory from one kernel Image."""

import gzip
import hashlib
import json
import os
import pathlib
import re
import sys

import nomount_contract
import susfs_patch_contract
import gki_6_6_contract
import bakasu_contract

IKCONFIG_START = b"IKCFG_ST"
IKCONFIG_END = b"IKCFG_ED"
NOMOUNT_CONTRACT = pathlib.Path(__file__).resolve().parents[1] / ".github/config/nomount.json"

WILD_FULL_BUILTIN_SYMBOLS = (
    "CONFIG_NOMOUNT",
    "CONFIG_KSU",
    "CONFIG_KSU_SUSFS",
    "CONFIG_KSU_SUSFS_OPEN_REDIRECT",
    "CONFIG_BBG",
    "CONFIG_USER_NS",
    "CONFIG_NTSYNC",
    "CONFIG_FUSE_FS",
    "CONFIG_BPF_SYSCALL",
    "CONFIG_FUSE_BPF",
    "CONFIG_TCP_CONG_BBR",
    "CONFIG_TCP_CONG_BBR3",
    "CONFIG_DEFAULT_BBR3",
    "CONFIG_NET_SCH_FQ",
    "CONFIG_CIFS",
    "CONFIG_CIFS_XATTR",
    "CONFIG_WIREGUARD",
    "CONFIG_PID_NS",
    "CONFIG_SYSVIPC",
    "CONFIG_POSIX_MQUEUE",
    "CONFIG_IPC_NS",
    "CONFIG_DEVTMPFS",
    "CONFIG_BINFMT_MISC",
    "CONFIG_DEBUG_INFO_BTF",
    "CONFIG_KALLSYMS",
    "CONFIG_KALLSYMS_ALL",
    "CONFIG_BPF_EVENTS",
    "CONFIG_KPROBE_EVENTS",
    "CONFIG_UPROBES",
    "CONFIG_UPROBE_EVENTS",
    "CONFIG_OVERLAY_FS",
    "CONFIG_TMPFS",
    "CONFIG_TMPFS_XATTR",
    "CONFIG_TMPFS_POSIX_ACL",
    "CONFIG_UNICODE",
    "CONFIG_LTO_CLANG_FULL",
)

WILD_FULL_DISABLED_SYMBOLS = ()

# Optional resource limits, separate from Wild and upstream DroidSpaces requirements.
DROIDSPACES_LIMIT_SYMBOLS = (
    "CONFIG_CGROUPS",
    "CONFIG_CGROUP_SCHED",
    "CONFIG_FAIR_GROUP_SCHED",
    "CONFIG_CFS_BANDWIDTH",
    "CONFIG_CGROUP_PIDS",
)

SELECTED_SYMBOLS = (
    "CONFIG_NOMOUNT",
    "CONFIG_KSU",
    "CONFIG_KSU_SUSFS",
    "CONFIG_KSU_SUSFS_OPEN_REDIRECT",
    "CONFIG_BBG",
    "CONFIG_USER_NS",
    "CONFIG_NTSYNC",
    "CONFIG_BTF",
    "CONFIG_DEBUG_INFO_BTF",
    "CONFIG_LTO_NONE",
    "CONFIG_LTO_CLANG",
    "CONFIG_LTO_CLANG_THIN",
    "CONFIG_LTO_CLANG_FULL",
    "CONFIG_MODULE_SIG",
    "CONFIG_TCP_CONG_BBR",
    "CONFIG_TCP_CONG_BBR3",
    "CONFIG_DEFAULT_BBR",
    "CONFIG_DEFAULT_BBR3",
    "CONFIG_DEFAULT_TCP_CONG",
    "CONFIG_NET_SCH_FQ",
    "CONFIG_NET_SCH_FQ_CODEL",
    "CONFIG_NET_SCH_CAKE",
    "CONFIG_IP_SET",
    "CONFIG_IP_SET_MAX",
    "CONFIG_NF_CONNTRACK_MARK",
    "CONFIG_NETFILTER_XT_TARGET_CONNMARK",
    "CONFIG_NETFILTER_XT_MATCH_CONNMARK",
    "CONFIG_NET_ACT_CONNMARK",
    "CONFIG_WIREGUARD",
    "CONFIG_CIFS",
    "CONFIG_CIFS_XATTR",
    "CONFIG_CIFS_POSIX",
    "CONFIG_PSI",
    "CONFIG_LRU_GEN",
    "CONFIG_KSM",
    "CONFIG_IOSCHED_BFQ",
    "CONFIG_BFQ_GROUP_IOSCHED",
    "CONFIG_F2FS_FS_COMPRESSION",
    "CONFIG_F2FS_FS_LZ4",
    "CONFIG_F2FS_FS_LZ4HC",
    "CONFIG_F2FS_FS_ZSTD",
    "CONFIG_ZRAM",
    "CONFIG_ZRAM_WRITEBACK",
    "CONFIG_OVERLAY_FS",
    "CONFIG_TMPFS_XATTR",
    "CONFIG_TMPFS_POSIX_ACL",
    "CONFIG_KALLSYMS",
    "CONFIG_KALLSYMS_ALL",
    "CONFIG_BPF_EVENTS",
    "CONFIG_FUSE_FS",
    "CONFIG_BPF_SYSCALL",
    "CONFIG_FUSE_BPF",
)

FEATURE_AUDIT_SYMBOLS = (
    "CONFIG_LRU_GEN",
    "CONFIG_LRU_GEN_ENABLED",
    "CONFIG_RCU_LAZY",
    "CONFIG_ZRAM",
    "CONFIG_ZRAM_MULTI_COMP",
    "CONFIG_ZRAM_WRITEBACK",
    "CONFIG_ZSMALLOC",
    "CONFIG_ZRAM_BACKEND_842",
    "CONFIG_ZRAM_BACKEND_LZ4",
    "CONFIG_ZRAM_BACKEND_LZ4HC",
    "CONFIG_ZRAM_BACKEND_ZSTD",
    "CONFIG_CRYPTO_LZO",
    "CONFIG_CRYPTO_LZ4",
    "CONFIG_CRYPTO_ZSTD",
    "CONFIG_DAMON",
    "CONFIG_DAMON_VADDR",
    "CONFIG_DAMON_PADDR",
    "CONFIG_DAMON_SYSFS",
    "CONFIG_DAMON_RECLAIM",
    "CONFIG_PSTORE",
    "CONFIG_PSTORE_RAM",
    "CONFIG_PSTORE_CONSOLE",
    "CONFIG_PSTORE_PMSG",
    "CONFIG_PSTORE_FTRACE",
    "CONFIG_ANDROID_RAM_CONSOLE",
    "CONFIG_ANDROID_RAM_CONSOLE_ENABLE_VERBOSE",
)


def extract_ikconfig(path: pathlib.Path) -> bytes:
    image = path.read_bytes()
    start = image.find(IKCONFIG_START)
    end = image.find(IKCONFIG_END, start + len(IKCONFIG_START))
    if start < 0 or end < 0:
        raise RuntimeError(f"embedded IKCONFIG markers not found in {path}")
    compressed = image[start + len(IKCONFIG_START):end]
    return gzip.decompress(compressed)


def parse_symbols(config: str) -> dict[str, str]:
    values = {}
    for line in config.splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            name, value = line.split("=", 1)
            values[name] = value
        elif line.startswith("# CONFIG_") and line.endswith(" is not set"):
            values[line[2:-11]] = "n"
    return values


def parse_compiler_identity(banner: str) -> dict[str, str | None]:
    clang = re.search(r"\bclang version ([0-9]+(?:\.[0-9]+){1,3}(?:git)?)\b", banner)
    if clang is None:
        raise RuntimeError("embedded compiler identity does not contain clang version")
    producer_match = re.search(
        r"\((Android|ZyC|Neutron)(?:\s|\()", banner, re.IGNORECASE
    )
    revision = re.search(r"\bbased on (r[0-9]+[a-z]?)\b", banner)
    llvm = re.search(
        r"(?:toolchain/llvm-project|https://github\.com/llvm/llvm-project)\s+"
        r"([0-9a-f]{40})(?![0-9a-f])",
        banner,
    )
    lld = re.search(r"\bLLD\s+([0-9]+(?:\.[0-9]+){1,3})\b", banner)
    producer = producer_match.group(1) if producer_match else "Clang"
    if producer.lower() == "android":
        producer = "Android"
    return {
        "evidence": "embedded linux_banner",
        "producer": producer,
        "clang_version": clang.group(1),
        "android_revision": revision.group(1) if revision else None,
        "llvm_commit": llvm.group(1) if llvm else None,
        "lld_version": lld.group(1) if lld else None,
        "banner": banner,
    }


def build_feature_audit(values: dict[str, str]) -> dict[str, object]:
    symbols = {
        symbol: values.get(symbol, "absent") for symbol in FEATURE_AUDIT_SYMBOLS
    }
    pstore_states = (symbols["CONFIG_PSTORE"], symbols["CONFIG_PSTORE_RAM"])
    if pstore_states == ("y", "y"):
        compiled_state = "configured-built-in"
    elif all(value in {"y", "m"} for value in pstore_states):
        compiled_state = "configured-module"
    elif pstore_states == ("absent", "absent"):
        compiled_state = "not-configured"
    else:
        compiled_state = "incomplete"
    return {
        "evidence_level": "compiled config symbol state",
        "symbols": symbols,
        "pstore": {
            "compiled_state": compiled_state,
            "runtime_state": "not-tested",
            "requires_reserved_memory_validation": True,
            "runtime_claim_from_config": False,
        },
    }


def validate_wild_full_contract(values: dict[str, str], nomount_requested_value: str = "y") -> dict[str, object]:
    nomount_contract.verify_compiled_config(values, nomount_requested_value)
    builtin_symbols = tuple(s for s in WILD_FULL_BUILTIN_SYMBOLS
                            if s != "CONFIG_NOMOUNT" or nomount_requested_value == "y")
    disabled_symbols = WILD_FULL_DISABLED_SYMBOLS + (("CONFIG_NOMOUNT",) if nomount_requested_value == "n" else ())
    observed = {
        symbol: values.get(symbol, "absent")
        for symbol in builtin_symbols
    }
    invalid = [
        f"{symbol}={value}"
        for symbol, value in observed.items()
        if value != "y"
    ]
    if invalid:
        raise SystemExit(
            "required Wild FULL compiled config is not built-in y: "
            + ", ".join(invalid)
        )
    observed_disabled = {
        symbol: values.get(symbol, "absent")
        for symbol in disabled_symbols
    }
    enabled_forbidden = [
        f"{symbol}={value}"
        for symbol, value in observed_disabled.items()
        if value != "n"
    ]
    if enabled_forbidden:
        raise SystemExit(
            "Wild FULL config must be disabled: "
            + ", ".join(enabled_forbidden)
        )
    return {
        "status": "satisfied",
        "required_builtin_symbols": list(builtin_symbols),
        "required_disabled_symbols": list(disabled_symbols),
        "observed": observed,
        "observed_disabled": observed_disabled,
    }


def _numeric_kernel_banners(image: bytes) -> list[bytes]:
    matches = [
        match.group(1)
        for match in re.finditer(rb"Linux version ([^\x00\n]{1,512})", image)
    ]
    return [
        banner
        for banner in matches
        if re.match(
            rb"^[0-9]+\.[0-9]+\.[0-9]+[0-9A-Za-z._+-]* "
            rb"\([^()\x00\n]{1,128}\) .+ #[0-9]+(?: |$)",
            banner,
        )
    ]


def extract_banner(path: pathlib.Path, expected_release: str) -> str:
    matches = _numeric_kernel_banners(path.read_bytes())
    observed = {
        banner.split(b" ", 1)[0].decode("ascii", "replace") for banner in matches
    }
    unique_banners = set(matches)
    if observed != {expected_release} or len(unique_banners) != 1:
        raise RuntimeError(
            f"embedded kernel release mismatch in {path}: expected {expected_release}, "
            f"observed {sorted(observed) or ['absent']}"
        )
    return next(iter(unique_banners)).decode("ascii", "replace")


def extract_unique_banner(path: pathlib.Path) -> str:
    matches = set(_numeric_kernel_banners(path.read_bytes()))
    if len(matches) != 1:
        raise RuntimeError(
            f"embedded kernel banner is absent or ambiguous in {path}: {len(matches)} unique"
        )
    return next(iter(matches)).decode("ascii", "replace")


def extract_susfs_build_identity(
    path: pathlib.Path, expected_version: str | None = None
) -> dict[str, object]:
    matches = {
        match.group(1).decode("ascii")
        for match in re.finditer(
            rb"SUSFS_BUILD_IDENTITY=([A-Za-z0-9][A-Za-z0-9._+-]{0,63})\x00",
            path.read_bytes(),
        )
    }
    if len(matches) != 1:
        raise RuntimeError(
            f"compiled SUSFS build identity is absent or ambiguous in {path}: "
            f"{sorted(matches) or ['absent']}"
        )
    version = next(iter(matches))
    if expected_version is not None and version != expected_version:
        raise RuntimeError(
            f"compiled SUSFS build identity mismatch: {version} != {expected_version}"
        )
    return {
        "marker": f"SUSFS_BUILD_IDENTITY={version}",
        "version": version,
        "expected_source_version": expected_version,
        "source_version_matched": expected_version is not None,
        "evidence": "extracted from delivered Image bytes",
    }


def verify_expected_compiler_identity(
    identity: dict[str, str | None], expected: dict[str, str]
) -> dict[str, str | None]:
    expected_revision_match = re.fullmatch(r"clang-(r[0-9]+[a-z]?)", expected["name"])
    expected_clang_match = re.search(
        r"\bclang version ([0-9]+(?:\.[0-9]+){1,3}(?:git)?)\b",
        expected["clang_version"],
    )
    expected_llvm_match = re.search(
        r"(?:toolchain/llvm-project|https://github\.com/llvm/llvm-project)\s+([0-9a-f]{40})", expected["clang_version"]
    )
    expected_values = {
        "android_revision": (
            expected_revision_match.group(1) if expected_revision_match else None
        ),
        "clang_version": expected_clang_match.group(1) if expected_clang_match else None,
        "llvm_commit": expected_llvm_match.group(1) if expected_llvm_match else None,
    }
    linker = re.search(r"\bLLD\s+([0-9]+(?:\.[0-9]+){1,3})\b", expected['lld_version'])
    if identity.get('lld_version') is not None and linker:
        expected_values['lld_version'] = linker.group(1)
    mismatches = [
        f"{key}={identity.get(key)!r} expected {value!r}"
        for key, value in expected_values.items()
        if value is not None and identity.get(key) != value
    ]
    if expected["clang_version"] not in str(identity.get("banner", "")):
        mismatches.append("exact expected clang identity is absent from banner")
    if mismatches:
        raise RuntimeError("embedded compiler identity mismatch: " + "; ".join(mismatches))
    return {
        **identity,
        # A missing linker banner is bound to the verified selected linker.
        "lld_version": identity.get('lld_version') or (linker.group(1) if linker else None),
        "expected_toolchain_name": expected["name"],
        "expected_lld_version": expected["lld_version"],
        "linker_evidence": "selected build provenance; linker is not required in linux_banner",
        "verification": "matched",
    }


def verify_bakasu_identity(image_path, values, target):
    for symbol, expected in (("CONFIG_KSU_MULTI_MANAGER_SUPPORT", "n"),
                             ("CONFIG_KSU_TOOLKIT_SUPPORT", "y")):
        if values.get(symbol) != expected:
            raise SystemExit(f"BakaSU requires {symbol}={expected}")
    full_version = target["kernelsu_identity"]["full_version"]
    if full_version.encode() + b"\0" not in image_path.read_bytes():
        raise SystemExit("BakaSU compiled full-version string is absent")
    return {"source": target["kernelsu_identity"], "compiled_full_version": full_version}


def main() -> int:
    if len(sys.argv) not in (3, 6):
        raise SystemExit(
            f"usage: {sys.argv[0]} IMAGE OUTPUT_JSON "
            "[TARGET_CONFIG REPOSITORY_COMMIT COMMON_SOURCE]"
        )
    image_path, output_path = map(pathlib.Path, sys.argv[1:3])
    expected_susfs_version = os.environ.get("GKI_EXPECTED_SUSFS_VERSION") or None
    susfs_compiled_identity = extract_susfs_build_identity(
        image_path, expected_susfs_version
    )
    image_config = extract_ikconfig(image_path)
    decoded = image_config.decode("utf-8")
    values = parse_symbols(decoded)
    nomount_identity = nomount_contract.load_contract(NOMOUNT_CONTRACT)
    target = gki_6_6_contract.load_target(pathlib.Path(sys.argv[3])) if len(sys.argv) == 6 else None
    if target is not None:
        gki_6_6_contract.verify_compiled_calibration(target, image_config)
    nomount_requested_value = target["build_profile"]["nomount_requested_value"] if target else "y"
    wild_full_contract = validate_wild_full_contract(values, nomount_requested_value)
    requested_limits = {
        symbol: values.get(symbol, "absent") for symbol in DROIDSPACES_LIMIT_SYMBOLS
    }
    for symbol, value in requested_limits.items():
        expected = "n" if symbol in ("CONFIG_CFS_BANDWIDTH", "CONFIG_CGROUP_PIDS") else "y"
        if value != expected:
            raise SystemExit(
                f"DroidSpaces optional limit config requires {expected}: {symbol}={value}"
            )
    feature_audit = build_feature_audit(values)
    selected_symbols = tuple(
        dict.fromkeys(
            (
                *SELECTED_SYMBOLS,
                *DROIDSPACES_LIMIT_SYMBOLS,
                *WILD_FULL_BUILTIN_SYMBOLS,
                *WILD_FULL_DISABLED_SYMBOLS,
                *FEATURE_AUDIT_SYMBOLS,
            )
        )
    )
    kernel_banner = None
    compiler_identity = None
    repository_commit = None
    observed = None
    observed_source_capabilities = None
    if len(sys.argv) == 6:
        repository_commit = sys.argv[4]
        if re.fullmatch(r"[0-9a-f]{40}", repository_commit) is None:
            raise SystemExit("repository commit identity is malformed")
        contract_symbols = tuple(
            symbol for _, symbol, _ in gki_6_6_contract.contract_requests(target)
        )
        selected_symbols = tuple(dict.fromkeys((*SELECTED_SYMBOLS, *DROIDSPACES_LIMIT_SYMBOLS, *contract_symbols)))
        observed = {symbol: values.get(symbol, "absent") for symbol in contract_symbols}
        for symbol, value in observed.items():
            if value != "y":
                raise SystemExit(
                    f"required compiled config is not built-in y: {symbol}={value}"
                )
        kernel_banner = extract_unique_banner(image_path)
        release = kernel_banner.split(" ", 1)[0]
        gki_6_6_contract.verify_release_config(target, values)
        gki_6_6_contract.prepared_common_head(target, pathlib.Path(sys.argv[5]))
        build_epoch = int(os.environ["SOURCE_DATE_EPOCH"])
        gki_6_6_contract.verify_build_timestamp(kernel_banner, build_epoch)
        build_identity = gki_6_6_contract.observed_build_identity(
            target, release, build_epoch, repository_commit)

        try:
            compiler_identity = verify_expected_compiler_identity(
                parse_compiler_identity(kernel_banner), target["official_toolchain"]
            )
        except RuntimeError as error:
            raise SystemExit(str(error)) from error
        try:
            observed_source_capabilities = gki_6_6_contract.verify_source_capabilities(
                pathlib.Path(sys.argv[5]),
                target["droidspaces_contract"]["source_capabilities"],
            )
        except gki_6_6_contract.ContractError as error:
            raise SystemExit(f"source capability verification failed: {error}") from error
    else:
        kernel_banner = extract_unique_banner(image_path)
        compiler_identity = parse_compiler_identity(kernel_banner)

    root_target = bakasu_contract.workspace_profile(
        pathlib.Path(__file__).resolve().parents[1], 'android15' if target is not None else 'android12')
    if target is not None and root_target['kernelsu_identity'] != target['kernelsu_identity']:
        raise SystemExit('compiled target differs from selected BakaSU source')
    inventory = {
        "source": "embedded IKCONFIG",
        "image": "Image",
        "config_sha256": hashlib.sha256(image_config).hexdigest(),
        "selected_symbols": {
            name: values.get(name, "absent") for name in selected_symbols
        },
        "nomount_identity": nomount_identity,
        "susfs_patches": bakasu_contract.patches(root_target["kernelsu_identity"]),
        "wild_full_contract": wild_full_contract,
        "feature_audit": feature_audit,
        "droidspaces_requested_limits": requested_limits,
        "kernel_banner": kernel_banner,
        "compiler_identity": compiler_identity,
        "susfs_compiled_identity": susfs_compiled_identity,
    }
    inventory["kernelsu_identity"] = verify_bakasu_identity(image_path, values, root_target)
    for symbol in ("CONFIG_KSU_MULTI_MANAGER_SUPPORT", "CONFIG_KSU_TOOLKIT_SUPPORT"):
        inventory["selected_symbols"][symbol] = values[symbol]
    if target is not None:
        inventory.update(
            nomount_requested_value=nomount_requested_value,
            droidspaces_contract=target["droidspaces_contract"],
            observed_compiled_config=observed,
            observed_source_capabilities=observed_source_capabilities,
            build_identity=build_identity,
            kernel_release=release,
        )
    output_path.write_text(json.dumps(inventory, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
