#!/usr/bin/env python3
"""Validate and stage the exact shared NoMount v2.0.0 contract."""

import hashlib
import json
import pathlib
import shutil
import stat
import subprocess
import sys
import zipfile


EXPECTED_CONTRACT = {
    "schema_version": 1,
    "repository": "https://github.com/maxsteeel/nomount.git",
    "tag": "v2.0.0",
    "tag_ref": "refs/tags/v2.0.0",
    "commit": "b8d268353b4e7ecc53c67d1816a626b7d6579201",
    "kernel_source_tree": "f092832e80ea071eb4be31eab02c68d7897cca3e",
    "module_asset_url": (
        "https://github.com/maxsteeel/nomount/releases/download/v2.0.0/"
        "NoMount-v2.0.0-release.zip"
    ),
    "module_asset_sha256": (
        "874d4c97d2b44a675f23edeadba27739e2f6a2a76ae1021a03dc699fc80817e2"
    ),
    "module_artifact_name": "NoMount-v2.0.0-release",
}
MAKEFILE_ENTRY = "obj-$(CONFIG_NOMOUNT) += nomount/"
KCONFIG_ENTRY = 'source "fs/nomount/Kconfig"'
REQUIRED_MODULE_ENTRIES = {
    "module.prop",
    "bin/nm-arm64",
    "lkm/nomount-android12-5.10.ko",
    "lkm/nomount-android15-6.6.ko",
}


class ContractError(RuntimeError):
    pass


