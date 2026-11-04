#!/usr/bin/env python3
"""Validate and expose the canonical generic Android15/6.6 contract."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import pathlib
import re
import subprocess
from datetime import datetime, timezone

WILD_FEATURE_REFERENCE_COMMIT = "785114abfa66dd8a86aa01a3f61a5942f238f3d7"
WILD_UPDATES_THROUGH_COMMIT = "222173a6397e27bcc6461d4600c3ecb5d8ac61da"
WILD_UPDATES_THROUGH_DATE = "2026-10-24"
BUILD_CONTRACT_RECALIBRATION_REQUEST = "android15-6.6-nomount-restored-v1"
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
NAT6_GROUPS = {
    **EXPECTED_GROUPS,
    "gki_optional_recommended": sorted(EXPECTED_GROUPS["gki_optional_recommended"] + [
        "CONFIG_IP6_NF_NAT", "CONFIG_IP6_NF_TARGET_MASQUERADE"]),
}
MACVLAN_GROUPS = {
    **NAT6_GROUPS,
    "gki_optional_recommended": sorted(NAT6_GROUPS["gki_optional_recommended"] + ["CONFIG_MACVLAN"]),
}
REVIEWED_MACVLAN_DOCUMENT_PROJECTION_SHA256 = "19ec38139595975ae87ca5e3a79aa61d1067399da547b8875366034ca7a08694"
# 92cee270: two optional NAT6 requests; resource limits stay commented.
REVIEWED_NAT6_DOCUMENT_PROJECTION_SHA256 = "9baad79fb15ec97e2352415e275776323c37c0938394d54709b49081198a7dda"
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
    "promotion_requires": "device boot/vendor-module and droidspaces-check validation",
    "build_evidence_claims_device_runtime_validation": False,
}
try:
    from .zyc18_toolchain import EXPECTED as EXPECTED_TOOLCHAIN
except ImportError:
    if __package__:
        from .zyc18_toolchain import EXPECTED as EXPECTED_TOOLCHAIN
    else:
        from zyc18_toolchain import EXPECTED as EXPECTED_TOOLCHAIN
EXPECTED_PRODUCTION_CALIBRATION = {
    "expected_compiled_config_sha256": "836005683a91a76334d35cc15de6052efa15f7f661a7f07b431633be7b3b6dd1",
    "observed_normal_image_sha256": "be81f1c65e84deb47005e2ddb8e79bbabbeac108c82c0b06832ae4fde6305283",
    "source": "forgejo-run-579-commit-7c41d4ecbc593b29f486e780fcbd8aa171e21cd1",
}
EXPECTED_WILD_RELEASE_REFERENCE = {
    "release": "r5",
    "name": "6.6.102-android15-2025-10-AnyKernel3.zip",
    "sha256": "b1e1022f5ededf9ebb30cd8c8f2abb92c8ce264838908aad636ee5c6d1e7ad7c",
    "compiled_config_sha256": "c66e539ca877fcbcacb5023fde636f2b09b9284b82d5cf7d6a0db522f02a4024",
}
class ContractError(RuntimeError):
    pass


REVIEWED_DOCUMENT_PROJECTION_SHA256 = "dda26e90246391713a7bdb8714335db76f09aa65a865498b17ed5ad5f737d53d"
# ff39a376f50499b665d187d46909686418570a32 rewrites prose/case, but
# preserves the GKI groups, mandatory patch and version/KABI applicability.
# Keep the historical projection identity for stored apply/freeze evidence.
REVIEWED_CURRENT_DOCUMENT_PROJECTION_SHA256 = "fcae34bf12e0cda82dd74e9484e1bd1bbe2477902cdf4112429084633c47bf00"
# 746a9e1e: five-section rewrite. Reviewed ABI/resource-limit warnings and
# runtime probe qualifiers as well as the unchanged MACVLAN config block.
# Probe-table entries are not additional GKI requests; POSIX_MQUEUE's extra
# patch still applies only through 5.10. Preserve the MACVLAN projection ID.
REVIEWED_746A9E1E_DOCUMENT_PROJECTION_SHA256 = "9dd5839a3498839e622367a49ed722f55a61a2f641023179b5f96c025a60cd74"
# 8b625e11: optional swap-cap prose/probe; unchanged GKI requests and patches.
# MEMCG_SWAP guidance is legacy-only. Preserve the MACVLAN projection identity.
REVIEWED_8B625E11_DOCUMENT_PROJECTION_SHA256 = "bb19e71b5ec970bb00c08901e686e9caedd78254ec27a9e4040422086bd9dec1"
# 6659b5b5: new mount API probe row documents systemd 259+ userspace
# fallbacks, credential/ProtectProc limitations and environment propagation.
# No new GKI requests, syscall policy or patch applicability; retain MACVLAN ID.
REVIEWED_6659B5B5_DOCUMENT_PROJECTION_SHA256 = "db4b155f66b8a0075795e76543c6f8ec8417c260cdee3264979bf7f6ff0947a0"
DOCUMENT_HEADING_ALIASES = {
    'Configuring non-GKI kernels (legacy kernels)': 'Configuring Non-GKI Kernels (Legacy Kernels)',
    'Configuring GKI kernels': 'Configuring GKI Kernels',
    'Testing your kernel': 'Testing Your Kernel',
    'Recommended kernel versions': 'Recommended Kernel Versions',
    'Nested containers (Docker, Podman, LXC)': 'Nested Containers (Docker, Podman, LXC)',
    'Additional resources': 'Additional Resources',
}


def document_projection(raw: bytes) -> dict:
    """Review GKI instructions, including qualifiers/links, independently of legacy prose.

    Only the explicitly legacy sections and legacy support rows are excluded.
    Everything else remains reviewed text, with whitespace normalized. Only
    the historical and explicitly reviewed NAT6/MACVLAN text is accepted;
    heading aliases affect parsing, not the text covered by those digests.
    """
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as error:
        raise ContractError('DroidSpaces document is not UTF-8') from error
    sections = []
    relevant = []
    section = None
    legacy = False
    fence = None
    gki_blocks = []
    block = []
    for line in text.splitlines():
        if line.startswith('```') or line.startswith('~~~'):
            if not re.fullmatch(r'```(?:makefile|bash)?', line):
                raise ContractError('DroidSpaces ambiguous fence')
            if fence is None:
                fence = line
                block = []
            else:
                if line != '```':
                    raise ContractError('DroidSpaces malformed closing fence')
                if section in ('Configuring GKI Kernels', 'GKI kernels (5.4 and newer)'):
                    gki_blocks.append((fence, block))
                fence = None
        elif fence is not None:
            block.append(line)
        elif line.startswith('## '):
            section = DOCUMENT_HEADING_ALIASES.get(line[3:], line[3:])
            sections.append(section)
            legacy = False
        elif line in ('### Legacy Kernel Considerations (4.19 and below)',
                      '### Legacy kernel considerations (4.19 and below)'):
            if section != 'Nested Containers (Docker, Podman, LXC)' or legacy:
                raise ContractError('DroidSpaces ambiguous legacy heading')
            legacy = True
        elif re.match(r'^#{1,3} ', line):
            # Sibling and ancestor headings end the legacy subsection.
            legacy = False
        if section in ('Configuring Non-GKI Kernels (Legacy Kernels)',
                       'Non-GKI kernels (3.18 to 4.19)') or legacy:
            continue
        if section == 'Recommended Kernel Versions' and re.match(r'^\| (?:3\.18|4\.4 - 4\.19) \|', line):
            continue
        if section == 'Which kernel version to aim for' and re.match(r'^\| (?:3\.10 to 3\.18|4\.4 to 4\.19) \|', line):
            continue
        relevant.append(' '.join(line.split()))
    if fence is not None or sections not in ([
            'Overview', 'Configuring Non-GKI Kernels (Legacy Kernels)',
            'Configuring GKI Kernels', 'Testing Your Kernel',
            'Recommended Kernel Versions', 'Nested Containers (Docker, Podman, LXC)',
            'Additional Resources'], [
            'Non-GKI kernels (3.18 to 4.19)', 'GKI kernels (5.4 and newer)',
            'What the check looks for', 'Which kernel version to aim for', 'Where to ask']):
        raise ContractError('DroidSpaces missing/duplicate/ambiguous heading or fence')
    if [kind for kind, _ in gki_blocks] != ['```bash', '```makefile']:
        raise ContractError('DroidSpaces GKI configuration block is ambiguous')
    groups = {name: [] for name in GROUP_ORDER}
    group = GROUP_ORDER[0]
    seen = set()
    boundaries = 0
    for line in gki_blocks[1][1]:
        if line == '# --- Below configs are optional but recommended ---':
            boundaries += 1
            group = GROUP_ORDER[1]
        elif line.startswith('CONFIG_'):
            match = re.fullmatch(r'(CONFIG_[A-Z0-9_]+)=y', line)
            if match is None or match[1] in seen:
                raise ContractError('DroidSpaces duplicate/config value changed')
            seen.add(match[1])
            groups[group].append(EXPECTED_SYMBOL_MAPPINGS.get(match[1], match[1]))
        elif line and not line.startswith('#'):
            raise ContractError('DroidSpaces ambiguous configuration instruction')
    groups = {name: sorted(values) for name, values in groups.items()}
    if boundaries != 1 or groups not in (EXPECTED_GROUPS, NAT6_GROUPS, MACVLAN_GROUPS):
        raise ContractError('DroidSpaces required/optional config groups changed')
    digest = hashlib.sha256('\n'.join(line for line in relevant if line).encode()).hexdigest()
    accepted = ({REVIEWED_MACVLAN_DOCUMENT_PROJECTION_SHA256,
                 REVIEWED_746A9E1E_DOCUMENT_PROJECTION_SHA256,
                 REVIEWED_8B625E11_DOCUMENT_PROJECTION_SHA256,
                 REVIEWED_6659B5B5_DOCUMENT_PROJECTION_SHA256} if groups == MACVLAN_GROUPS else
                {REVIEWED_NAT6_DOCUMENT_PROJECTION_SHA256} if groups == NAT6_GROUPS else
                {REVIEWED_DOCUMENT_PROJECTION_SHA256, REVIEWED_CURRENT_DOCUMENT_PROJECTION_SHA256})
    if digest not in accepted:
        raise ContractError('DroidSpaces reviewed GKI instructions/applicability changed: ' + digest)
    return reviewed_document_projection(groups)


def reviewed_document_projection(groups=None) -> dict:
    if groups is None:
        groups = EXPECTED_GROUPS
    if groups not in (EXPECTED_GROUPS, NAT6_GROUPS, MACVLAN_GROUPS):
        raise ContractError("DroidSpaces required/optional config groups changed")
    return json.loads(json.dumps(dict(schema_version=1,
        sha256=(REVIEWED_MACVLAN_DOCUMENT_PROJECTION_SHA256 if groups == MACVLAN_GROUPS else
                REVIEWED_NAT6_DOCUMENT_PROJECTION_SHA256 if groups == NAT6_GROUPS
                else REVIEWED_DOCUMENT_PROJECTION_SHA256), config_groups=groups,
        symbol_mappings=EXPECTED_SYMBOL_MAPPINGS, kmi_patch=EXPECTED_PATCH)))


def validate_document_identity(document: dict) -> None:
    if (not isinstance(document, dict) or set(document) != {'path', 'sha256'}
            or document.get('path') != EXPECTED_DOCUMENT['path']
            or re.fullmatch('[0-9a-f]{64}', str(document.get('sha256', ''))) is None):
        raise ContractError('DroidSpaces document identity changed')


def _load_refresh_tool():
    if __package__:
        from . import refresh_android15_6_6_components as module
    else:
        import refresh_android15_6_6_components as module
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
        "artifact_stem": f"gki-a15-{kernel_version}",
    }


def wild_build_epoch(data: dict, now: datetime | None = None) -> int:
    """Wild's patch month, or the current UTC month for a custom LTS build."""
    month = data.get("os_patch_level")
    if month is None or month == "lts":
        month = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m")
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}", str(month)) is None:
        raise ContractError("Wild patch-level month is malformed")
    try:
        return int(datetime.strptime(month + "-05 04:20", "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp())
    except ValueError as error:
        raise ContractError("Wild patch-level month is malformed") from error


def verify_compiled_calibration(data: dict, raw_config: bytes) -> None:
    """Freeze binds the exact embedded config; pending runs only emit calibration."""
    try:
        from . import bakasu_contract
    except ImportError:
        import bakasu_contract
    try:
        state = bakasu_contract.calibration_state(data)
    except ValueError as error:
        raise ContractError(str(error)) from error
    if (state == 'frozen' and hashlib.sha256(raw_config).hexdigest() !=
            data['candidate_calibration']['expected_compiled_config_sha256']):
        raise ContractError('compiled config differs from frozen Baka calibration')


def verify_release_config(data: dict, symbols: dict) -> None:
    if (symbols.get("CONFIG_LOCALVERSION") != '"-4k"'
            or data["page_size_kib"] != 4
            or symbols.get("CONFIG_ARM64_4K_PAGES") != "y"
            or any(symbols.get(key) == "y" for key in
                   ("CONFIG_ARM64_16K_PAGES", "CONFIG_ARM64_64K_PAGES"))):
        raise ContractError("release localversion/page-size config mismatch")


def prepared_common_head(data: dict, common: pathlib.Path) -> str:
    def git(*args):
        return subprocess.check_output(["git", "-C", str(common), *args], text=True).strip()
    head = git("rev-parse", "HEAD")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ContractError("prepared common source is dirty")
    makefile = (common / "Makefile").read_text()
    for key, expected in zip(("VERSION", "PATCHLEVEL", "SUBLEVEL"), data["kernel_version"].split(".")):
        if re.findall(rf"^{key}\s*=\s*(\d+)\s*$", makefile, re.M) != [expected]:
            raise ContractError("prepared source kernel version mismatch")
    if re.findall(r"^EXTRAVERSION[ \t]*=[ \t]*(.*)$", makefile, re.M) != [""]:
        raise ContractError("prepared source EXTRAVERSION mismatch")
    build_config = (common / "build.config.common").read_text()
    for key, expected in (("BRANCH", "android15-6.6"), ("KMI_GENERATION", str(data["kmi_generation"]))):
        if re.findall(rf"^{key}=(.*)$", build_config, re.M) != [expected]:
            raise ContractError("prepared source Android/KMI identity mismatch")
    return head


def observed_build_identity(data: dict, release: str, build_epoch: int, repository_commit: str) -> dict:
    if release != data["build_identity"]["kernel_release"]:
        raise ContractError("kernel release does not match Wild identity")
    if type(build_epoch) is not int or build_epoch <= 0:
        raise ContractError("Wild build epoch is malformed")
    instant = datetime.fromtimestamp(build_epoch, timezone.utc)
    if build_epoch != wild_build_epoch(data, instant):
        raise ContractError("Wild build epoch does not match fifth-day 04:20 UTC rule")
    return {
        **data["build_identity"],
        "build_epoch": build_epoch,
        "repository_commit": repository_commit,
        "selected_head_commit": data["selected_head_commit"],
        "official_toolchain": data["official_toolchain"],
        "lto_mode": data["build_profile"]["lto_mode"],
        "page_size_kib": data["page_size_kib"],
    }


def validate_observed_build_identity(data: dict, identity: dict) -> None:
    expected = observed_build_identity(data, identity.get("kernel_release"),
                                       identity.get("build_epoch"),
                                       identity.get("repository_commit"))
    if identity != expected or re.fullmatch(r"[0-9a-f]{40}", str(identity.get("repository_commit"))) is None:
        raise ContractError("observed build identity mismatch")


def verify_build_timestamp(banner: str, epoch: int) -> None:
    # Pinned Kleaf _setup_env.sh replaces the caller's timestamp with Toybox
    # `date -d @${SOURCE_DATE_EPOCH}` in C/UTC, whose day is space-padded.
    timestamp = datetime.fromtimestamp(epoch, timezone.utc).strftime("%a %b %e %H:%M:%S UTC %Y")
    if not banner.endswith(" " + timestamp):
        raise ContractError("kernel banner build timestamp mismatch")


def pending_calibration_source(data: dict) -> str:
    return _load_refresh_tool().pending_calibration_source(data)


def validate_target(data: dict, refresh_plan: dict | None = None, *, workspace=None) -> None:
    if not isinstance(data, dict):
        raise ContractError("target schema is malformed")
    if data.get("root_implementation") != "bakasu":
        raise ContractError("only pinned BakaSU profiles authorize current builds")
    try:
        from .bakasu_contract import validate_profile
    except ImportError:
        from bakasu_contract import validate_profile
    try:
        # Validate native Baka identity and every retained non-root field.
        validate_profile(data)
        _load_refresh_tool().validate_config(data)
        if refresh_plan is not None:
            refresh = _load_refresh_tool()
            pair = (refresh.nomount_contract.load_contract(workspace / '.github/config/nomount.json')
                    if workspace is not None else None)
            refresh.validate_plan(refresh_plan, data, applied=True, nomount=pair, workspace=workspace)
        return
    except (ValueError, KeyError, RuntimeError) as error:
        raise ContractError(str(error)) from error


def contract_requests(data: dict, refresh_plan: dict | None = None) -> list[tuple[str, str, str]]:
    validate_target(data, refresh_plan)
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
    if (checkout.is_symlink() or any(checkout.joinpath(*relative.parts[:i]).is_symlink()
                                  for i in range(1, len(relative.parts) + 1))
            or not path.is_file()):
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
    validate_document_identity(contract.get('document'))
    if contract.get('kmi_patch') != EXPECTED_PATCH:
        raise ContractError('DroidSpaces KMI patch identity changed')
    files = {
        "document": _verified_file(checkout, contract.get("document", {}), "DroidSpaces document"),
        "kmi_patch": _verified_file(checkout, contract.get("kmi_patch", {}), "DroidSpaces KMI patch"),
    }
    projection = document_projection(files['document'].read_bytes())
    if projection["config_groups"] != contract["config_groups"]:
        raise ContractError("DroidSpaces document/profile groups differ")
    return files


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


def load_target(path: pathlib.Path, refresh_plan: dict | None = None) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ContractError(f"unable to read target JSON: {error}") from error
    workspace = path.resolve().parents[2]
    validate_target(data, refresh_plan, workspace=workspace)
    try:
        from .bakasu_contract import workspace_profile
    except ImportError:
        from bakasu_contract import workspace_profile
    if data['kernelsu_identity'] != workspace_profile(workspace, 'android15')['kernelsu_identity']:
        raise ContractError('target differs from selected BakaSU source')
    return data


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--refresh-plan', type=pathlib.Path,
                        help='Validate a source-only candidate against its exact reviewed plan')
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
        refresh_plan = json.loads(args.refresh_plan.read_text()) if args.refresh_plan else None
        data = load_target(args.config, refresh_plan)
        if args.command == "requests":
            for group, symbol, value in contract_requests(data, refresh_plan):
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
