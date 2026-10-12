#!/usr/bin/env python3
"""Source-bound, ordered pershoot SUSFS fixes shared by both host pipelines.

Discovery proves the reviewed semantic deltas against the exact live source.
Bounded history adds provenance, without making unchanged fixes expire.
Application derives exact context from the immutable reviewed patch bytes.
"""

import argparse
import difflib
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


def assert_live(contract, live, workspace):
    validate_contract(contract, workspace)
    if not HEX40.fullmatch(str(live)) or live == "0" * 40:
        raise ContractError("pershoot SUSFS source moved to a malformed identity")
    if live != contract["commit"]:
        with tempfile.TemporaryDirectory(prefix="susfs-live-", dir=scratch_directory()) as directory:
            repository = pathlib.Path(directory) / "audit.git"
            fetch_live(repository, live)
            audit_equivalent(contract, workspace, repository, live)
        if remote_head() != live:
            raise ContractError("pershoot SUSFS source moved during semantic review")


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


MAX_REVIEW_COMMITS = 128


def isolated_apply(directory, raw, *options):
    # git apply otherwise discovers enclosing worktrees and silently skips paths
    # outside their cwd prefix. Neither caller Git variables nor parent discovery
    # may influence this data-only staging directory.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(pathlib.Path(directory).resolve().parent)
    return subprocess.run(["git", "apply", *options, "-"], cwd=directory,
                          env=env, input=raw, capture_output=True)


def fetch_live(repository, live):
    if not HEX40.fullmatch(str(live)) or live == "0" * 40:
        raise ContractError("pershoot SUSFS source moved to a malformed identity")
    source._run(["git", "init", "--bare", str(repository)])
    source._run(["git", f"--git-dir={repository}", "fetch", "--no-tags",
                 f"--depth={MAX_REVIEW_COMMITS + 1}", REPOSITORY, live])


def audit_scope(raw, owned, depth, guards):
    # Keep offsets while excluding comments/literals from C scope accounting.
    code = re.sub(rb'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
                  lambda match: re.sub(rb'[^\n]', b' ', match[0]), raw, flags=re.S)
    offset = raw.index(owned)
    first = owned.splitlines()[0]
    if code[offset:offset + len(first)] != first:
        raise ContractError("SUSFS reviewed fix is inside a comment or literal")
    prefix = code[:offset]
    active = []
    for match in re.finditer(rb'^[ \t]*#[ \t]*(if|ifdef|ifndef|elif|else|endif)\b([^\n]*)', prefix, re.M):
        directive = match[1]
        if directive in (b'if', b'ifdef', b'ifndef'):
            active.append(directive + b' ' + match[2].strip())
        elif not active:
            raise ContractError("SUSFS reviewed fix conditional scope is malformed")
        elif directive == b'endif':
            active.pop()
        else:
            active[-1] = directive + b' ' + match[2].strip()
    if prefix.count(b'{') - prefix.count(b'}') != depth or active != guards:
        raise ContractError("SUSFS reviewed fix semantic scope changed")


def audit_patch(patch, patch_id, raw, *, applied=True):
    """Adapt only the observed NULL-error context, never the reviewed +/- lines.

    Audit and application share this in-memory copy of the retained bytes.
    Stable patch IDs include context, so compare replay with this exact copy.
    """
    if patch_id == PATCH_IDS[0]:
        prologue = (
            b"void susfs_get_enabled_features(void __user **user_info) {\n"
            b"\tstruct st_susfs_enabled_features *info = (struct st_susfs_enabled_features *)kzalloc(sizeof(struct st_susfs_enabled_features), GFP_KERNEL);\n"
            b"\tchar *buf_ptr = NULL;\n\t__maybe_unused size_t copied_size = 0;\n")
        if not applied:
            prologue = prologue.replace(b"__maybe_unused ", b"")
        null_error = (
            b"\tint err = 0;\n\n\tif (!info) {\n\t\terr = -ENOMEM;\n"
            b"\t\tif (copy_to_user(&((struct st_susfs_enabled_features __user*)*user_info)->err, &err, sizeof(err)))\n"
            b"\t\t\terr = -EFAULT;\n"
            b'\t\tSUSFS_LOGI("CMD_SUSFS_SHOW_ENABLED_FEATURES -> ret: %d\\n", err);\n'
            b"\t\treturn;\n\t}\n")
        if prologue + null_error in raw:
            # Three trailing context lines before/after upstream's NULL fix.
            # Both alternatives retain the full owning function prologue.
            old = b" \n \tif (!info) {\n \t\tinfo->err = -ENOMEM;\n"
            new = b" \tint err = 0;\n \n \tif (!info) {\n"
            if patch.count(old) != 1:
                raise ContractError("SUSFS reviewed NULL-error patch context changed")
            patch = patch.replace(old, new)
        owners = (b"copy_config_to_buf", b"susfs_get_enabled_features")
    else:
        owners = (None, b"susfs_set_uname")
    hunks = re.split(rb"^@@[^\n]*\n", patch, flags=re.M)[1:]
    if len(hunks) != len(owners):
        raise ContractError("SUSFS reviewed hunk scope changed")
    for index, (hunk, owner) in enumerate(zip(hunks, owners)):
        image = b"".join(line[1:] for line in hunk.splitlines(keepends=True)
                         if line[:1] in (b" ", b"+" if applied else b"-"))
        if raw.count(image) != 1:
            raise ContractError("SUSFS reviewed fix pre/postimage changed or is ambiguous")
        # The helper's hunk starts with the preceding function's closing
        # brace and a comment; its owned bytes start at its declaration.
        owned = b"".join(image.splitlines(keepends=True)[3:]) if patch_id == PATCH_IDS[0] and index == 0 else image
        toolkit_body = patch_id == PATCH_IDS[1] and index == 1
        audit_scope(raw, owned, 1 if toolkit_body else 0,
                    [b"ifdef CONFIG_KSU_SUSFS_SPOOF_UNAME"] if toolkit_body else [])
        if owner is not None:
            functions = re.findall(rb"^[^\n;{}]*\b" + owner + rb"\([^\n]*\) \{\n.*?^\}\n",
                                   raw, flags=re.M | re.S)
            if len(functions) != 1 or owned not in functions[0]:
                raise ContractError("SUSFS reviewed fix function ownership changed or is ambiguous")
    return patch


