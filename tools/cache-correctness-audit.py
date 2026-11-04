#!/usr/bin/env python3
"""Create and compare strict cache-sensitive Android kernel build evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import stat
import sys
import zipfile
from typing import Any


TOOLS_DIR = str(pathlib.Path(__file__).resolve().parent)
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)
import nomount_contract
import susfs_patch_contract
import bakasu_contract


class AuditError(RuntimeError):
    """Cached output differs from the clean-build evidence contract."""


SHA256_RE = re.compile(r"[0-9a-f]{64}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
CONFIG_RE = re.compile(r"CONFIG_[A-Z0-9_]+")
VERSION_RE = re.compile(r"[0-9]+(?:\.[0-9]+){1,3}(?:git)?")
POLICY = {
    "comparison": "clean-versus-cached-exact-semantic-evidence",
    "compiler_cache": "allowed-with-content-and-input-aware-keys",
    "final_link_cache": "forbidden-unless-parity-proven",
    "runtime_claim": False,
}
ROOT_SYMBOLS = {"CONFIG_NOMOUNT", "CONFIG_KSU", "CONFIG_KSU_SUSFS", "CONFIG_BBG"}


def _load_json(path: pathlib.Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise AuditError(f"invalid JSON evidence {path}: {error}") from error
    if not isinstance(value, dict):
        raise AuditError(f"JSON evidence is not an object: {path}")
    return value


def _file_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_package_name(name: str) -> bool:
    if not name or "\x00" in name or "\\" in name:
        return False
    path = pathlib.PurePosixPath(name)
    return not path.is_absolute() and all(part not in ("", ".", "..") for part in path.parts) and path.as_posix() == name


def _package_evidence(path: pathlib.Path) -> dict[str, Any]:
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as error:
        raise AuditError(f"invalid kernel package {path}: {error}") from error
    with archive:
        bad_crc = archive.testzip()
        if bad_crc is not None:
            raise AuditError(f"kernel package CRC failure: {bad_crc}")
        infos = archive.infolist()
        names = [info.filename for info in infos]
        if len(names) != len(set(names)):
            raise AuditError("kernel package contains duplicate paths")
        entries: dict[str, dict[str, Any]] = {}
        for info in infos:
            if not _safe_package_name(info.filename):
                raise AuditError(f"kernel package contains unsafe path: {info.filename!r}")
            if info.is_dir():
                continue
            file_type = (info.external_attr >> 16) & 0o170000
            if file_type not in (0, stat.S_IFREG):
                raise AuditError(f"kernel package contains special entry: {info.filename}")
            data = archive.read(info)
            mode = stat.S_IMODE(info.external_attr >> 16) or 0o644
            if mode < 0 or mode > 0o777:
                raise AuditError(f"kernel package mode is invalid: {info.filename}")
            entries[info.filename] = {"sha256": _file_sha256(data), "size": len(data), "mode": mode}
    return {"sha256": _file_sha256(path.read_bytes()), "size": path.stat().st_size, "entries": dict(sorted(entries.items()))}


def _expect_dict(value: Any, keys: set[str] | None, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or (keys is not None and set(value) != keys):
        raise AuditError(f"cache snapshot {label} schema is invalid")
    return value


def _validate_selected_symbols(value: Any, nomount_requested_value: str = "y") -> dict[str, str]:
    symbols = _expect_dict(value, None, "selected_symbols")
    if not symbols or not ROOT_SYMBOLS.issubset(symbols):
        raise AuditError("cache snapshot selected_symbols identity is incomplete")
    for name, state in symbols.items():
        if not isinstance(name, str) or CONFIG_RE.fullmatch(name) is None or not isinstance(state, str):
            raise AuditError("cache snapshot selected_symbols schema is invalid")
        if state not in {"y", "m", "n", "absent"} and re.fullmatch(r"(?:[0-9]+|\"[^\x00\n\"]{0,256}\")", state) is None:
            raise AuditError(f"cache snapshot selected_symbols value is invalid: {name}")
    for name in ROOT_SYMBOLS:
        if symbols[name] != (nomount_requested_value if name == "CONFIG_NOMOUNT" else "y"):
            raise AuditError(f"cache snapshot selected_symbols root identity is invalid: {name}")
    return symbols


def _validate_compiler_identity(value: Any) -> dict[str, Any]:
    base = {"evidence", "producer", "clang_version", "android_revision", "llvm_commit", "lld_version", "banner"}
    verified = base | {"expected_toolchain_name", "expected_lld_version", "linker_evidence", "verification"}
    identity = _expect_dict(value, None, "compiler_identity")
    if set(identity) not in (base, verified):
        raise AuditError("cache snapshot compiler_identity schema is invalid")
    if identity["producer"] == "ZyC":
        if identity["evidence"] != "embedded linux_banner":
            raise AuditError("cache snapshot compiler_identity producer/evidence is invalid")
        if identity["android_revision"] is not None:
            raise AuditError("cache snapshot compiler_identity ZyC Android revision is invalid")
        if not isinstance(identity["clang_version"], str) or VERSION_RE.fullmatch(identity["clang_version"]) is None:
            raise AuditError("cache snapshot compiler_identity clang version is invalid")
        if not isinstance(identity["llvm_commit"], str) or COMMIT_RE.fullmatch(identity["llvm_commit"]) is None:
            raise AuditError("cache snapshot compiler_identity LLVM commit is invalid")
        if not isinstance(identity["lld_version"], str) or VERSION_RE.fullmatch(identity["lld_version"]) is None:
            raise AuditError("cache snapshot compiler_identity LLD version is invalid")
        banner = identity["banner"]
        if not isinstance(banner, str) or f"ZyC clang version {identity['clang_version']}" not in banner or identity["llvm_commit"] not in banner or (set(identity) == base and f"LLD {identity['lld_version']}" not in banner):
            raise AuditError("cache snapshot compiler_identity banner binding is invalid")
        if set(identity) == verified:
            embedded_linker = re.search(r"\bLLD\s+([0-9]+(?:\.[0-9]+){1,3})\b", banner)
            if embedded_linker and embedded_linker.group(1) != identity['lld_version']:
                raise AuditError("cache snapshot compiler_identity linker banner mismatch")
            pinned = {
                ("17.0.0", "c669541c969c70190933b4a16384c60de80242c0", "17.0.0"): (
                    "zyc-clang-17.0.0-20230725",
                    "LLD 17.0.0 (compatible with GNU linkers)",
                ),
                ("18.0.0git", "3dea0aa8f4607888d0c32cd7a691d8090b1b73c7", "18.0.0"): (
                    "zyc-clang-18.0.0git-20240124",
                    "LLD 18.0.0 (compatible with GNU linkers)",
                ),
            }
            expected = pinned.get((identity["clang_version"], identity["llvm_commit"], identity["lld_version"]))
            if expected is None or (identity["expected_toolchain_name"], identity["expected_lld_version"]) != expected or identity["linker_evidence"] != "selected build provenance; linker is not required in linux_banner" or identity["verification"] != "matched":
                raise AuditError("cache snapshot compiler_identity verification is invalid")
        return identity
    if identity["evidence"] != "embedded linux_banner" or identity["producer"] != "Android":
        raise AuditError("cache snapshot compiler_identity producer/evidence is invalid")
    revision = identity["android_revision"]
    if revision not in {"r487747c", "r510928"}:
        raise AuditError("cache snapshot compiler_identity Android revision is invalid")
    if not isinstance(identity["clang_version"], str) or VERSION_RE.fullmatch(identity["clang_version"]) is None:
        raise AuditError("cache snapshot compiler_identity clang version is invalid")
    if not isinstance(identity["llvm_commit"], str) or COMMIT_RE.fullmatch(identity["llvm_commit"]) is None:
        raise AuditError("cache snapshot compiler_identity LLVM commit is invalid")
    if identity["lld_version"] is not None and (not isinstance(identity["lld_version"], str) or VERSION_RE.fullmatch(identity["lld_version"]) is None):
        raise AuditError("cache snapshot compiler_identity LLD version is invalid")
    banner = identity["banner"]
    if not isinstance(banner, str) or revision not in banner or f"clang version {identity['clang_version']}" not in banner or identity["llvm_commit"] not in banner:
        raise AuditError("cache snapshot compiler_identity banner binding is invalid")
    if set(identity) == verified:
        if identity["expected_toolchain_name"] != f"clang-{revision}" or not isinstance(identity["expected_lld_version"], str) or not identity["expected_lld_version"] or identity["linker_evidence"] != "selected build provenance; linker is not required in linux_banner" or identity["verification"] != "matched":
            raise AuditError("cache snapshot compiler_identity verification is invalid")
    return identity


def _validate_feature_audit(value: Any) -> dict[str, Any]:
    audit = _expect_dict(value, {"evidence_level", "symbols", "pstore"}, "feature_audit")
    if audit["evidence_level"] != "compiled config symbol state":
        raise AuditError("cache snapshot feature_audit evidence level is invalid")
    symbols = _expect_dict(audit["symbols"], None, "feature_audit.symbols")
    if not symbols:
        raise AuditError("cache snapshot feature_audit symbols are empty")
    for name, state in symbols.items():
        if not isinstance(name, str) or CONFIG_RE.fullmatch(name) is None or state not in {"y", "m", "n", "absent"}:
            raise AuditError("cache snapshot feature_audit symbol schema is invalid")
    pstore = _expect_dict(audit["pstore"], {"compiled_state", "runtime_state", "requires_reserved_memory_validation", "runtime_claim_from_config"}, "feature_audit.pstore")
    if pstore["compiled_state"] not in {"configured-built-in", "configured-module", "not-configured", "incomplete"} or pstore["runtime_state"] != "not-tested" or pstore["requires_reserved_memory_validation"] is not True or pstore["runtime_claim_from_config"] is not False:
        raise AuditError("cache snapshot feature_audit pstore policy is invalid")
    return audit


def _validate_susfs(value):
    if isinstance(value, dict):
        try:
            identity = bakasu_contract.validate_identity(value.get('root_identity'))
        except (ValueError, TypeError, AttributeError):
            raise AuditError("cache snapshot BakaSU root identity malformed")
        if value == bakasu_contract.patches(identity):
            return value
    raise AuditError("cache snapshot BakaSU susfs_patches identity mismatch")


def _validate_nomount(value: Any) -> dict[str, Any]:
    if not nomount_contract.is_exact_contract(value):
        raise AuditError("cache snapshot nomount_identity is not the shared exact snapshot")
    return value


def _validate_wild(value: Any) -> dict[str, Any]:
    contract = _expect_dict(
        value,
        {
            "status",
            "required_builtin_symbols",
            "required_disabled_symbols",
            "observed",
            "observed_disabled",
        },
        "wild_full_contract",
    )
    required_builtin = contract["required_builtin_symbols"]
    required_disabled = contract["required_disabled_symbols"]
    observed = contract["observed"]
    observed_disabled = contract["observed_disabled"]
    valid_symbol_list = lambda items: (
        isinstance(items, list)
        and len(items) == len(set(items))
        and all(isinstance(item, str) and CONFIG_RE.fullmatch(item) for item in items)
    )
    if (
        contract["status"] != "satisfied"
        or not required_builtin
        or not valid_symbol_list(required_builtin)
        or not valid_symbol_list(required_disabled)
        or set(required_builtin) & set(required_disabled)
        or not isinstance(observed, dict)
        or set(observed) != set(required_builtin)
        or any(state != "y" for state in observed.values())
        or not isinstance(observed_disabled, dict)
        or set(observed_disabled) != set(required_disabled)
        or any(state != "n" for state in observed_disabled.values())
    ):
        raise AuditError("cache snapshot wild_full_contract identity is invalid")
    return contract


def _validate_compiled(compiled: Any) -> dict[str, Any]:
    optional = {"nomount_requested_value"} if isinstance(compiled, dict) and "nomount_requested_value" in compiled else set()
    if isinstance(compiled, dict) and "kernelsu_identity" in compiled:
        optional.add("kernelsu_identity")
    value = _expect_dict(compiled, optional | {"config_sha256", "selected_symbols", "compiler_identity", "feature_audit", "nomount_identity", "susfs_patches", "wild_full_contract"}, "compiled_config")
    if not isinstance(value["config_sha256"], str) or SHA256_RE.fullmatch(value["config_sha256"]) is None:
        raise AuditError("cache snapshot config SHA-256 schema is invalid")
    requested = value.get("nomount_requested_value", "y")
    if requested not in ("y", "n"):
        raise AuditError("cache snapshot nomount_requested_value is invalid")
    _validate_selected_symbols(value["selected_symbols"], requested)
    _validate_compiler_identity(value["compiler_identity"])
    _validate_feature_audit(value["feature_audit"])
    _validate_nomount(value["nomount_identity"])
    _validate_susfs(value["susfs_patches"])
    if value["susfs_patches"]["root_implementation"] == "bakasu":
        identity = value["susfs_patches"]["root_identity"]
        if value.get("kernelsu_identity") != {"source": identity, "compiled_full_version": identity["full_version"]}:
            raise AuditError("cache snapshot BakaSU compiled identity mismatch")
        for name, state in (("CONFIG_KSU_MULTI_MANAGER_SUPPORT", "n"), ("CONFIG_KSU_TOOLKIT_SUPPORT", "y")):
            if value["selected_symbols"].get(name) != state:
                raise AuditError("cache snapshot BakaSU manager/toolkit config mismatch")
    elif "kernelsu_identity" in value:
        raise AuditError("cache snapshot mixed root identity")
    wild = _validate_wild(value["wild_full_contract"])
    observed = wild["observed" if requested == "y" else "observed_disabled"]
    if observed.get("CONFIG_NOMOUNT") != requested:
        raise AuditError("cache snapshot wild_full_contract NoMount policy mismatch")
    return value


def _commit(value: Any, label: str) -> str:
    if not isinstance(value, str) or COMMIT_RE.fullmatch(value) is None:
        raise AuditError(f"cache snapshot provenance commit is invalid: {label}")
    return value


def _sha(value: Any, label: str) -> str:
    if not isinstance(value, str) or SHA256_RE.fullmatch(value) is None:
        raise AuditError(f"cache snapshot provenance SHA-256 is invalid: {label}")
    return value


def _normalize_provenance(source: dict[str, Any]) -> dict[str, Any]:
    repository_commit = source.get("repository_commit")
    if repository_commit is None and isinstance(source.get("repository"), dict):
        repository_commit = source["repository"].get("commit")
    source_record = source.get("source", {})
    selected_head = source_record.get("selected_head_commit") if isinstance(source_record, dict) else None
    image_sha = source.get("normal_image_sha256")
    if image_sha is None and isinstance(source.get("payloads"), dict) and isinstance(source["payloads"].get("Image"), dict):
        image_sha = source["payloads"]["Image"].get("sha256")
    release = source.get("build_identity", {}).get("kernel_release") if isinstance(source.get("build_identity"), dict) else None
    if release is None and isinstance(source.get("embedded_versions"), dict):
        release = source["embedded_versions"].get("Image")
    deps = source.get("dependencies")
    if not isinstance(deps, dict):
        raise AuditError("cache snapshot provenance dependencies are invalid")
    if "bakasu" not in deps or any(key in deps for key in ("kernelsu_next", "KernelSU-Next", "kernelsu_base")):
        raise AuditError("cache snapshot mixed BakaSU/Next dependencies")
    def dep(simple: str, nested: str) -> str:
        value = deps.get(simple)
        if isinstance(value, dict):
            value = value.get("commit")
        if value is None and isinstance(deps.get(nested), dict):
            value = deps[nested].get("commit")
        return _commit(value, simple)
    nomount = deps.get("nomount")
    nomount_commit = nomount.get("commit") if isinstance(nomount, dict) else nomount
    linker = source.get("selected_linker")
    if not isinstance(linker, dict) or not isinstance(linker.get("version"), str) or not linker["version"] or "\n" in linker["version"]:
        raise AuditError("cache snapshot provenance linker identity is invalid")
    if not isinstance(release, str) or not release or "\n" in release:
        raise AuditError("cache snapshot provenance kernel release is invalid")
    return {
        **({"nomount_requested_value": source["nomount_requested_value"]} if "nomount_requested_value" in source else {}),
        "repository_commit": _commit(repository_commit, "repository"),
        "source_commit": _commit(selected_head, "source"),
        "image_sha256": _sha(image_sha, "Image"),
        "kernel_release": release,
        "dependencies": {
            "bakasu": dep("bakasu", "BakaSU"),
            "susfs": dep("susfs", "SUSFS"),
            "baseband_guard": dep("baseband_guard", "Baseband-guard"),
            "nomount": _commit(nomount_commit, "nomount"),
            "susfs_patches_sha256": susfs_patch_contract.identity_digest(_validate_susfs(deps.get("susfs_patches"))),
        },
        "selected_linker": {"version": linker["version"]},
    }


def _validate_provenance(value: Any) -> dict[str, Any]:
    optional = {"nomount_requested_value"} if isinstance(value, dict) and "nomount_requested_value" in value else set()
    provenance = _expect_dict(value, optional | {"repository_commit", "source_commit", "image_sha256", "kernel_release", "dependencies", "selected_linker"}, "provenance")
    _commit(provenance["repository_commit"], "repository")
    _commit(provenance["source_commit"], "source")
    _sha(provenance["image_sha256"], "Image")
    if not isinstance(provenance["kernel_release"], str) or not provenance["kernel_release"] or "\n" in provenance["kernel_release"]:
        raise AuditError("cache snapshot provenance kernel release is invalid")
    root_key = "bakasu"
    deps = _expect_dict(provenance["dependencies"], {root_key, "susfs", "baseband_guard", "nomount", "susfs_patches_sha256"}, "provenance.dependencies")
    for key, commit in deps.items():
        if key == "susfs_patches_sha256":
            _sha(commit, key)
        else:
            _commit(commit, key)
    linker = _expect_dict(provenance["selected_linker"], {"version"}, "provenance.selected_linker")
    if not isinstance(linker["version"], str) or not linker["version"] or "\n" in linker["version"]:
        raise AuditError("cache snapshot provenance linker identity is invalid")
    return provenance


def _validate_package(package: Any) -> dict[str, Any]:
    value = _expect_dict(package, {"sha256", "size", "entries"}, "package")
    if not isinstance(value["sha256"], str) or SHA256_RE.fullmatch(value["sha256"]) is None:
        raise AuditError("cache snapshot package SHA-256 schema is invalid")
    if not isinstance(value["size"], int) or isinstance(value["size"], bool) or value["size"] <= 0:
        raise AuditError("cache snapshot package size schema is invalid")
    entries = value["entries"]
    if not isinstance(entries, dict) or not entries:
        raise AuditError("cache snapshot package entries schema is invalid")
    for name, record in entries.items():
        if not isinstance(name, str) or not _safe_package_name(name):
            raise AuditError(f"cache snapshot package path is unsafe: {name!r}")
        record = _expect_dict(record, {"sha256", "size", "mode"}, f"package entry {name!r}")
        if not isinstance(record["sha256"], str) or SHA256_RE.fullmatch(record["sha256"]) is None or not isinstance(record["size"], int) or isinstance(record["size"], bool) or record["size"] < 0 or not isinstance(record["mode"], int) or isinstance(record["mode"], bool) or record["mode"] < 0 or record["mode"] > 0o777:
            raise AuditError(f"cache snapshot package entry schema is invalid: {name!r}")
    return value


def build_snapshot(compiled_config_path: pathlib.Path, provenance_path: pathlib.Path, package_path: pathlib.Path) -> dict[str, Any]:
    raw_compiled = _load_json(compiled_config_path)
    compiled = {key: raw_compiled.get(key) for key in ("config_sha256", "selected_symbols", "compiler_identity", "feature_audit", "nomount_identity", "susfs_patches", "wild_full_contract")}
    if "nomount_requested_value" in raw_compiled:
        compiled["nomount_requested_value"] = raw_compiled["nomount_requested_value"]
    if "kernelsu_identity" in raw_compiled:
        compiled["kernelsu_identity"] = raw_compiled["kernelsu_identity"]
    snapshot = {"schema_version": 2, "policy": POLICY, "compiled_config": compiled, "provenance": _normalize_provenance(_load_json(provenance_path)), "package": _package_evidence(package_path)}
    _validate_snapshot_schema(snapshot)
    return snapshot


def _first_difference(left: Any, right: Any, path: str = "") -> str | None:
    if type(left) is not type(right):
        return path or "<root>"
    if isinstance(left, dict):
        if set(left) != set(right):
            return f"{path or '<root>'} keys missing={sorted(set(left)-set(right))} extra={sorted(set(right)-set(left))}"
        for key in sorted(left):
            difference = _first_difference(left[key], right[key], f"{path}.{key}" if path else key)
            if difference:
                return difference
        return None
    if isinstance(left, list):
        if len(left) != len(right):
            return f"{path} length"
        for index, (left_item, right_item) in enumerate(zip(left, right)):
            difference = _first_difference(left_item, right_item, f"{path}[{index}]")
            if difference:
                return difference
        return None
    return None if left == right else path or "<root>"


def _validate_snapshot_schema(snapshot: dict[str, Any]) -> None:
    value = _expect_dict(snapshot, {"schema_version", "policy", "compiled_config", "provenance", "package"}, "schema")
    if value["schema_version"] != 2 or value["policy"] != POLICY:
        raise AuditError("cache snapshot policy/schema version is invalid")
    _validate_compiled(value["compiled_config"])
    _validate_provenance(value["provenance"])
    compiled = value["compiled_config"]
    provenance = value["provenance"]
    baka = "bakasu" in provenance["dependencies"]
    if (not baka or provenance['dependencies']['bakasu'] != compiled['susfs_patches']['root_identity']['commit']
            or provenance['dependencies']['susfs_patches_sha256'] != susfs_patch_contract.identity_digest(compiled['susfs_patches'])):
        raise AuditError("cache snapshot root/SUSFS identity mismatch")
    android15 = re.match(r"6\.6\.[0-9]+-android15(?:-|$)", provenance["kernel_release"]) is not None
    policies = (compiled.get("nomount_requested_value"), provenance.get("nomount_requested_value"))
    if android15 or "nomount_requested_value" in compiled or "nomount_requested_value" in provenance:
        if policies[0] not in ("y", "n") or policies[0] != policies[1]:
            raise AuditError("cache snapshot nomount_requested_value missing or mismatched")
        if not android15 and policies[0] != "y":
            raise AuditError("cache snapshot nomount_requested_value must be y for legacy kernels")
    _validate_package(value["package"])


def compare_snapshots(clean: dict[str, Any], cached: dict[str, Any]) -> None:
    _validate_snapshot_schema(clean)
    _validate_snapshot_schema(cached)
    difference = _first_difference(clean, cached)
    if difference:
        raise AuditError(f"cache correctness mismatch at {difference}")


def _write_new(path: pathlib.Path, value: dict[str, Any]) -> None:
    if path.exists() or path.is_symlink():
        raise AuditError(f"refusing to overwrite evidence: {path}")
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    snapshot = commands.add_parser("snapshot")
    snapshot.add_argument("compiled_config", type=pathlib.Path)
    snapshot.add_argument("provenance", type=pathlib.Path)
    snapshot.add_argument("package", type=pathlib.Path)
    snapshot.add_argument("output", type=pathlib.Path)
    compare = commands.add_parser("compare")
    compare.add_argument("clean", type=pathlib.Path)
    compare.add_argument("cached", type=pathlib.Path)
    compare.add_argument("--output", type=pathlib.Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.command == "snapshot":
            _write_new(args.output, build_snapshot(args.compiled_config, args.provenance, args.package))
        else:
            clean = _load_json(args.clean)
            cached = _load_json(args.cached)
            compare_snapshots(clean, cached)
            if args.output:
                _write_new(args.output, {"schema_version": 1, "status": "matched", "clean_snapshot_sha256": _file_sha256(args.clean.read_bytes()), "cached_snapshot_sha256": _file_sha256(args.cached.read_bytes())})
    except (AuditError, FileNotFoundError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
