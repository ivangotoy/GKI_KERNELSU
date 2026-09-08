#!/usr/bin/env python3
"""Write source and payload identity inside the flashable ZIP before packaging."""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import subprocess

try:
    from . import refresh_android12_components as android12
    from . import gki_6_6_contract as android15
except ImportError:
    import refresh_android12_components as android12
    import gki_6_6_contract as android15


def provenance(family: str, workspace: pathlib.Path, image: pathlib.Path) -> dict:
    if family == "android15":
        profile = json.loads((workspace / ".github/config/android15-6.6.json").read_text())
        android15.validate_target(profile)
        identity = {"profile": profile}
        filename = profile["build_identity"]["artifact_stem"] + ".zip"
    elif family == "android12":
        text = (workspace / "build-gki-5.10.sh").read_text()
        value = lambda name: android12.one_assignment(text, name)
        filename = android12.source_derived_contract(text)["output_name"]
        identity = {
            "source": android12.selected_source_identity(text),
            "resolved_manifest": android12.resolved_manifest_identity(text),
            "build": {name: value(name) for name in (
                "TARGET_VERSION", "KMI_GENERATION", "LTO_MODE", "FEATURE_SET",
                "EXPECTED_KERNEL_RELEASE", "EXPECTED_NORMAL_IMAGE_SHA256",
                "EXPECTED_NORMALIZED_CONFIG_SHA256", "CONFIG_HASH_CALIBRATION_SOURCE",
            )},
            "toolchain": {name: value(name) for name in (
                "TOOLCHAIN_NAME", "TOOLCHAIN_REPOSITORY_COMMIT",
                "TOOLCHAIN_TREE_SHA256", "TOOLCHAIN_CLANG_SHA256",
                "TOOLCHAIN_LLD_SHA256", "TOOLCHAIN_CLANG_VERSION", "TOOLCHAIN_LLD_VERSION",
            )},
            "components": {name: value(name) for name in (
                "KERNEL_PATCHES_COMMIT", "ANYKERNEL_COMMIT", "KERNELSU_COMMIT",
                "KERNELSU_BASE_COMMIT", "SUSFS_COMMIT", "BASEBAND_GUARD_COMMIT", "DROIDSPACES_COMMIT",
            )},
        }
    else:
        raise ValueError("unsupported Android family")
    digest = hashlib.sha256()
    with image.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return {
        "schema_version": 1,
        "kind": "gki-archive-provenance",
        "family": family,
        "filename": filename,
        "repository_commit": subprocess.check_output(
            ["git", "-C", str(workspace), "rev-parse", "HEAD"], text=True,
        ).strip(),
        "identity": identity,
        "payload": {"name": "Image", "size": image.stat().st_size, "sha256": digest.hexdigest()},
        "nomount": json.loads((workspace / ".github/config/nomount.json").read_text()),
        "susfs_patches": json.loads((workspace / ".github/config/susfs-patches.json").read_text()),
        "runtime_validation": "not established by this build",
        "archive_hash_policy": "The external provenance records the final ZIP hash to avoid self-reference.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--family", choices=("android12", "android15"), required=True)
    parser.add_argument("--workspace", type=pathlib.Path, required=True)
    parser.add_argument("--image", type=pathlib.Path, required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    data = provenance(args.family, args.workspace, args.image)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
    args.output.chmod(0o644)


if __name__ == "__main__":
    main()
