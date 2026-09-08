#!/usr/bin/env python3
"""Source-bound, ordered pershoot SUSFS fixes shared by both host pipelines.

Discovery audits the live top two commits. Compilation uses only the reviewed
patch bytes; a new live pair requires a reviewed contract update before refresh.
"""

import argparse
import hashlib
import json
import os
import pathlib
import re
import subprocess
import tempfile

try:
    from . import kernel_patches_semantic_freshness as source
except ImportError:
    import kernel_patches_semantic_freshness as source

CONTRACT_PATH = ".github/config/susfs-patches.json"
REPOSITORY = "https://gitlab.com/pershoot/susfs4ksu.git"
SOURCE_REF = "refs/heads/gki-android14-6.1-dev"
SOURCE_PATH = "kernel_patches/fs/susfs.c"
# Reviewed semantic deltas, independent of rebases and commit messages.
PATCH_IDS = ("463892f402ea5c4d1252300f464bcc664f3526e0",
             "8efc2020026f96be2be28330d14d8f9f2ecfc826")
HEX40 = re.compile(r"[0-9a-f]{40}")
# Read-only historical plans predate this migration. They cannot authorize a
# new apply or freeze, and changing any byte of their normalized data loses
# this exception.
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
    if plan.get("susfs_patches") != load_contract(workspace):
        raise ContractError("refresh plan SUSFS patch dependency is missing or changed")


def validate_contract(contract, workspace):
    if (not isinstance(contract, dict)
            or set(contract) != {"schema_version", "repository", "source_ref", "commit", "patches", "open_redirect"}
            or type(contract["schema_version"]) is not int or contract["schema_version"] != 1
            or contract["repository"] != REPOSITORY or contract["source_ref"] != SOURCE_REF
            or contract["open_redirect"] != "y"
            or not isinstance(contract["patches"], list) or len(contract["patches"]) != 2):
        raise ContractError("SUSFS patch contract schema or source scope changed")
    for index, item in enumerate(contract["patches"]):
        if (not isinstance(item, dict)
                or set(item) != {"commit", "parent", "path", "sha256", "patch_id", "before_blob", "after_blob"}
                or any(not HEX40.fullmatch(str(item[k])) for k in ("commit", "parent", "patch_id", "before_blob", "after_blob"))
                or item["patch_id"] != PATCH_IDS[index]
                or item["path"] != f".github/patches/susfs/{item['commit']}.patch"):
            raise ContractError("SUSFS patch commit/order/semantic scope changed")
        path = pathlib.Path(workspace) / item["path"]
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ContractError("SUSFS patch path contains a symlink")
        try:
            raw = path.read_bytes()
        except OSError as error:
            raise ContractError(f"cannot read SUSFS patch: {error}") from error
        if digest(raw) != item["sha256"]:
            raise ContractError("SUSFS patch SHA-256 mismatch")
        if not raw.startswith(f"From {item['commit']} Mon Sep 17 00:00:00 2001\n".encode()):
            raise ContractError("SUSFS patch commit header mismatch")
        if re.findall(rb"^diff --git (.+)$", raw, re.M) != [f"a/{SOURCE_PATH} b/{SOURCE_PATH}".encode()]:
            raise ContractError("SUSFS patch file scope changed")
        patch_id = subprocess.run(["git", "patch-id", "--stable"], input=raw,
                                  capture_output=True, check=True).stdout.decode().split()
        if not patch_id or patch_id[0] != PATCH_IDS[index]:
            raise ContractError("SUSFS patch semantics changed")
    first, last = contract["patches"]
    if (last["parent"] != first["commit"] or contract["commit"] != last["commit"]
            or last["before_blob"] != first["after_blob"]):
        raise ContractError("SUSFS patch parent/order/blob chain changed")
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


def assert_live(contract, live):
    if live != contract["commit"]:
        raise ContractError("pershoot SUSFS source moved; review the new top-two contract before refresh/build")