def load_contract(path: pathlib.Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ContractError(f"cannot read NoMount contract: {error}") from error
    if data != EXPECTED_CONTRACT:
        raise ContractError("NoMount identity is not the exact pinned v2.0.0 release")
    return data


def source_git_identity(repository: pathlib.Path) -> tuple[str, str]:
    try:
        head = subprocess.check_output(
            ["git", "-C", str(repository), "rev-parse", "HEAD"], text=True
        ).strip()
        source_tree = subprocess.check_output(
            ["git", "-C", str(repository), "rev-parse", "HEAD:kernel/src"],
            text=True,
        ).strip()
        dirty = subprocess.check_output(
            ["git", "-C", str(repository), "status", "--porcelain", "--untracked-files=all"],
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ContractError(f"cannot verify NoMount checkout: {error}") from error
    if dirty:
        raise ContractError("NoMount source checkout is dirty")
    return head, source_tree


def verify_source(contract: dict, repository: pathlib.Path, kernel_root: pathlib.Path) -> None:
    if contract != EXPECTED_CONTRACT:
        raise ContractError("unvalidated NoMount contract")
    head, source_tree = source_git_identity(repository)
    if head != contract["commit"]:
        raise ContractError(f"NoMount checkout is {head}, expected {contract['commit']}")
    if source_tree != contract["kernel_source_tree"]:
        raise ContractError(
            f"NoMount kernel/src tree is {source_tree}, expected {contract['kernel_source_tree']}"
        )

    source = repository / "kernel/src"
    fs = kernel_root / "fs"
    link = fs / "nomount"
    if not link.is_symlink():
        raise ContractError("fs/nomount is not the required symlink")
    try:
        resolved_link = link.resolve(strict=True)
        resolved_source = source.resolve(strict=True)
    except OSError as error:
        raise ContractError(f"NoMount source symlink is unresolved: {error}") from error
    if resolved_link != resolved_source:
        raise ContractError("fs/nomount does not resolve to the pinned kernel/src tree")

    for path, entry in ((fs / "Makefile", MAKEFILE_ENTRY), (fs / "Kconfig", KCONFIG_ENTRY)):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            raise ContractError(f"cannot read NoMount source wiring: {path}: {error}") from error
        if lines.count(entry) != 1:
            raise ContractError(f"NoMount source wiring must occur exactly once: {entry}")


def verify_compiled_config(symbols: dict[str, str]) -> None:
    value = symbols.get("CONFIG_NOMOUNT", "absent")
    if value != "y":
        raise SystemExit(
            f"required compiled config is absent: CONFIG_NOMOUNT=y (observed {value})"
        )


def _module_properties(archive: zipfile.ZipFile) -> dict[str, str]:
    try:
        text = archive.read("module.prop").decode("utf-8")
    except (KeyError, UnicodeDecodeError) as error:
        raise ContractError("NoMount module.prop is absent or invalid UTF-8") from error
    properties = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ContractError("NoMount module.prop contains a malformed line")
        key, value = line.split("=", 1)
        if not key or key in properties:
            raise ContractError("NoMount module.prop contains an empty or duplicate key")
        properties[key] = value
    return properties


def validate_module_structure(path: pathlib.Path) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise ContractError("NoMount module ZIP contains duplicate paths")
            for info in infos:
                name = info.filename
                pure = pathlib.PurePosixPath(name)
                if (
                    not name
                    or pure.is_absolute()
                    or ".." in pure.parts
                    or "\\" in name
                    or name.endswith("/")
                ):
                    raise ContractError(f"unsafe NoMount module ZIP path: {name}")
                if pure.suffix.lower() == ".zip":
                    raise ContractError(f"nested ZIP forbidden in NoMount module: {name}")
                if info.flag_bits & 0x1:
                    raise ContractError(f"encrypted NoMount module entry rejected: {name}")
                file_type = (info.external_attr >> 16) & 0o170000
                if file_type not in (0, stat.S_IFREG):
                    raise ContractError(f"special NoMount module entry rejected: {name}")
            missing = sorted(REQUIRED_MODULE_ENTRIES.difference(names))
            if missing:
                raise ContractError(f"NoMount module required files are absent: {missing}")
            if archive.testzip() is not None:
                raise ContractError("NoMount module ZIP CRC validation failed")
            properties = _module_properties(archive)
            if properties.get("id") != "nomount":
                raise ContractError("NoMount module id is not nomount")
            if properties.get("metamodule") != "true":
                raise ContractError("NoMount module is not metamodule=true")
            if properties.get("version") != "v2.0.0":
                raise ContractError("NoMount module version is not v2.0.0")
    except (OSError, zipfile.BadZipFile) as error:
        raise ContractError(f"invalid NoMount module ZIP: {error}") from error


def verify_module_asset(contract: dict, archive: pathlib.Path) -> None:
    if contract != EXPECTED_CONTRACT:
        raise ContractError("unvalidated NoMount contract")
    try:
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    except OSError as error:
        raise ContractError(f"cannot read NoMount module asset: {error}") from error
    if digest != contract["module_asset_sha256"]:
        raise ContractError(
            f"NoMount module SHA-256 is {digest}, expected {contract['module_asset_sha256']}"
        )
    validate_module_structure(archive)


def stage_module(contract: dict, archive: pathlib.Path, destination: pathlib.Path) -> None:
    verify_module_asset(contract, archive)
    if destination.exists() or destination.is_symlink():
        raise ContractError(f"refusing existing NoMount staging path: {destination}")
    destination.mkdir(parents=True, mode=0o700)
    try:
        with zipfile.ZipFile(archive) as source:
            for info in source.infolist():
                target = destination / pathlib.PurePosixPath(info.filename)
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open(info) as input_stream, target.open("wb") as output_stream:
                    shutil.copyfileobj(input_stream, output_stream)
                mode = (info.external_attr >> 16) & 0o777
                target.chmod(mode or 0o644)
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        raise SystemExit(
            "usage: nomount_contract.py validate CONTRACT | "
            "verify-source CONTRACT REPOSITORY KERNEL_ROOT | "
            "stage-module CONTRACT ARCHIVE DESTINATION"
        )
    command = argv[1]
    contract = load_contract(pathlib.Path(argv[2]))
    if command == "validate" and len(argv) == 3:
        return 0
    if command == "verify-source" and len(argv) == 5:
        verify_source(contract, pathlib.Path(argv[3]), pathlib.Path(argv[4]))
        return 0
    if command == "stage-module" and len(argv) == 5:
        stage_module(contract, pathlib.Path(argv[3]), pathlib.Path(argv[4]))
        return 0
    raise SystemExit("invalid NoMount contract command or arguments")


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except ContractError as error:
        raise SystemExit(f"ERROR: {error}") from error
