#!/usr/bin/env python3
"""Audit pstore config and an internally consistent unauthenticated capture."""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys
from typing import Any


class PstoreError(RuntimeError):
    """Pstore evidence is incomplete or identity-mismatched."""


CAPTURE_FILES = ("reserved-memory.map", "pstore-files.txt", "console-ramoops-0")
MAX_EVIDENCE_BYTES = 4 * 1024 * 1024
MAX_MAP_RANGES = 256
MAX_U64 = (1 << 64) - 1
SHA256_RE = re.compile(r"[0-9a-f]{64}")
UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9,._@+-]{0,127}")
HEX_RE = re.compile(r"0x[0-9a-fA-F]+")


def _load(path: pathlib.Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise PstoreError(f"invalid JSON evidence {path}: {error}") from error
    if not isinstance(value, dict):
        raise PstoreError(f"JSON evidence is not an object: {path}")
    return value


def _identity(compiled: dict[str, Any], provenance: dict[str, Any]) -> dict[str, str]:
    image_sha256 = provenance.get("normal_image_sha256") or provenance.get("payloads", {}).get("Image", {}).get("sha256")
    kernel_release = provenance.get("build_identity", {}).get("kernel_release") or provenance.get("embedded_versions", {}).get("Image")
    config_sha256 = compiled.get("config_sha256")
    if not isinstance(image_sha256, str) or SHA256_RE.fullmatch(image_sha256) is None:
        raise PstoreError("provenance Image SHA-256 is absent or malformed")
    if not isinstance(kernel_release, str) or not kernel_release or "\n" in kernel_release:
        raise PstoreError("provenance kernel release is absent")
    if not isinstance(config_sha256, str) or SHA256_RE.fullmatch(config_sha256) is None:
        raise PstoreError("compiled config SHA-256 is absent or malformed")
    return {"image_sha256": image_sha256, "kernel_release": kernel_release, "config_sha256": config_sha256}


def build_template(compiled_config_path: pathlib.Path, provenance_path: pathlib.Path) -> dict[str, Any]:
    compiled = _load(compiled_config_path)
    identity = _identity(compiled, _load(provenance_path))
    feature_audit = compiled.get("feature_audit")
    if not isinstance(feature_audit, dict) or not isinstance(feature_audit.get("pstore"), dict) or not isinstance(feature_audit.get("symbols"), dict):
        raise PstoreError("compiled pstore feature audit is absent")
    symbols = feature_audit["symbols"]
    compiled_state = feature_audit["pstore"].get("compiled_state")
    return {
        "schema_version": 3,
        "status": "not-collected" if compiled_state == "configured-built-in" else "compiled-gap",
        "evidence_policy": {
            "ordinary_files_authenticated": False,
            "runtime_behavior_proven": False,
            "self_asserted_nonoverlap_accepted": False,
            "limitation": "Hashes preserve capture consistency but ordinary files do not authenticate device origin or prove panic recovery behavior.",
        },
        "artifact": {"expected_image_sha256": identity["image_sha256"], "expected_kernel_release": identity["kernel_release"], "expected_compiled_config_sha256": identity["config_sha256"]},
        "compiled": {
            "state": compiled_state,
            "symbols": {key: symbols.get(key, "absent") for key in ("CONFIG_PSTORE", "CONFIG_PSTORE_RAM", "CONFIG_PSTORE_CONSOLE", "CONFIG_PSTORE_PMSG", "CONFIG_PSTORE_FTRACE", "CONFIG_ANDROID_RAM_CONSOLE", "CONFIG_ANDROID_RAM_CONSOLE_ENABLE_VERBOSE")},
            "runtime_available_claimed": False,
        },
        "capture_manifest_contract": {"schema_version": 1, "files": list(CAPTURE_FILES), "map_format": "NAME HEX_START HEX_SIZE; maximum 256 ranges; exactly one ramoops; no overlap"},
    }


def _exact_keys(value: Any, expected: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != expected:
        raise PstoreError(f"pstore capture manifest {label} schema is invalid")
    return value


def _safe_root(supplied: pathlib.Path) -> pathlib.Path:
    try:
        if supplied.is_symlink():
            raise PstoreError("pstore evidence root is a symlink")
        supplied.lstat()
        root = supplied.resolve(strict=True)
    except OSError as error:
        raise PstoreError(f"pstore evidence path is invalid: {error}") from error
    if not root.is_dir():
        raise PstoreError("pstore evidence path is not a real directory")
    return root


def _read_capture(root_path: pathlib.Path) -> tuple[dict[str, Any], dict[str, bytes], str]:
    root = _safe_root(root_path)
    manifest_path = root / "pstore-capture.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise PstoreError("pstore capture manifest is missing or unsafe")
    manifest_bytes = manifest_path.read_bytes()
    manifest = _load(manifest_path)
    _exact_keys(manifest, {"schema_version", "capture_authentication", "device", "artifact", "boot", "files"}, "top-level")
    if manifest["schema_version"] != 1 or manifest["capture_authentication"] != "ordinary-files-unauthenticated":
        raise PstoreError("pstore capture manifest authentication contract is invalid")
    device = _exact_keys(manifest["device"], {"serial", "product", "build_fingerprint"}, "device")
    if any(not isinstance(value, str) or not value or len(value) > 512 or "\n" in value for value in device.values()):
        raise PstoreError("pstore capture device identity is invalid")
    artifact = _exact_keys(manifest["artifact"], {"image_sha256", "kernel_release"}, "artifact")
    if not isinstance(artifact["image_sha256"], str) or SHA256_RE.fullmatch(artifact["image_sha256"]) is None or not isinstance(artifact["kernel_release"], str) or not artifact["kernel_release"]:
        raise PstoreError("pstore capture artifact identity is invalid")
    boot = _exact_keys(manifest["boot"], {"before_panic", "after_recovery"}, "boot")
    if UUID_RE.fullmatch(str(boot["before_panic"])) is None or UUID_RE.fullmatch(str(boot["after_recovery"])) is None or boot["before_panic"] == boot["after_recovery"]:
        raise PstoreError("pstore capture boot IDs are invalid")
    files = manifest["files"]
    if not isinstance(files, dict) or set(files) != set(CAPTURE_FILES):
        raise PstoreError("pstore capture manifest file set is invalid")
    raw: dict[str, bytes] = {}
    for name in CAPTURE_FILES:
        record = _exact_keys(files[name], {"sha256", "size"}, f"file {name}")
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise PstoreError(f"pstore capture file is missing or unsafe: {name}")
        data = path.read_bytes()
        if not data or len(data) > MAX_EVIDENCE_BYTES:
            raise PstoreError(f"pstore capture file size is invalid: {name}")
        if not isinstance(record["size"], int) or isinstance(record["size"], bool) or record["size"] != len(data):
            raise PstoreError(f"pstore capture file size mismatch: {name}")
        if not isinstance(record["sha256"], str) or record["sha256"] != hashlib.sha256(data).hexdigest():
            raise PstoreError(f"pstore capture file SHA-256 mismatch: {name}")
        raw[name] = data
    actual = {path.name for path in root.iterdir()}
    expected = {"pstore-capture.json", *CAPTURE_FILES}
    if actual != expected:
        raise PstoreError(f"pstore evidence file set mismatch: missing={sorted(expected-actual)} extra={sorted(actual-expected)}")
    return manifest, raw, hashlib.sha256(manifest_bytes).hexdigest()


def _decode(data: bytes, name: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise PstoreError(f"pstore capture file is not UTF-8: {name}") from error


def _parse_map(text: str) -> tuple[dict[str, int], list[dict[str, int | str]]]:
    lines = [line for line in text.splitlines() if line]
    if not lines or len(lines) > MAX_MAP_RANGES:
        raise PstoreError("reserved-memory map is empty or exceeds range bound")
    ranges: list[dict[str, int | str]] = []
    names: set[str] = set()
    identities: set[tuple[int, int]] = set()
    for line in lines:
        fields = line.split()
        if len(fields) != 3 or NAME_RE.fullmatch(fields[0]) is None or HEX_RE.fullmatch(fields[1]) is None or HEX_RE.fullmatch(fields[2]) is None:
            raise PstoreError("reserved-memory map contains malformed range")
        name, start_text, size_text = fields
        start, size = int(start_text, 16), int(size_text, 16)
        if start <= 0 or size <= 0 or start > MAX_U64 or size > MAX_U64 or start + size > MAX_U64 + 1:
            raise PstoreError("reserved-memory range is invalid or overflowed")
        if name in names or (start, size) in identities:
            raise PstoreError("reserved-memory map contains duplicate range")
        names.add(name)
        identities.add((start, size))
        ranges.append({"name": name, "start": start, "size": size, "end": start + size})
    ramoops = [record for record in ranges if record["name"] == "ramoops"]
    if len(ramoops) != 1:
        raise PstoreError("reserved-memory map must identify exactly one ramoops range")
    ordered = sorted(ranges, key=lambda record: (int(record["start"]), int(record["end"])))
    for left, right in zip(ordered, ordered[1:]):
        if int(right["start"]) < int(left["end"]):
            raise PstoreError(f"reserved-memory overlap: {left['name']} and {right['name']}")
    return ramoops[0], ranges


def validate_evidence(compiled_config_path: pathlib.Path, provenance_path: pathlib.Path, evidence_directory: pathlib.Path) -> dict[str, Any]:
    template = build_template(compiled_config_path, provenance_path)
    if template["compiled"]["state"] != "configured-built-in":
        raise PstoreError(f"compiled pstore contract is not built-in: {template['compiled']['state']}")
    artifact = template["artifact"]
    manifest, raw, manifest_sha = _read_capture(evidence_directory)
    if manifest["artifact"] != {"image_sha256": artifact["expected_image_sha256"], "kernel_release": artifact["expected_kernel_release"]}:
        raise PstoreError("pstore capture artifact identity does not match built Image")
    ramoops, ranges = _parse_map(_decode(raw["reserved-memory.map"], "reserved-memory.map"))
    files = [line for line in _decode(raw["pstore-files.txt"], "pstore-files.txt").splitlines() if line]
    if not files or len(files) != len(set(files)) or "console-ramoops-0" not in files or any(pathlib.PurePosixPath(name).name != name for name in files):
        raise PstoreError("pstore file inventory is absent, unsafe, or incomplete")
    record = _decode(raw["console-ramoops-0"], "console-ramoops-0")
    if f"Linux version {artifact['expected_kernel_release']}" not in record or "Kernel panic - not syncing" not in record:
        raise PstoreError("pstore panic record does not match kernel release or panic signature")
    return {
        "schema_version": 3,
        "status": "consistent-unauthenticated-capture",
        "authenticated": False,
        "runtime_behavior_proven": False,
        "evidence_limitation": "Ordinary supplied files and hashes are internally consistent but do not authenticate device origin or prove panic recovery behavior.",
        "artifact": {"image_sha256": artifact["expected_image_sha256"], "kernel_release": artifact["expected_kernel_release"], "compiled_config_sha256": artifact["expected_compiled_config_sha256"]},
        "device": manifest["device"],
        "boot": manifest["boot"],
        "reserved_memory": {"ramoops": {"start": hex(int(ramoops["start"])), "size": hex(int(ramoops["size"])), "end": hex(int(ramoops["end"]))}, "range_count": len(ranges), "overlap_observed": False},
        "panic_record": {"file": "console-ramoops-0", "sha256": hashlib.sha256(raw["console-ramoops-0"]).hexdigest(), "size": len(raw["console-ramoops-0"])},
        "record_files": files,
        "capture_manifest_sha256": manifest_sha,
        "capture_files": manifest["files"],
    }


def _write_new(path: pathlib.Path, value: dict[str, Any]) -> None:
    if path.exists() or path.is_symlink():
        raise PstoreError(f"refusing to overwrite pstore evidence: {path}")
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
    except (PstoreError, FileNotFoundError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
