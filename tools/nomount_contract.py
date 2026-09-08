#!/usr/bin/env python3
"""Validate and stage the exact shared NoMount dev snapshot contract."""

import os
import re
import tempfile
import hashlib
import json
import pathlib
import shutil
import stat
import subprocess
import sys
import zipfile


EXPECTED_CONTRACT = {
    "schema_version": 2,
    "repository": "https://github.com/maxsteeel/nomount.git",
    "source_ref": "refs/heads/dev",
    "commit": "f7f7caaf814b3aa35bedd0bd2166c7b838f40763",
    "kernel_source_tree": "15981d75406f840d408bad5edfcd2b2352e91929",
    "module_asset_path": "resources/nomount/NoMount-v2.0.0-dev-f7f7caa-411.zip",
    "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/34186834674/NoMount-v2.0.0-dev-f7f7caa-411.zip",
    "module_asset_sha256": "9dab72bb9240bddd0b561e1e4e08c0983180c86f543a04cb373dd51e6ba24c85",
    "module_asset_size": 245686,
    "module_artifact_name": "NoMount-v2.0.0-dev-f7f7caa-411",
    "module_properties": {
        "id": "nomount",
        "metamodule": "true",
        "version": "v2.0.0 (411-f7f7caa-dev)",
        "versionCode": "411"
    },
    "module_build": {
        "run_id": 34186834674,
        "artifact_id": 10040822242,
        "run_url": "https://github.com/maxsteeel/nomount/actions/runs/34186834674",
        "head_sha": "f7f7caaf814b3aa35bedd0bd2166c7b838f40763",
        "head_branch": "dev",
        "conclusion": "success"
    }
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


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ContractError(f"duplicate NoMount contract key: {key}")
        result[key] = value
    return result


def is_exact_contract(data: dict) -> bool:
    # JSON representation also distinguishes integer IDs from bools/floats.
    return isinstance(data, dict) and json.dumps(data, sort_keys=True) == json.dumps(
        EXPECTED_CONTRACT, sort_keys=True
    )


def load_contract(path: pathlib.Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except (OSError, json.JSONDecodeError) as error:
        raise ContractError(f"cannot read NoMount contract: {error}") from error
    if not is_exact_contract(data):
        raise ContractError("NoMount identity is not the exact pinned dev snapshot")
    return data


def pending_identity_label(contract: dict) -> str:
    digest = hashlib.sha256(json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return f"nomount-{contract['commit'][:7]}-{digest}-pending"


def cache_root() -> pathlib.Path:
    """Resolve only the explicit public user cache; never download during import."""
    default = pathlib.Path(os.environ.get("XDG_CACHE_HOME", str(pathlib.Path.home() / ".cache"))) / "gki/nomount"
    root = pathlib.Path(os.environ.get("GKI_NOMOUNT_CACHE_DIR", str(default)))
    if not root.is_absolute() or root.resolve() != root:
        raise ContractError("NoMount cache must be absolute and free of symlinks")
    parent = root
    while not parent.exists():
        parent = parent.parent
    fs = subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "--target", str(parent)], text=True).strip()
    source = subprocess.check_output(["findmnt", "-n", "-o", "SOURCE", "--target", str(parent)], text=True).strip().split("[", 1)[0]
    if fs not in ("ext4", "xfs") or not re.fullmatch(r"/dev/(?:nvme[0-9]+n[0-9]+p[0-9]+|sd[a-z]+[0-9]+|vd[a-z]+[0-9]+|mmcblk[0-9]+p[0-9]+)", os.path.realpath(source)):
        raise ContractError("NoMount cache must use a supported physical disk filesystem")
    return root


def cached_asset(contract: dict) -> pathlib.Path:
    if not is_exact_contract(contract):
        raise ContractError("unvalidated NoMount contract")
    root = cache_root()
    asset = root / pathlib.PurePosixPath(contract["module_asset_path"]).name
    if root.is_symlink() or asset.is_symlink() or not asset.is_file():
        raise ContractError("NoMount prerequisite missing or unsafe; run tools/nomount_contract.py fetch .github/config/nomount.json")
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o022:
        raise ContractError("NoMount cache must be owned and not writable by others")
    verify_module_asset(contract, asset)
    return asset


def fetch_asset(contract: dict) -> pathlib.Path:
    """Explicit setup operation: download exactly the upstream pin into disk cache."""
    if not is_exact_contract(contract):
        raise ContractError("unvalidated NoMount contract")
    root = cache_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o022:
        raise ContractError("NoMount cache must be owned and not writable by others")
    target = root / pathlib.PurePosixPath(contract["module_asset_path"]).name
    if target.exists() or target.is_symlink():
        return cached_asset(contract)
    # curl refuses non-HTTPS redirects; the bounded result is checked before installation.
    with tempfile.TemporaryDirectory(prefix="fetch-", dir=root) as directory:
        download = pathlib.Path(directory) / "module.zip"
        subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location",
                        "--proto", "=https", "--proto-redir", "=https", "--max-time", "120",
                        "--max-filesize", str(contract["module_asset_size"]),
                        "--output", str(download), contract["module_asset_url"]], check=True)
        verify_module_asset(contract, download)
        # Hard-link installation refuses overwriting a concurrent or existing input.
        os.link(download, target)
    return cached_asset(contract)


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
            ["git", "-C", str(repository), "status", "--porcelain", "--untracked-files=all", "--ignored=matching"],
            text=True,
        )
        index_flags = subprocess.check_output(
            ["git", "-C", str(repository), "ls-files", "-v"], text=True
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ContractError(f"cannot verify NoMount checkout: {error}") from error
    if dirty:
        raise ContractError("NoMount source checkout is dirty")
    if any(line[:1] != "H" for line in index_flags.splitlines()):
        raise ContractError("NoMount source index hides tracked changes")
    return head, source_tree


def verify_source(contract: dict, repository: pathlib.Path, kernel_root: pathlib.Path) -> None:
    if not is_exact_contract(contract):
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
                    or str(pure) != name
                    or ":" in name
                    or "\x00" in info.orig_filename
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
            for key, expected in EXPECTED_CONTRACT["module_properties"].items():
                if properties.get(key) != expected:
                    raise ContractError(f"NoMount module {key} is not {expected}")
    except (OSError, zipfile.BadZipFile) as error:
        raise ContractError(f"invalid NoMount module ZIP: {error}") from error


def verify_module_asset(contract: dict, archive: pathlib.Path) -> None:
    if not is_exact_contract(contract):
        raise ContractError("unvalidated NoMount contract")
    try:
        if archive.stat().st_size != contract["module_asset_size"]:
            raise ContractError("NoMount module asset size differs from the pin")
        payload = archive.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
    except OSError as error:
        raise ContractError(f"cannot read NoMount module asset: {error}") from error
    if digest != contract["module_asset_sha256"]:
        raise ContractError(
            f"NoMount module SHA-256 is {digest}, expected {contract['module_asset_sha256']}"
        )
    if len(payload) != contract["module_asset_size"]:
        raise ContractError("NoMount module size mismatch")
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
            "usage: nomount_contract.py fetch CONTRACT | validate CONTRACT | "
            "verify-source CONTRACT REPOSITORY KERNEL_ROOT | "
            "stage-module CONTRACT ARCHIVE DESTINATION | "
            "stage-cached CONTRACT ARCHIVE_COPY DESTINATION"
        )
    command = argv[1]
    contract = load_contract(pathlib.Path(argv[2]))
    if command == "cache-dir" and len(argv) == 3:
        print(cached_asset(contract).parent)
        return 0
    if command == "fetch" and len(argv) == 3:
        print(fetch_asset(contract))
        return 0
    if command == "validate" and len(argv) == 3:
        cached_asset(contract)
        return 0
    if command == "stage-cached" and len(argv) == 5:
        asset = cached_asset(contract)
        output = pathlib.Path(argv[3])
        # Exclusive creation preserves an existing staging input.
        with output.open("xb") as stream:
            stream.write(asset.read_bytes())
        stage_module(contract, output, pathlib.Path(argv[4]))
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
