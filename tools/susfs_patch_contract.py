#!/usr/bin/env python3
"""Exact Baka-native auxiliary-patch inputs shared by both host pipelines.

An empty auxiliary list does not remove the family-specific upstream SUSFS
kernel patch. Its application and Baka source attestation remain owned by the
existing source integration contracts, not by this metadata validator.
"""

import argparse
import hashlib
import json
import os
import pathlib
import subprocess

try:
    from . import bakasu_contract
except ImportError:
    import bakasu_contract

CONTRACT_PATH = ".github/config/susfs-patches.json"
# Exact historical plans are read-only exceptions, never new apply authority.
HISTORICAL_PLANS = {
    "8872f97772955bfcca71dc25e5bb316275e86cb577de9b9a0a7fa09ae18e8340",
    "0cce704346af0935811464b7f793ba9ae43d27607cce1383e7e7640a96486a84",
    "b4cb632211fa6fce270476f08b70b7e7c1beb12c024bf2bdabb8343e1143b091",
    "c04cc14be64f71529a5195d931d0438b3a8c59c30c1c9f049adaa0062cc8ee9a",
}


class ContractError(RuntimeError):
    pass


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def identity_digest(contract):
    return digest(json.dumps(contract, sort_keys=True, separators=(",", ":")).encode())


def validate_plan_identity(plan, workspace, *, historical=False):
    if historical and identity_digest(plan) in HISTORICAL_PLANS:
        return
    baseline = load_contract(workspace)
    expected = bakasu_contract.patches(bakasu_contract.validate_identity(plan.get('kernelsu')))
    actual = plan.get("susfs_patches")
    if (baseline != bakasu_contract.SUSFS_PATCHES or actual != expected
            or type(actual["root_identity"]["version"]) is not int
            or identity_digest(actual) != identity_digest(expected)):
        raise ContractError("refresh plan SUSFS patch dependency is missing or changed")


def validate_contract(contract, workspace):
    expected = bakasu_contract.SUSFS_PATCHES
    if (not isinstance(contract, dict)
            or type(contract.get("schema_version")) is not int
            or contract != expected
            or identity_digest(contract) != identity_digest(expected)):
        raise ContractError("BakaSU auxiliary-patch schema, root identity or inputs changed")
    return contract


def load_contract(workspace):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ContractError("duplicate SUSFS contract key")
            result[key] = value
        return result
    try:
        contract = json.loads((pathlib.Path(workspace) / CONTRACT_PATH).read_text(), object_pairs_hook=unique)
    except (OSError, ValueError) as error:
        raise ContractError(f"cannot read SUSFS contract: {error}") from error
    return validate_contract(contract, workspace)


def scratch_directory():
    # tempfile must never silently fall back to /tmp on a runner.
    try:
        from . import disk_storage as storage
    except ImportError:
        import disk_storage as storage
    path = pathlib.Path(os.environ.get("TMPDIR", str(pathlib.Path.home() / "Downloads/susfs-audit")))
    storage.safe(path)
    ancestor = path
    while not ancestor.exists():
        ancestor = ancestor.parent
    storage.disk(ancestor)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def isolated_apply(directory, raw, *options):
    # git apply otherwise discovers enclosing worktrees and silently skips paths
    # outside their cwd prefix. Neither caller Git variables nor parent discovery
    # may influence this data-only staging directory.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(pathlib.Path(directory).resolve().parent)
    return subprocess.run(["git", "apply", *options, "-"], cwd=directory,
                          env=env, input=raw, capture_output=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate",))
    parser.add_argument("workspace", type=pathlib.Path)
    args = parser.parse_args()
    try:
        contract = load_contract(args.workspace)
    except ContractError as error:
        parser.error(str(error))
    print(json.dumps(contract, sort_keys=True))


if __name__ == "__main__":
    main()
