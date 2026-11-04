#!/usr/bin/env python3
"""Validate an identity-bound, but unauthenticated, BakaSU/SUSFS capture."""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys
from typing import Any

try:
    from . import bakasu_contract
except ImportError:
    import bakasu_contract


class ValidationError(RuntimeError):
    """Capture evidence is incomplete, inconsistent, or identity-mismatched."""


PROBE_COMMANDS = {
    "artifact_image": "sha256sum /data/local/tmp/Image",
    "uname": "uname -r",
    "kernelsu_version": "ksud version --raw",
    "susfs_support": "susfsd support",
    "susfs_version": "susfsd version",
    "susfs_variant": "susfsd variant",
    "susfs_features": "susfsd features",
    "manager_signature_rejection": "ksu-runtime-probe manager-signature-rejection --format=kv",
    "uid_lifecycle": "ksu-runtime-probe uid-lifecycle --format=kv",
    "safe_mode_recovery": "ksu-runtime-probe safe-mode-recovery --format=kv",
    "grant_revoke": "ksu-runtime-probe grant-revoke --format=kv",
    "boot_config_replay": "susfs-runtime-probe boot-config-replay --format=kv",
    "mount_namespace": "susfs-runtime-probe mount-namespace --format=kv",
}
MAX_CAPTURE_BYTES = 1024 * 1024
SHA256_RE = re.compile(r"[0-9a-f]{64}")
UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _load(path: pathlib.Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValidationError(f"invalid JSON evidence {path}: {error}") from error
    if not isinstance(value, dict):
        raise ValidationError(f"JSON evidence is not an object: {path}")
    return value


def _dig(value: dict[str, Any], *paths: tuple[str, ...]) -> Any:
    for path in paths:
        current: Any = value
        for key in path:
            if not isinstance(current, dict) or key not in current:
                break
            current = current[key]
        else:
            return current
    return None


def _expected(compiled: dict[str, Any], provenance: dict[str, Any]) -> dict[str, Any]:
    symbols = compiled.get("selected_symbols", {})
    for symbol in ("CONFIG_KSU", "CONFIG_KSU_SUSFS"):
        if not isinstance(symbols, dict) or symbols.get(symbol) != "y":
            raise ValidationError(f"compiled root contract is not built-in: {symbol}")
    image_sha256 = _dig(provenance, ("normal_image_sha256",), ("payloads", "Image", "sha256"))
    kernel_release = _dig(provenance, ("build_identity", "kernel_release"), ("embedded_versions", "Image")) or compiled.get("kernel_release")
    ksu_version = _dig(provenance, ("dependencies", "kernelsu_version"), ("component_identities", "BakaSU", "identity", "version"))
    ksu_tag = _dig(provenance, ("dependencies", "kernelsu_tag"), ("component_identities", "BakaSU", "identity", "tag"))
    susfs_version = _dig(provenance, ("dependencies", "susfs_version"), ("component_identities", "SUSFS", "version"))
    family = "android15" if "normal_image_sha256" in provenance else "android12"
    try:
        identity = bakasu_contract.workspace_profile(
            pathlib.Path(__file__).resolve().parents[1], family)["kernelsu_identity"]
    except ValueError as error:
        raise ValidationError(f"provenance BakaSU identity mismatch: {error}") from error
    if (_dig(provenance, ("root_pin_integrity", "identity")) != identity
            or ksu_version != identity["version"] or ksu_tag != identity["tag"]):
        raise ValidationError("provenance BakaSU identity mismatch")
    if not isinstance(image_sha256, str) or SHA256_RE.fullmatch(image_sha256) is None:
        raise ValidationError("provenance Image SHA-256 is absent or malformed")
    if not isinstance(kernel_release, str) or not kernel_release or "\n" in kernel_release:
        raise ValidationError("provenance kernel release is absent")
    if not isinstance(ksu_version, int) or isinstance(ksu_version, bool) or ksu_version <= 0:
        raise ValidationError("provenance KernelSU version is absent")
    if not isinstance(ksu_tag, str) or not ksu_tag:
        raise ValidationError("provenance KernelSU tag is absent")
    if not isinstance(susfs_version, str) or not susfs_version:
        raise ValidationError("provenance SUSFS version is absent")
    config_sha = compiled.get("config_sha256")
    if not isinstance(config_sha, str) or SHA256_RE.fullmatch(config_sha) is None:
        raise ValidationError("compiled config SHA-256 is absent or malformed")
    return {
        "image_sha256": image_sha256,
        "kernel_release": kernel_release,
        "kernelsu_version": ksu_version,
        "kernelsu_tag": ksu_tag,
        "susfs_version": susfs_version,
        "compiled_config_sha256": config_sha,
    }


def build_template(compiled_config_path: pathlib.Path, provenance_path: pathlib.Path) -> dict[str, Any]:
    expected = _expected(_load(compiled_config_path), _load(provenance_path))
    return {
        "schema_version": 3,
        "status": "not-collected",
        "evidence_policy": {
            "level": "structured ordinary-file capture",
            "ordinary_files_authenticated": False,
            "runtime_behavior_proven": False,
            "boot_is_not_feature_proof": True,
            "self_asserted_result_markers_accepted": False,
            "limitation": "Hashes detect mutation inside the supplied capture; ordinary files do not authenticate device origin or prove runtime behavior.",
        },
        "artifact": {
            "expected_image_sha256": expected["image_sha256"],
            "expected_kernel_release": expected["kernel_release"],
            "expected_compiled_config_sha256": expected["compiled_config_sha256"],
        },
        "kernelsu": {"expected_version": expected["kernelsu_version"], "expected_tag": expected["kernelsu_tag"]},
        "susfs": {"expected_version": expected["susfs_version"], "expected_variant": "GKI"},
        "capture_manifest_contract": {
            "schema_version": 1,
            "commands": PROBE_COMMANDS,
            "required_bindings": ["device identity", "boot ID", "boot-scoped sequence", "Image SHA-256", "uname", "raw stdout/stderr SHA-256", "exit status"],
        },
    }


def _exact_keys(value: Any, expected: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != expected:
        raise ValidationError(f"capture manifest {label} schema is invalid")
    return value


def _safe_root(supplied: pathlib.Path) -> pathlib.Path:
    try:
        if supplied.is_symlink():
            raise ValidationError("runtime evidence root is a symlink")
        supplied.lstat()
        root = supplied.resolve(strict=True)
    except OSError as error:
        raise ValidationError(f"runtime evidence path is invalid: {error}") from error
    if not root.is_dir():
        raise ValidationError("runtime evidence path is not a real directory")
    return root


def _read_capture(root_path: pathlib.Path) -> tuple[dict[str, Any], dict[str, bytes], str]:
    root = _safe_root(root_path)
    manifest_path = root / "capture-manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValidationError("capture manifest is missing or unsafe")
    manifest_bytes = manifest_path.read_bytes()
    if not manifest_bytes or len(manifest_bytes) > MAX_CAPTURE_BYTES:
        raise ValidationError("capture manifest size is invalid")
    manifest = _load(manifest_path)
    _exact_keys(manifest, {"schema_version", "capture_authentication", "device", "boot", "artifact", "probes"}, "top-level")
    if manifest["schema_version"] != 1 or manifest["capture_authentication"] != "ordinary-files-unauthenticated":
        raise ValidationError("capture manifest authentication contract is invalid")
    device = _exact_keys(manifest["device"], {"serial", "product", "build_fingerprint"}, "device")
    if any(not isinstance(device[key], str) or not device[key] or len(device[key]) > 512 or "\n" in device[key] for key in device):
        raise ValidationError("capture manifest device identity is invalid")
    boot = _exact_keys(manifest["boot"], {"boot_id", "sequence_scope", "uname_r"}, "boot")
    if UUID_RE.fullmatch(str(boot["boot_id"])) is None or boot["sequence_scope"] != "boot" or not isinstance(boot["uname_r"], str) or not boot["uname_r"]:
        raise ValidationError("capture manifest boot identity is invalid")
    artifact = _exact_keys(manifest["artifact"], {"image_sha256"}, "artifact")
    if not isinstance(artifact["image_sha256"], str) or SHA256_RE.fullmatch(artifact["image_sha256"]) is None:
        raise ValidationError("capture manifest Image SHA-256 is invalid")
    probes = manifest["probes"]
    if not isinstance(probes, list) or len(probes) != len(PROBE_COMMANDS):
        raise ValidationError("capture manifest probe set is invalid")
    raw: dict[str, bytes] = {}
    expected_files = {"capture-manifest.json"}
    for sequence, (entry, (probe_id, command)) in enumerate(zip(probes, PROBE_COMMANDS.items()), 1):
        record = _exact_keys(entry, {"id", "command", "stdout_file", "stderr_file", "stdout_sha256", "stderr_sha256", "exit_status", "sequence", "boot_id"}, f"probe {probe_id}")
        if record["id"] != probe_id or record["command"] != command:
            raise ValidationError(f"capture manifest probe command mismatch: {probe_id}")
        if record["sequence"] != sequence or record["boot_id"] != boot["boot_id"]:
            raise ValidationError(f"capture manifest boot-scoped sequence mismatch: {probe_id}")
        if not isinstance(record["exit_status"], int) or isinstance(record["exit_status"], bool) or record["exit_status"] != 0:
            raise ValidationError(f"capture manifest exit status is invalid: {probe_id}")
        for stream in ("stdout", "stderr"):
            file_name = record[f"{stream}_file"]
            expected_name = f"{probe_id}.{stream}"
            if file_name != expected_name:
                raise ValidationError(f"capture manifest raw file binding is invalid: {probe_id} {stream}")
            path = root / file_name
            expected_files.add(file_name)
            if path.is_symlink() or not path.is_file():
                raise ValidationError(f"capture raw file is missing or unsafe: {file_name}")
            data = path.read_bytes()
            if len(data) > MAX_CAPTURE_BYTES or (stream == "stdout" and not data):
                raise ValidationError(f"capture raw file size is invalid: {file_name}")
            digest = hashlib.sha256(data).hexdigest()
            if not isinstance(record[f"{stream}_sha256"], str) or digest != record[f"{stream}_sha256"]:
                raise ValidationError(f"capture raw file SHA-256 mismatch: {file_name}")
            raw[file_name] = data
    actual_files = {path.name for path in root.iterdir()}
    if actual_files != expected_files:
        raise ValidationError(f"runtime evidence file set mismatch: missing={sorted(expected_files-actual_files)} extra={sorted(actual_files-expected_files)}")
    return manifest, raw, hashlib.sha256(manifest_bytes).hexdigest()


def _text(raw: dict[str, bytes], probe_id: str) -> str:
    try:
        stderr = raw[f"{probe_id}.stderr"].decode("utf-8")
        stdout = raw[f"{probe_id}.stdout"].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError(f"capture output is not UTF-8: {probe_id}") from error
    if stderr:
        raise ValidationError(f"capture probe stderr is not empty: {probe_id}")
    return stdout


def _kv(text: str, expected: set[str], probe_id: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line or "=" not in line:
            raise ValidationError(f"capture probe output is malformed: {probe_id}")
        key, value = line.split("=", 1)
        if key in values or not value:
            raise ValidationError(f"capture probe output has duplicate/empty field: {probe_id}")
        values[key] = value
    if set(values) != expected:
        raise ValidationError(f"capture probe output schema is invalid: {probe_id}")
    return values


def validate_evidence(compiled_config_path: pathlib.Path, provenance_path: pathlib.Path, evidence_directory: pathlib.Path) -> dict[str, Any]:
    template = build_template(compiled_config_path, provenance_path)
    artifact = template["artifact"]
    manifest, raw, manifest_sha = _read_capture(evidence_directory)
    if manifest["artifact"]["image_sha256"] != artifact["expected_image_sha256"]:
        raise ValidationError("capture manifest Image SHA-256 does not match built Image")
    if manifest["boot"]["uname_r"] != artifact["expected_kernel_release"]:
        raise ValidationError("capture manifest uname does not match built Image")
    image_line = _text(raw, "artifact_image").strip()
    if image_line != f'{artifact["expected_image_sha256"]}  /data/local/tmp/Image':
        raise ValidationError("captured Image SHA-256 output does not match built Image")
    if _text(raw, "uname").strip() != artifact["expected_kernel_release"]:
        raise ValidationError("captured uname output does not match built Image")
    ksu = _kv(_text(raw, "kernelsu_version"), {"version_code", "version_tag"}, "kernelsu_version")
    if ksu != {"version_code": str(template["kernelsu"]["expected_version"]), "version_tag": template["kernelsu"]["expected_tag"]}:
        raise ValidationError("captured KernelSU identity does not match build evidence")
    if _text(raw, "susfs_support").strip() != "Supported":
        raise ValidationError("captured SUSFS support observation is not Supported")
    if _text(raw, "susfs_version").strip() != template["susfs"]["expected_version"]:
        raise ValidationError("captured SUSFS version does not match build evidence")
    if _text(raw, "susfs_variant").strip() != "GKI":
        raise ValidationError("captured SUSFS variant is not GKI")
    features = [line for line in _text(raw, "susfs_features").splitlines() if line]
    if not features or len(features) != len(set(features)):
        raise ValidationError("captured SUSFS features are empty or duplicated")
    manager = _kv(_text(raw, "manager_signature_rejection"), {"package_sha256", "manager_exit_status", "authorization"}, "manager_signature_rejection")
    if SHA256_RE.fullmatch(manager["package_sha256"]) is None or manager["manager_exit_status"] != "1" or manager["authorization"] != "denied":
        raise ValidationError("manager signature observation is inconsistent")
    uid = _kv(_text(raw, "uid_lifecycle"), {"old_uid", "new_uid", "allowlist_after_uninstall", "uid_reuse_authorized"}, "uid_lifecycle")
    if not uid["old_uid"].isdigit() or not uid["new_uid"].isdigit() or uid["old_uid"] == uid["new_uid"] or uid["allowlist_after_uninstall"] != "absent" or uid["uid_reuse_authorized"] != "0":
        raise ValidationError("UID lifecycle observation is inconsistent")
    safe = _kv(_text(raw, "safe_mode_recovery"), {"boot_id_before", "boot_id_after", "kernelsu_safe_mode_detected", "modules_disabled"}, "safe_mode_recovery")
    if UUID_RE.fullmatch(safe["boot_id_before"]) is None or safe["boot_id_after"] != manifest["boot"]["boot_id"] or safe["boot_id_before"] == safe["boot_id_after"] or safe["kernelsu_safe_mode_detected"] != "1" or safe["modules_disabled"] != "1":
        raise ValidationError("safe-mode reboot observation is inconsistent")
    expected_observations = {
        "grant_revoke": ({"grant_exit_status", "revoke_exit_status", "post_revoke_authorized"}, {"grant_exit_status": "0", "revoke_exit_status": "0", "post_revoke_authorized": "0"}),
        "boot_config_replay": ({"replay_exit_status", "configuration_applied"}, {"replay_exit_status": "0", "configuration_applied": "1"}),
        "mount_namespace": ({"probe_exit_status", "global_mount_visible"}, {"probe_exit_status": "0", "global_mount_visible": "0"}),
    }
    for probe_id, (keys, expected) in expected_observations.items():
        if _kv(_text(raw, probe_id), keys, probe_id) != expected:
            raise ValidationError(f"{probe_id} observation is inconsistent")
    return {
        "schema_version": 3,
        "status": "consistent-unauthenticated-capture",
        "authenticated": False,
        "runtime_behavior_proven": False,
        "evidence_limitation": "Ordinary supplied files and hashes are internally consistent but do not authenticate device origin or prove runtime behavior.",
        "artifact": {"image_sha256": artifact["expected_image_sha256"], "kernel_release": artifact["expected_kernel_release"], "compiled_config_sha256": artifact["expected_compiled_config_sha256"]},
        "device": manifest["device"],
        "boot": manifest["boot"],
        "observations": {"kernelsu": {"version": int(ksu["version_code"]), "tag": ksu["version_tag"]}, "susfs": {"version": template["susfs"]["expected_version"], "variant": "GKI", "features": features}, "capture_consistency": "all structured observations matched expected values"},
        "capture_manifest_sha256": manifest_sha,
        "capture_files": {name: {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)} for name, data in sorted(raw.items())},
    }


def _write_new(path: pathlib.Path, value: dict[str, Any]) -> None:
    if path.exists() or path.is_symlink():
        raise ValidationError(f"refusing to overwrite runtime evidence: {path}")
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    template = commands.add_parser("template")
    template.add_argument("compiled_config", type=pathlib.Path)
    template.add_argument("provenance", type=pathlib.Path)
    template.add_argument("output", type=pathlib.Path)
    validate = commands.add_parser("validate")
    validate.add_argument("compiled_config", type=pathlib.Path)
    validate.add_argument("provenance", type=pathlib.Path)
    validate.add_argument("evidence_directory", type=pathlib.Path)
    validate.add_argument("output", type=pathlib.Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        result = build_template(args.compiled_config, args.provenance) if args.command == "template" else validate_evidence(args.compiled_config, args.provenance, args.evidence_directory)
        _write_new(args.output, result)
    except (ValidationError, FileNotFoundError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
