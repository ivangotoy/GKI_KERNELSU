#!/usr/bin/env python3
"""Validate and stage the exact shared NoMount dev snapshot contract."""

import os
import tempfile
import hashlib
import json
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import zipfile


# Immutable pre-refresh evidence. New reviewed pairs use schema 3; this record
# is never rewritten when dev advances.
LEGACY_CONTRACT = {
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


CONTRACT_PATH = pathlib.Path(__file__).resolve().parents[1] / ".github/config/nomount.json"
REVIEWED_REWRITE_HEAD = "2ef0b153d85cfa67408b520f8c66e1c5952de594"
REVIEWED_REWRITE_PATH = pathlib.Path(__file__).resolve().parents[1] / "reproducibility/nomount-reviewed-source-rewrite.json"
REVIEWED_REWRITE_SHA256 = "39f756bc32717c29ca589b87b13dcd769906ddf300bdb782933295d1be2cddb9"
REVIEWED_REWRITES = {
    REVIEWED_REWRITE_HEAD: (REVIEWED_REWRITE_PATH, REVIEWED_REWRITE_SHA256),
    "49be79a1aece523c22d334d240285eab3ae751a9": (
        REVIEWED_REWRITE_PATH.with_name("nomount-reviewed-source-rewrite-49be79a.json"),
        "6b6cbdc55139f0d8584efd538907b5e9c9f3a681aea0628204cca6b5016c4b3b"),
    "e5fe8a7f7de1ab209ad5164c2917be0a0bd3b549": (
        REVIEWED_REWRITE_PATH.with_name("nomount-reviewed-source-rewrite-e5fe8a7.json"),
        "50971384e13599ee7b3e93006bde80464b7ce43ea694edc2a5ebb579c67d3a6f"),
}


def reviewed_source_rewrite(head=REVIEWED_REWRITE_HEAD):
    """Select an exact audited rewrite, preserving the historical default."""
    if head not in REVIEWED_REWRITES:
        raise ContractError("NoMount source rewrite is not registered")
    path, digest = REVIEWED_REWRITES[head]
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ContractError("NoMount reviewed source rewrite evidence changed")
    return json.loads(raw)


def branch_flavor(branch):
    if branch == "dev":
        return "dev"
    if branch == "master":
        return "release"
    raise ContractError("NoMount module build branch is not authorized")


def artifact_properties(name, head, branch):
    flavor = branch_flavor(branch)
    match = re.fullmatch(r"NoMount-(v[0-9]+\.[0-9]+\.[0-9]+)-" + flavor
                        + "-" + re.escape(head[:7]) + r"-([1-9][0-9]*)", str(name))
    if not match:
        raise ContractError("NoMount module artifact branch/source/version mismatch")
    suffix = f"{match[2]}-{head[:7]}-dev" if flavor == "dev" else match[2]
    return {"id": "nomount", "metamodule": "true",
            "version": f"{match[1]} ({suffix})", "versionCode": match[2]}


def validate_contract(data: dict) -> None:
    if isinstance(data, dict) and json.dumps(data, sort_keys=True) == json.dumps(LEGACY_CONTRACT, sort_keys=True):
        return
    if not isinstance(data, dict) or set(data) != set(LEGACY_CONTRACT) or type(data.get("schema_version")) is not int or data["schema_version"] != 3:
        raise ContractError("NoMount contract schema is invalid")
    if data["repository"] != LEGACY_CONTRACT["repository"] or data["source_ref"] != "refs/heads/dev":
        raise ContractError("NoMount repository/ref changed")
    for field, length in (("commit", 40), ("kernel_source_tree", 40), ("module_asset_sha256", 64)):
        if not isinstance(data[field], str) or not re.fullmatch(r"[0-9a-f]{%d}" % length, data[field]) or set(data[field]) == {"0"}:
            raise ContractError("NoMount object/digest is malformed")
    props, build = data["module_properties"], data["module_build"]
    if (not isinstance(props, dict) or set(props) != set(LEGACY_CONTRACT["module_properties"])
            or props.get("id") != "nomount" or props.get("metamodule") != "true"
            or not isinstance(props.get("versionCode"), str)
            or not re.fullmatch(r"[1-9][0-9]*", props["versionCode"])):
        raise ContractError("NoMount module properties are malformed")
    if (not isinstance(build, dict) or set(build) != set(LEGACY_CONTRACT["module_build"]) | {"workflow_path", "workflow_name", "artifact_digest"}
            or any(type(build.get(k)) is not int or build[k] <= 0 for k in ("run_id", "artifact_id"))):
        raise ContractError("NoMount upstream build identity is malformed")
    name = data["module_artifact_name"]
    if props != artifact_properties(name, data["commit"], build["head_branch"]):
        raise ContractError("NoMount module version/source mismatch")
    run_id = build["run_id"]
    if (build["head_sha"] != data["commit"] or build["conclusion"] != "success"
            or build["workflow_path"] != ".github/workflows/build.yml" or build["workflow_name"] != "build module"
            or build["run_url"] != f"https://github.com/maxsteeel/nomount/actions/runs/{run_id}"
            or build["artifact_digest"] != "sha256:" + data["module_asset_sha256"]
            or data["module_asset_path"] != f"resources/nomount/{name}.zip"
            or data["module_asset_url"] != f"https://nightly.link/maxsteeel/nomount/actions/runs/{run_id}/{name}.zip"
            or type(data["module_asset_size"]) is not int or not 0 < data["module_asset_size"] <= 8 * 1024 * 1024):
        raise ContractError("NoMount source/module/build pairing is inconsistent")
    if data["commit"] in REVIEWED_REWRITES and data != reviewed_source_rewrite(data["commit"])["new"]:
        raise ContractError("NoMount reviewed rewrite source/module identity changed")


def is_exact_contract(data: dict) -> bool:
    return json.dumps(data, sort_keys=True) == json.dumps(load_contract(CONTRACT_PATH), sort_keys=True)


def load_contract(path: pathlib.Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except (OSError, json.JSONDecodeError) as error:
        raise ContractError(f"cannot read NoMount contract: {error}") from error
    validate_contract(data)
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
    validate_contract(contract)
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


def verify_compiled_config(symbols: dict[str, str], requested_value: str = "y") -> None:
    value = symbols.get("CONFIG_NOMOUNT", "absent")
    if requested_value not in {"y", "n"} or value != requested_value:
        raise SystemExit(
            f"required compiled config is absent: CONFIG_NOMOUNT={requested_value} (observed {value})"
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


def validate_module_structure(path: pathlib.Path, contract: dict | None = None) -> None:
    contract = load_contract(CONTRACT_PATH) if contract is None else contract
    validate_contract(contract)
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > 4096 or sum(info.file_size for info in infos) > 128 * 1024 * 1024:
                raise ContractError("NoMount module ZIP exceeds extraction bounds")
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
            for key, expected in contract["module_properties"].items():
                if properties.get(key) != expected:
                    raise ContractError(f"NoMount module {key} is not {expected}")
    except (OSError, zipfile.BadZipFile) as error:
        raise ContractError(f"invalid NoMount module ZIP: {error}") from error


def verify_module_asset(contract: dict, archive: pathlib.Path) -> None:
    validate_contract(contract)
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
    validate_module_structure(archive, contract)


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