def audit_equivalent(contract, workspace, repository, live):
    """IDs alone are insufficient: audit each exact delta and its live postimage."""
    validate_contract(contract, workspace)
    if not HEX40.fullmatch(str(live)) or live == "0" * 40:
        raise ContractError("pershoot SUSFS source moved to a malformed identity")
    mode, blob = source._blob_identity(repository, live, SOURCE_PATH)
    if mode != "100644":
        raise ContractError("SUSFS live source mode changed")
    raw = source._run(["git", f"--git-dir={repository}", "show", f"{live}:{SOURCE_PATH}"]).stdout
    patches, audit_ids = {}, {}
    reviewed_ids = {patch_id: patch_id for patch_id in PATCH_IDS}
    for item in contract["patches"]:
        patch_id = item["patch_id"]
        patches[patch_id] = audit_patch((pathlib.Path(workspace) / item["path"]).read_bytes(), patch_id, raw)
        audit_ids[patch_id] = subprocess.run(
            ["git", "patch-id", "--stable"], input=patches[patch_id],
            capture_output=True, check=True).stdout.decode().split()[0]
        # Context-adjusted equivalents must still be unique and ordered in
        # bounded history. Derive their IDs from retained bytes, never a pin.
        reviewed_ids[audit_ids[patch_id]] = patch_id
    commits = source.git_text(repository, "rev-list", f"--max-count={MAX_REVIEW_COMMITS}", live).splitlines()
    selected = {}
    for commit in commits:
        parents = source._raw_commit_parents(repository, commit)
        if len(parents) != 1 or subprocess.run(
                ["git", f"--git-dir={repository}", "cat-file", "-e", parents[0]],
                capture_output=True).returncode:
            continue
        commit_patch = source._run(["git", f"--git-dir={repository}", "show", "--format=email", commit]).stdout
        ids = subprocess.run(["git", "patch-id", "--stable"], input=commit_patch,
                             capture_output=True, check=True).stdout.decode().split()
        if not ids or ids[0] not in reviewed_ids:
            continue
        patch_id = reviewed_ids[ids[0]]
        if patch_id in selected:
            raise ContractError("SUSFS reviewed semantic fix is ambiguous in bounded history")
        paths = source.git_text(repository, "diff-tree", "--no-commit-id", "--name-only", "-r",
                                parents[0], commit, "--").splitlines()
        if paths != [SOURCE_PATH]:
            raise ContractError("SUSFS equivalent fix file scope changed")
        before = source._blob_identity(repository, parents[0], SOURCE_PATH)
        after = source._blob_identity(repository, commit, SOURCE_PATH)
        if before[0] != "100644" or after[0] != "100644":
            raise ContractError("SUSFS equivalent source mode changed")
        selected[patch_id] = dict(commit=commit, parent=parents[0], patch_id=patch_id,
                                  before_blob=before[1], after_blob=after[1], sha256=digest(commit_patch))
    if set(selected) == set(PATCH_IDS):
        first, last = [selected[k] for k in PATCH_IDS]
        if commits.index(first["commit"]) <= commits.index(last["commit"]):
            raise ContractError("SUSFS reviewed semantic fix order changed")
    with tempfile.TemporaryDirectory(prefix="susfs-postimage-", dir=scratch_directory()) as directory:
        path = pathlib.Path(directory) / SOURCE_PATH
        path.parent.mkdir(parents=True)
        path.write_bytes(raw)
        # Reverse both exact deltas, then replay. This rejects reverted/partial
        # fixes even when the historical patch IDs still exist.
        replay = []
        replay_patches = []
        for item in reversed(contract["patches"]):
            patch = patches[item["patch_id"]]
            after = path.read_bytes()
            result = isolated_apply(directory, patch, "--reverse")
            if result.returncode:
                raise ContractError("SUSFS reviewed fix postimage changed at live head")
            before = path.read_bytes()
            # Evidence is the exact source delta, not the age or message of a
            # commit. Reconstructing its stable ID also rejects a skipped apply,
            # partial inverse, or extra delta. This remains bounded even after
            # arbitrarily many unrelated commits or equivalent rebases.
            delta = f"diff --git a/{SOURCE_PATH} b/{SOURCE_PATH}\n".encode() + b"".join(difflib.diff_bytes(difflib.unified_diff,
                before.splitlines(keepends=True), after.splitlines(keepends=True),
                fromfile=f"a/{SOURCE_PATH}".encode(), tofile=f"b/{SOURCE_PATH}".encode()))
            ids = subprocess.run(["git", "patch-id", "--stable"], input=delta,
                                 capture_output=True, check=True).stdout.decode().split()
            if not ids or ids[0] != audit_ids[item["patch_id"]]:
                raise ContractError("SUSFS live replay semantic delta changed")
            replay_patches.append(patch)
            replay.append(dict(patch_id=item["patch_id"], before_sha256=digest(before),
                               after_sha256=digest(after), sha256=digest(delta)))
        for patch in reversed(replay_patches):
            if isolated_apply(directory, patch).returncode:
                raise ContractError("SUSFS semantic replay failed")
        if path.read_bytes() != raw:
            raise ContractError("SUSFS semantic replay changed live source")
    return {"repository": REPOSITORY, "source_ref": SOURCE_REF, "live": live,
            "source_blob": blob, "source_sha256": digest(raw),
            "patches": list(reversed(replay)),
            "history": [selected[k] for k in PATCH_IDS if k in selected]}


