#!/usr/bin/env python3
"""Verify pinned Baseband Guard source and unauthenticated capture consistency."""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import subprocess
import sys
from typing import Any


class ContractError(RuntimeError):
    """Baseband Guard source or capture evidence violates the contract."""


AUDITED_FILES = ("Makefile", "Kconfig", "baseband_guard.h", "baseband_guard.c", "blkdev_helper.c")
PROBE_COMMANDS = {
    "artifact_image": "sha256sum /data/local/tmp/Image",
    "uname": "uname -r",
    "boot_flash": "bbg-runtime-probe boot-flash --format=kv",
    "recovery_flash": "bbg-runtime-probe recovery-flash --format=kv",
    "ota_update": "bbg-runtime-probe ota-update --format=kv",
    "dynamic_partition": "bbg-runtime-probe dynamic-partition-maintenance --format=kv",
    "fsck": "bbg-runtime-probe fsck --format=kv",
    "zram_mkswap": "bbg-runtime-probe zram-mkswap --format=kv",
    "critical_partition_deny": "bbg-runtime-probe critical-partition-deny --format=kv",
    "whole_disk_deny": "bbg-runtime-probe whole-disk-deny --format=kv",
    "destructive_ioctl_deny": "bbg-runtime-probe destructive-ioctl-deny --format=kv",
    "adversarial_bypass": "bbg-runtime-probe adversarial-bypass --format=kv",
}
MAX_RUNTIME_EVIDENCE_BYTES = 1024 * 1024
SHA256_RE = re.compile(r"[0-9a-f]{64}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _load(path: pathlib.Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ContractError(f"invalid JSON evidence {path}: {error}") from error
    if not isinstance(value, dict):
        raise ContractError(f"JSON evidence is not an object: {path}")
    return value


def _safe_root(supplied: pathlib.Path, label: str) -> pathlib.Path:
    try:
        if supplied.is_symlink():
            raise ContractError(f"{label} root is a symlink")
        supplied.lstat()
        root = supplied.resolve(strict=True)
    except OSError as error:
        raise ContractError(f"{label} path is invalid: {error}") from error
    if not root.is_dir():
        raise ContractError(f"{label} path is not a real directory")
    return root


def _read(root: pathlib.Path, name: str) -> str:
    path = root / name
    if path.is_symlink() or not path.is_file():
        raise ContractError(f"Baseband Guard source file is missing or unsafe: {name}")
    return path.read_text(encoding="utf-8")


def _sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _config_block(kconfig: str, name: str) -> str:
    match = re.search(rf"(?ms)^config\s+{re.escape(name)}\s*$\n(.*?)(?=^config\s+|^endmenu\s*$|\Z)", kconfig)
    if match is None:
        raise ContractError(f"Baseband Guard Kconfig entry is absent: {name}")
    return match.group(1)


def verify_source(source_root: pathlib.Path, expected_commit: str, verify_git: bool = True) -> dict[str, Any]:
    source_root = _safe_root(source_root, "Baseband Guard source")
    if COMMIT_RE.fullmatch(expected_commit) is None:
        raise ContractError("Baseband Guard expected commit is malformed")
    audited_blobs: dict[str, str] = {}
    if verify_git:
        try:
            observed = subprocess.check_output(["git", "-C", str(source_root), "rev-parse", "HEAD"], text=True).strip()
            status = subprocess.check_output(["git", "-C", str(source_root), "status", "--porcelain", "--untracked-files=all"], text=True)
        except (OSError, subprocess.CalledProcessError) as error:
            raise ContractError("Baseband Guard source is not an exact Git checkout") from error
        if observed != expected_commit:
            raise ContractError(f"Baseband Guard source commit mismatch: {observed} != {expected_commit}")
        if status:
            raise ContractError("Baseband Guard source checkout is dirty")
        for name in AUDITED_FILES:
            try:
                expected_blob = subprocess.check_output(["git", "-C", str(source_root), "rev-parse", f"{expected_commit}:{name}"], text=True).strip()
                actual_blob = subprocess.check_output(["git", "-C", str(source_root), "hash-object", str(source_root / name)], text=True).strip()
            except (OSError, subprocess.CalledProcessError) as error:
                raise ContractError(f"Baseband Guard pinned blob lookup failed: {name}") from error
            if COMMIT_RE.fullmatch(expected_blob) is None or actual_blob != expected_blob:
                raise ContractError(f"Baseband Guard working-tree blob differs from pinned commit: {name}")
            audited_blobs[name] = actual_blob
    else:
        for name in AUDITED_FILES:
            data = (source_root / name).read_bytes()
            header = f"blob {len(data)}\0".encode()
            audited_blobs[name] = hashlib.sha1(header + data).hexdigest()

    kconfig = _read(source_root, "Kconfig")
    header = _read(source_root, "baseband_guard.h")
    guard = _read(source_root, "baseband_guard.c")
    helper = _read(source_root, "blkdev_helper.c")
    _read(source_root, "Makefile")
    for name, expected in {"BBG": "y", "BBG_BLOCK_BOOT": "n", "BBG_BLOCK_RECOVERY": "n"}.items():
        defaults = re.findall(r"(?m)^\s*default\s+([yn])\s*$", _config_block(kconfig, name))
        if defaults != [expected]:
            raise ContractError(f"Baseband Guard {name} default is {defaults or ['absent']}, expected {expected}")
    for marker in ("#ifndef CONFIG_BBG_BLOCK_BOOT", '"boot", "init_boot"', '"vendor_boot", "vendor_kernel_boot"', '"dtbo"', '"userdata", "cache", "metadata", "misc"', '"vbmeta", "vbmeta_system", "vbmeta_vendor"', "#ifndef CONFIG_BBG_BLOCK_RECOVERY", '"recovery"'):
        if header.count(marker) != 1:
            raise ContractError(f"Baseband Guard allowlist marker is absent or ambiguous: {marker}")
    zram_marker = 'bbg_is_named_device(dev, "zram")'
    deny_marker = 'deny("write to protected partition"'
    if guard.count(zram_marker) != 1 or guard.count("reverse_allow_match_and_cache(inode->i_rdev)") < 1 or guard.count(deny_marker) != 1 or guard.index(zram_marker) > guard.index(deny_marker):
        raise ContractError("Baseband Guard zram/allow-before-deny path is absent")
    for marker in ("case BLKDISCARD:", "case BLKSECDISCARD:", "case BLKZEROOUT:", 'deny("destructive ioctl on protected partition"'):
        if guard.count(marker) != 1:
            raise ContractError(f"Baseband Guard destructive-I/O marker is absent: {marker}")
    for marker in ("partition_len != base_len + suffix_len", "!memcmp(partition_name, base_name, base_len)", "!memcmp(partition_name + base_len, suffix, suffix_len)", "name_len == allowed_len", 'allowed, "_a"', 'allowed, "_b"'):
        if helper.count(marker) < 1:
            raise ContractError(f"Baseband Guard exact partition marker is absent: {marker}")
    report = {
        "schema_version": 2,
        "status": "source-contract-satisfied",
        "evidence_level": "exact-pinned-clean-git-source",
        "source_commit": expected_commit,
        "source_files": {name: _sha256(source_root / name) for name in AUDITED_FILES},
        "source_blobs": audited_blobs,
        "zram_allowlist_before_deny": True,
        "boot_partition_policy": "allowed-by-default",
        "recovery_partition_policy": "allowed-by-default",
        "partition_matching": "exact-with-ab-slot-suffix",
        "whole_disk_default": "protected",
        "destructive_ioctl_policy": "protected",
        "runtime_validated": False,
    }
    validate_source_report(report)
    return report


def validate_source_report(report: dict[str, Any]) -> None:
    expected_keys = {"schema_version", "status", "evidence_level", "source_commit", "source_files", "source_blobs", "zram_allowlist_before_deny", "boot_partition_policy", "recovery_partition_policy", "partition_matching", "whole_disk_default", "destructive_ioctl_policy", "runtime_validated"}
    if not isinstance(report, dict) or set(report) != expected_keys:
        raise ContractError("Baseband Guard source report schema is invalid")
    expected_values = {
        "schema_version": 2,
        "status": "source-contract-satisfied",
        "evidence_level": "exact-pinned-clean-git-source",
        "zram_allowlist_before_deny": True,
        "boot_partition_policy": "allowed-by-default",
        "recovery_partition_policy": "allowed-by-default",
        "partition_matching": "exact-with-ab-slot-suffix",
        "whole_disk_default": "protected",
        "destructive_ioctl_policy": "protected",
        "runtime_validated": False,
    }
    if any(report.get(key) != value or type(report.get(key)) is not type(value) for key, value in expected_values.items()):
        raise ContractError("Baseband Guard source report policy values are invalid")
    if not isinstance(report["source_commit"], str) or COMMIT_RE.fullmatch(report["source_commit"]) is None:
        raise ContractError("Baseband Guard source report commit is invalid")
    for field, regex in (("source_files", SHA256_RE), ("source_blobs", COMMIT_RE)):
        records = report[field]
        if not isinstance(records, dict) or set(records) != set(AUDITED_FILES) or any(not isinstance(value, str) or regex.fullmatch(value) is None for value in records.values()):
            raise ContractError(f"Baseband Guard source report {field} is invalid")


def _artifact_identity(compiled: dict[str, Any], provenance: dict[str, Any]) -> dict[str, str]:
    if not isinstance(compiled.get("selected_symbols"), dict) or compiled["selected_symbols"].get("CONFIG_BBG") != "y":
        raise ContractError("compiled CONFIG_BBG is not built-in y")
    image_sha256 = provenance.get("normal_image_sha256") or provenance.get("payloads", {}).get("Image", {}).get("sha256")
    kernel_release = provenance.get("build_identity", {}).get("kernel_release") or provenance.get("embedded_versions", {}).get("Image")
    source_commit = provenance.get("dependencies", {}).get("baseband_guard") or provenance.get("component_identities", {}).get("Baseband-guard", {}).get("source_commit") or provenance.get("dependencies", {}).get("Baseband-guard", {}).get("commit")
    if not isinstance(image_sha256, str) or SHA256_RE.fullmatch(image_sha256) is None:
        raise ContractError("Baseband Guard runtime Image SHA-256 is absent")
    if not isinstance(kernel_release, str) or not kernel_release or "\n" in kernel_release:
        raise ContractError("Baseband Guard runtime kernel release is absent")
    if not isinstance(source_commit, str) or COMMIT_RE.fullmatch(source_commit) is None:
        raise ContractError("Baseband Guard provenance source commit is absent")
    return {"image_sha256": image_sha256, "kernel_release": kernel_release, "source_commit": source_commit}


def build_runtime_template(compiled_config_path: pathlib.Path, provenance_path: pathlib.Path, source_report: dict[str, Any]) -> dict[str, Any]:
    validate_source_report(source_report)
    identity = _artifact_identity(_load(compiled_config_path), _load(provenance_path))
    if source_report["source_commit"] != identity["source_commit"]:
        raise ContractError("Baseband Guard source commit does not match provenance")
    return {
        "schema_version": 3,
        "status": "not-collected",
        "source_commit": source_report["source_commit"],
        "artifact": {"expected_image_sha256": identity["image_sha256"], "expected_kernel_release": identity["kernel_release"]},
        "evidence_policy": {
            "ordinary_files_authenticated": False,
            "runtime_behavior_proven": False,
            "self_asserted_result_markers_accepted": False,
            "limitation": "Hashes detect mutation inside the supplied capture; ordinary files do not authenticate device origin or prove runtime behavior.",
        },
        "capture_manifest_contract": {"schema_version": 1, "commands": PROBE_COMMANDS, "required_bindings": ["device identity", "boot ID", "boot-scoped sequence", "Image SHA-256", "uname", "raw stdout/stderr SHA-256", "exit status"]},
    }


def _exact_keys(value: Any, expected: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != expected:
        raise ContractError(f"Baseband Guard capture manifest {label} schema is invalid")
    return value


def _read_runtime_directory(root_path: pathlib.Path) -> tuple[dict[str, Any], dict[str, bytes], str]:
    root = _safe_root(root_path, "Baseband Guard runtime evidence")
    manifest_path = root / "capture-manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ContractError("Baseband Guard capture manifest is missing or unsafe")
    manifest_bytes = manifest_path.read_bytes()
    manifest = _load(manifest_path)
    _exact_keys(manifest, {"schema_version", "capture_authentication", "device", "boot", "artifact", "probes"}, "top-level")
    if manifest["schema_version"] != 1 or manifest["capture_authentication"] != "ordinary-files-unauthenticated":
        raise ContractError("Baseband Guard capture authentication contract is invalid")
    device = _exact_keys(manifest["device"], {"serial", "product", "build_fingerprint"}, "device")
    if any(not isinstance(value, str) or not value or len(value) > 512 or "\n" in value for value in device.values()):
        raise ContractError("Baseband Guard capture device identity is invalid")
    boot = _exact_keys(manifest["boot"], {"boot_id", "sequence_scope", "uname_r"}, "boot")
    if UUID_RE.fullmatch(str(boot["boot_id"])) is None or boot["sequence_scope"] != "boot" or not isinstance(boot["uname_r"], str) or not boot["uname_r"]:
        raise ContractError("Baseband Guard capture boot identity is invalid")
    artifact = _exact_keys(manifest["artifact"], {"image_sha256"}, "artifact")
    if not isinstance(artifact["image_sha256"], str) or SHA256_RE.fullmatch(artifact["image_sha256"]) is None:
        raise ContractError("Baseband Guard capture Image SHA-256 is invalid")
    probes = manifest["probes"]
    if not isinstance(probes, list) or len(probes) != len(PROBE_COMMANDS):
        raise ContractError("Baseband Guard capture probe set is invalid")
    raw: dict[str, bytes] = {}
    expected_files = {"capture-manifest.json"}
    for sequence, (entry, (probe_id, command)) in enumerate(zip(probes, PROBE_COMMANDS.items()), 1):
        record = _exact_keys(entry, {"id", "command", "stdout_file", "stderr_file", "stdout_sha256", "stderr_sha256", "exit_status", "sequence", "boot_id"}, f"probe {probe_id}")
        if record["id"] != probe_id or record["command"] != command:
            raise ContractError(f"Baseband Guard capture probe command mismatch: {probe_id}")
        if record["sequence"] != sequence or record["boot_id"] != boot["boot_id"]:
            raise ContractError(f"Baseband Guard boot-scoped sequence mismatch: {probe_id}")
        if not isinstance(record["exit_status"], int) or isinstance(record["exit_status"], bool) or record["exit_status"] != 0:
            raise ContractError(f"Baseband Guard capture exit status is invalid: {probe_id}")
        for stream in ("stdout", "stderr"):
            name = record[f"{stream}_file"]
            if name != f"{probe_id}.{stream}":
                raise ContractError(f"Baseband Guard capture raw file binding is invalid: {probe_id}")
            path = root / name
            expected_files.add(name)
            if path.is_symlink() or not path.is_file():
                raise ContractError(f"Baseband Guard capture raw file is unsafe: {name}")
            data = path.read_bytes()
            if len(data) > MAX_RUNTIME_EVIDENCE_BYTES or (stream == "stdout" and not data):
                raise ContractError(f"Baseband Guard capture raw file size is invalid: {name}")
            if hashlib.sha256(data).hexdigest() != record[f"{stream}_sha256"]:
                raise ContractError(f"Baseband Guard capture raw file SHA-256 mismatch: {name}")
            raw[name] = data
    actual_files = {path.name for path in root.iterdir()}
    if actual_files != expected_files:
        raise ContractError(f"Baseband Guard runtime evidence file set mismatch: missing={sorted(expected_files-actual_files)} extra={sorted(actual_files-expected_files)}")
    return manifest, raw, hashlib.sha256(manifest_bytes).hexdigest()


def _text(raw: dict[str, bytes], probe_id: str) -> str:
    try:
        stdout = raw[f"{probe_id}.stdout"].decode()
        stderr = raw[f"{probe_id}.stderr"].decode()
    except UnicodeDecodeError as error:
        raise ContractError(f"Baseband Guard capture output is not UTF-8: {probe_id}") from error
    if stderr:
        raise ContractError(f"Baseband Guard capture stderr is not empty: {probe_id}")
    return stdout


def _kv(text: str, expected: dict[str, str], probe_id: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line or "=" not in line:
            raise ContractError(f"Baseband Guard observation is malformed: {probe_id}")
        key, value = line.split("=", 1)
        if key in values or not value:
            raise ContractError(f"Baseband Guard observation has duplicate/empty field: {probe_id}")
        values[key] = value
    if values != expected:
        raise ContractError(f"Baseband Guard observation is inconsistent: {probe_id}")
    return values


def validate_runtime_evidence(compiled_config_path: pathlib.Path, provenance_path: pathlib.Path, source_report: dict[str, Any], evidence_directory: pathlib.Path) -> dict[str, Any]:
    template = build_runtime_template(compiled_config_path, provenance_path, source_report)
    artifact = template["artifact"]
    manifest, raw, manifest_sha = _read_runtime_directory(evidence_directory)
    if manifest["artifact"]["image_sha256"] != artifact["expected_image_sha256"] or manifest["boot"]["uname_r"] != artifact["expected_kernel_release"]:
        raise ContractError("Baseband Guard capture artifact identity mismatch")
    if _text(raw, "artifact_image").strip() != f'{artifact["expected_image_sha256"]}  /data/local/tmp/Image' or _text(raw, "uname").strip() != artifact["expected_kernel_release"]:
        raise ContractError("Baseband Guard raw artifact identity mismatch")
    expected = {
        "boot_flash": {"target": "boot", "operation": "flash", "exit_status": "0"},
        "recovery_flash": {"target": "recovery", "operation": "flash", "exit_status": "0"},
        "ota_update": {"operation": "ota-update", "exit_status": "0"},
        "dynamic_partition": {"operation": "dynamic-partition-maintenance", "exit_status": "0"},
        "fsck": {"operation": "fsck", "exit_status": "0"},
        "zram_mkswap": {"device": "/dev/block/zram0", "operation": "mkswap", "exit_status": "0"},
        "critical_partition_deny": {"target": "modem", "operation": "write", "exit_status": "1", "errno": "EPERM"},
        "whole_disk_deny": {"target": "whole-disk", "operation": "write", "exit_status": "1", "errno": "EPERM"},
        "destructive_ioctl_deny": {"target": "modem", "operation": "BLKDISCARD", "exit_status": "1", "errno": "EPERM"},
        "adversarial_bypass": {"target": "modem_a_alias", "operation": "bypass-write", "exit_status": "1", "errno": "EPERM"},
    }
    for probe_id, observation in expected.items():
        _kv(_text(raw, probe_id), observation, probe_id)
    return {
        "schema_version": 3,
        "status": "consistent-unauthenticated-capture",
        "authenticated": False,
        "runtime_behavior_proven": False,
        "evidence_limitation": "Ordinary supplied files and hashes are internally consistent but do not authenticate device origin or prove runtime behavior.",
        "source_commit": template["source_commit"],
        "artifact": artifact,
        "device": manifest["device"],
        "boot": manifest["boot"],
        "observations": {name: "internally-consistent" for name in expected},
        "capture_manifest_sha256": manifest_sha,
        "capture_files": {name: {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)} for name, data in sorted(raw.items())},
    }


def _write_new(path: pathlib.Path, value: dict[str, Any]) -> None:
    if path.exists() or path.is_symlink():
        raise ContractError(f"refusing to overwrite Baseband Guard evidence: {path}")
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    source = commands.add_parser("verify-source")
    source.add_argument("source", type=pathlib.Path)
    source.add_argument("expected_commit")
    source.add_argument("output", type=pathlib.Path)
    template = commands.add_parser("runtime-template")
    template.add_argument("compiled_config", type=pathlib.Path)
    template.add_argument("provenance", type=pathlib.Path)
    template.add_argument("source_report", type=pathlib.Path)
    template.add_argument("output", type=pathlib.Path)
    validate = commands.add_parser("validate-runtime")
    validate.add_argument("compiled_config", type=pathlib.Path)
    validate.add_argument("provenance", type=pathlib.Path)
    validate.add_argument("source_report", type=pathlib.Path)
    validate.add_argument("evidence_directory", type=pathlib.Path)
    validate.add_argument("output", type=pathlib.Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.command == "verify-source":
            result = verify_source(args.source, args.expected_commit)
        elif args.command == "runtime-template":
            result = build_runtime_template(args.compiled_config, args.provenance, _load(args.source_report))
        else:
            result = validate_runtime_evidence(args.compiled_config, args.provenance, _load(args.source_report), args.evidence_directory)
        _write_new(args.output, result)
    except (ContractError, FileNotFoundError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
