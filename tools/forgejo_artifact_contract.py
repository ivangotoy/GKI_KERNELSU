#!/usr/bin/env python3
"""Stage and validate canonical Forgejo Actions flashable artifacts.

stage: extract a built flash ZIP into the directory the workflow uploads.
check: compare a downloaded artifact ZIP with its family's entry in the build record (last-build.json).
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import pathlib
import shutil
import stat
import subprocess
import sys
import zipfile
import zlib


REQUIRED_ROOT_FILES = {
    "Image",
    "anykernel.sh",
    "META-INF/com/google/android/update-binary",
    "tools/ak3-core.sh",
}
RAM_BACKED_FILESYSTEMS = {"devtmpfs", "ramfs", "tmpfs"}


class ContractError(RuntimeError):
    """A flashable artifact violates the canonical Actions contract."""


def _safe_name(name: str) -> pathlib.PurePosixPath:
    candidate = name[:-1] if name.endswith("/") else name
    path = pathlib.PurePosixPath(candidate)
    if (
        not candidate
        or name.startswith("/")
        or "\\" in name
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts)
        or (path.parts and len(path.parts[0]) == 2 and path.parts[0][1] == ":")
    ):
        raise ContractError(f"unsafe ZIP member: {name!r}")
    return path


def archive_files(archive_path: pathlib.Path) -> dict[str, tuple[bytes, int]]:
    """Return validated regular-file content and modes from an AnyKernel ZIP."""
    try:
        archive = zipfile.ZipFile(archive_path)
    except (OSError, zipfile.BadZipFile) as error:
        raise ContractError(f"invalid ZIP archive {archive_path}: {error}") from error

    with archive:
        bad_crc = archive.testzip()
        if bad_crc is not None:
            raise ContractError(f"ZIP CRC failure: {bad_crc}")

        infos = archive.infolist()
        names = [info.filename for info in infos]
        if len(names) != len(set(names)):
            raise ContractError("ZIP contains duplicate paths")

        files: dict[str, tuple[bytes, int]] = {}
        for info in infos:
            path = _safe_name(info.filename)
            file_type = (info.external_attr >> 16) & 0o170000
            if info.is_dir():
                if file_type not in (0, stat.S_IFDIR):
                    raise ContractError(f"non-directory ZIP member: {info.filename}")
                continue
            if file_type not in (0, stat.S_IFREG):
                raise ContractError(f"special ZIP member rejected: {info.filename}")
            mode = (info.external_attr >> 16) & 0o777
            normalized_path = path.as_posix()
            if normalized_path in files:
                raise ContractError(
                    f"duplicate normalized regular-file path: {normalized_path}"
                )
            files[normalized_path] = (archive.read(info), mode or 0o644)

    paths = set(files)
    nested_zips = sorted(path for path in paths if pathlib.PurePosixPath(path).suffix.lower() == ".zip")
    if nested_zips:
        raise ContractError(f"artifact contains nested ZIP files: {nested_zips}")

    bypass = sorted(path for path in paths if "bypass" in pathlib.PurePosixPath(path).name.lower())
    if bypass:
        raise ContractError(f"bypass payloads are forbidden: {bypass}")

    image_payloads = sorted(
        path
        for path in paths
        if pathlib.PurePosixPath(path).name.startswith("Image")
    )
    if image_payloads != ["Image"]:
        raise ContractError(
            "artifact payload contract is exactly one root Image; "
            f"found {image_payloads}"
        )

    missing = sorted(REQUIRED_ROOT_FILES - paths)
    if missing:
        raise ContractError(f"root AnyKernel layout is missing: {missing}")
    for required in REQUIRED_ROOT_FILES:
        if not files[required][0]:
            raise ContractError(f"required AnyKernel file is empty: {required}")
    return files


def validate_tree(
    canonical_zip: pathlib.Path, staged_directory: pathlib.Path
) -> None:
    """Require a staged directory to exactly equal canonical ZIP extraction."""
    expected = archive_files(canonical_zip)
    if not staged_directory.is_dir() or staged_directory.is_symlink():
        raise ContractError(f"staged artifact is not a real directory: {staged_directory}")

    actual_paths: set[str] = set()
    for path in staged_directory.rglob("*"):
        relative = path.relative_to(staged_directory).as_posix()
        if path.is_symlink() or (not path.is_dir() and not path.is_file()):
            raise ContractError(f"staged artifact contains a special path: {relative}")
        if path.is_file():
            actual_paths.add(relative)

    expected_paths = set(expected)
    if actual_paths != expected_paths:
        raise ContractError(
            "staged inventory differs from canonical ZIP extraction: "
            f"missing={sorted(expected_paths - actual_paths)} "
            f"extra={sorted(actual_paths - expected_paths)}"
        )

    for relative, (data, mode) in expected.items():
        path = staged_directory / relative
        if path.read_bytes() != data:
            raise ContractError(f"staged bytes differ from canonical ZIP: {relative}")
        actual_mode = stat.S_IMODE(path.stat().st_mode)
        if actual_mode != mode:
            raise ContractError(
                f"staged mode differs from canonical ZIP: {relative}: "
                f"{actual_mode:o} != {mode:o}"
            )


def _require_disk_backed(path: pathlib.Path) -> None:
    try:
        result = subprocess.run(
            ["findmnt", "--noheadings", "--output", "FSTYPE", "--target", str(path)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ContractError(f"cannot determine staging filesystem for {path}") from error
    filesystem = sorted(set(result.stdout.strip().splitlines()))
    if len(filesystem) != 1 or not filesystem[0]:
        raise ContractError(f"ambiguous staging filesystem for {path}: {filesystem}")
    if filesystem[0].lower() in RAM_BACKED_FILESYSTEMS:
        raise ContractError(
            f"artifact staging must be disk-backed, not {filesystem[0]}: {path}"
        )


def stage(canonical_zip: pathlib.Path, destination: pathlib.Path) -> None:
    """Extract canonical content into a new disk-backed directory and revalidate it."""
    canonical_zip = canonical_zip.resolve(strict=True)
    if destination.exists() or destination.is_symlink():
        raise ContractError(f"refusing non-clean staging destination: {destination}")
    parent = destination.parent.resolve(strict=True)
    _require_disk_backed(parent)
    expected = archive_files(canonical_zip)

    destination.mkdir(mode=0o700)
    try:
        for relative, (data, mode) in expected.items():
            output = destination / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(data)
            output.chmod(mode)
        validate_tree(canonical_zip, destination)
    except BaseException:
        shutil.rmtree(destination)
        raise


def check(artifact: pathlib.Path, record_path: pathlib.Path) -> str:
    """Require a downloaded artifact to be the build its family's record in last-build.json describes."""
    files = archive_files(artifact)
    if "gki-provenance.json" not in files:
        raise ContractError("artifact has no gki-provenance.json")
    try:
        provenance = json.loads(files["gki-provenance.json"][0])
        record = json.loads(record_path.read_text())["artifacts"][provenance["family"]]
    except (ValueError, KeyError, TypeError) as error:
        raise ContractError(f"no build record for this artifact in {record_path}: {error!r}") from error
    differing = sorted(key for key, value in provenance.items() if record.get(key) != value)
    if differing:
        raise ContractError(f"gki-provenance.json differs from the build record: {differing}")
    expected = set(record["flash_zip"]["inventory"])
    if set(files) != expected:
        raise ContractError(f"artifact inventory differs from the build record: missing={sorted(expected - set(files))} "
                            f"extra={sorted(set(files) - expected)}")
    image = files["Image"][0]
    recorded = record["verified_image"]
    sha256 = hashlib.sha256(image).hexdigest()
    if {"sha256": sha256, "size": len(image)} != recorded["image"]:
        raise ContractError(f"Image sha256 {sha256} differs from the build record {recorded['image']['sha256']}")
    start = image.find(b"IKCFG_ST")
    end = image.find(b"IKCFG_ED", start + 8)
    if start < 0 or end < 0:
        raise ContractError("embedded IKCONFIG markers are missing from the Image")
    try:
        config = gzip.decompress(image[start + 8:end])
    except (OSError, EOFError, zlib.error) as error:
        raise ContractError(f"embedded IKCONFIG cannot be read: {error}") from error
    if hashlib.sha256(config).hexdigest() != recorded["config_sha256"]:
        raise ContractError("embedded IKCONFIG differs from the build record")
    if b'\nCONFIG_DEFAULT_TCP_CONG="cubic"\n' not in b"\n" + config:
        raise ContractError('embedded IKCONFIG does not set CONFIG_DEFAULT_TCP_CONG="cubic"')
    return f"{provenance['artifact']}: matches the build record of run {record['run']} (Image sha256 {sha256})"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    stage_parser = commands.add_parser("stage")
    stage_parser.add_argument("canonical_zip", type=pathlib.Path)
    stage_parser.add_argument("destination", type=pathlib.Path)

    check_parser = commands.add_parser("check")
    check_parser.add_argument("artifact", type=pathlib.Path)
    check_parser.add_argument("--record", type=pathlib.Path, default=pathlib.Path("last-build.json"))
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.command == "stage":
            stage(args.canonical_zip, args.destination)
        elif args.command == "check":
            print(check(args.artifact, args.record))
        else:  # pragma: no cover
            raise AssertionError(args.command)
    except KeyError as error:
        print(f"ERROR: the build record has no field {error}", file=sys.stderr)
        return 1
    except (ContractError, OSError, TypeError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