def discover(workspace, repository):
    contract = load_contract(workspace)
    live = remote_head()
    fetch_live(repository, live)
    source._run(["git", f"--git-dir={repository}", "fetch", "--no-tags", "--depth=3",
                 REPOSITORY, contract["commit"]])
    audit_repository(contract, repository)
    evidence = audit_equivalent(contract, workspace, repository, live)
    if remote_head() != live:
        raise ContractError("pershoot SUSFS source moved during semantic review")
    # The consumed dependency remains the byte-exact vendored pair. A rebase
    # changes the audit observation, not either family's compiled input identity.
    (repository.parent / "susfs-live-equivalence.json").write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n")
    return contract


def verify_applicability(contract, workspace, repository, commit):
    raw = source._run(["git", f"--git-dir={repository}", "show", f"{commit}:{SOURCE_PATH}"]).stdout
    with tempfile.TemporaryDirectory(prefix="susfs-source-audit-", dir=scratch_directory()) as directory:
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
    with tempfile.TemporaryDirectory(prefix="susfs-patch-apply-", dir=scratch_directory()) as directory:
        staged = pathlib.Path(directory) / SOURCE_PATH
        staged.parent.mkdir(parents=True)
        staged.write_bytes(original)
        for item in contract["patches"]:
            raw = (pathlib.Path(workspace) / item["path"]).read_bytes()
            if digest(raw) != item["sha256"]:
                raise ContractError("SUSFS patch SHA-256 changed before apply")
            retained = raw
            candidates = []
            for applied in (False, True):
                try:
                    candidate = audit_patch(raw, item["patch_id"], staged.read_bytes(), applied=applied)
                except ContractError:
                    continue
                candidates.append((applied, candidate))
            if len(candidates) != 1:
                raise ContractError("SUSFS patch pre/postimage changed or has ambiguous integrated semantics")
            applied, raw = candidates[0]
            forward = isolated_apply(directory, raw, "--check")
            reverse = isolated_apply(directory, raw, "--reverse", "--check")
            if (forward.returncode == 0) != (not applied) or (reverse.returncode == 0) != applied:
                raise ContractError("SUSFS patch does not apply or has ambiguous integrated semantics")
            if forward.returncode == 0:
                before = staged.read_bytes()
                isolated_apply(directory, raw).check_returncode()
                if staged.read_bytes() == before:
                    raise ContractError("SUSFS patch application did not change source")
                audit_patch(retained, item["patch_id"], staged.read_bytes())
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
            assert_live(contract, remote_head(), args.workspace)
        elif args.command == "apply":
            if args.source is None:
                parser.error("apply requires the SUSFS source directory")
            apply(contract, args.workspace, args.source)
    except (ContractError, source.SemanticFreshnessError) as error:
        parser.error(str(error))
    print(json.dumps(contract, sort_keys=True))


if __name__ == "__main__":
    main()