def remote_head():
    lines = source._run(["git", "ls-remote", "--refs", REPOSITORY, SOURCE_REF]).stdout.decode().splitlines()
    if len(lines) != 1 or lines[0].split()[1:] != [SOURCE_REF]:
        raise ContractError("pershoot SUSFS live ref is ambiguous")
    return lines[0].split()[0]


def audit_repository(contract, repository):
    # Raw headers work even when audit fetches are shallow.
    for item in contract["patches"]:
        if source._raw_commit_parents(repository, item["commit"]) != [item["parent"]]:
            raise ContractError("SUSFS selected commit parent mismatch")
        paths = source.git_text(repository, "diff-tree", "--no-commit-id", "--name-only", "-r",
                                item["parent"], item["commit"], "--").splitlines()
        if paths != [SOURCE_PATH]:
            raise ContractError("SUSFS upstream selected commit file scope changed")
        for revision, key in ((item["parent"], "before_blob"), (item["commit"], "after_blob")):
            if source._blob_identity(repository, revision, SOURCE_PATH) != ("100644", item[key]):
                raise ContractError("SUSFS upstream source blob mismatch")
    return contract


def discover(workspace, repository):
    contract = load_contract(workspace)
    assert_live(contract, remote_head())
    source._run(["git", "init", "--bare", str(repository)])
    source._run(["git", f"--git-dir={repository}", "fetch", "--no-tags", "--depth=3",
                 REPOSITORY, contract["commit"]])
    audit_repository(contract, repository)
    assert_live(contract, remote_head())
    return contract


def verify_applicability(contract, workspace, repository, commit):
    raw = source._run(["git", f"--git-dir={repository}", "show", f"{commit}:{SOURCE_PATH}"]).stdout
    with tempfile.TemporaryDirectory(prefix="susfs-source-audit-") as directory:
        path = pathlib.Path(directory) / SOURCE_PATH
        path.parent.mkdir(parents=True)
        path.write_bytes(raw)
        apply(contract, workspace, directory)
        return {"source_commit": commit, "path": SOURCE_PATH,
                "before_sha256": digest(raw), "after_sha256": digest(path.read_bytes())}


def apply(contract, workspace, source_root):
    validate_contract(contract, workspace)
    target = pathlib.Path(source_root) / SOURCE_PATH
    if target.is_symlink() or not target.is_file():
        raise ContractError("SUSFS source is not a regular file")
    original = target.read_bytes()
    # Stage just the affected source file, with no checkout, and write only once
    # both immutable patches apply without fuzz. A failed pair leaves no half fix.
    with tempfile.TemporaryDirectory(prefix="susfs-patch-apply-") as directory:
        staged = pathlib.Path(directory) / SOURCE_PATH
        staged.parent.mkdir(parents=True)
        staged.write_bytes(original)
        for item in contract["patches"]:
            raw = (pathlib.Path(workspace) / item["path"]).read_bytes()
            if digest(raw) != item["sha256"]:
                raise ContractError("SUSFS patch SHA-256 changed before apply")
            result = subprocess.run(["patch", "--batch", "--forward", "--fuzz=0", "-p1"],
                                    cwd=directory, input=raw, capture_output=True)
            if result.returncode:
                raise ContractError("SUSFS patch does not apply: " + result.stdout.decode(errors="replace"))
        if target.read_bytes() != original:
            raise ContractError("SUSFS source changed during patch validation")
        target.write_bytes(staged.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "freshness", "apply"))
    parser.add_argument("workspace", type=pathlib.Path)
    parser.add_argument("source", type=pathlib.Path, nargs="?")
    args = parser.parse_args()
    try:
        contract = load_contract(args.workspace)
        if args.command == "freshness":
            assert_live(contract, remote_head())
        elif args.command == "apply":
            if args.source is None:
                parser.error("apply requires the SUSFS source directory")
            apply(contract, args.workspace, args.source)
    except (ContractError, source.SemanticFreshnessError) as error:
        parser.error(str(error))
    print(json.dumps(contract, sort_keys=True))


if __name__ == "__main__":
    main()
