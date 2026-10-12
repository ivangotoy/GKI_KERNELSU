#!/usr/bin/env python3
"""Prove official forward freshness of KernelSU's complete consumed kernel inputs.

The synchronization point owns version/tag identity. Observed fork and official
tips are separate evidence, never replacement version bases. Only the hash-bound
Android15 reviewed pair can cross its explicitly authorized history rewrite.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import pathlib
import re
import subprocess
import tempfile

OFFICIAL = "https://github.com/KernelSU-Next/KernelSU-Next.git"
FORK = "https://github.com/pershoot/KernelSU-Next.git"
HEX40 = re.compile(r"[0-9a-f]{40}")
FIELD = "official_kernel_freshness"
REWRITE_RELATION = "authorized-kernelsu-history-rewrite"
REWRITE_PATH = pathlib.Path(__file__).resolve().parents[1] / "reproducibility/kernelsu-reviewed-rewrite.json"
REWRITE_SHA256 = "9b840ac92e5b72876e26500607cedea13a4f8dd364098e2fa1fb88e0438c2bab"
REWRITE_EVIDENCE_KEYS = ("family", "authorization_sha256", "predecessor", "old_tree", "new_tree",
                         "rewrite_merge_base", "ahead_commit_count", "behind_commit_count")


class FreshnessError(ValueError):
    pass


def exact(actual, expected) -> bool:
    # JSON equality must not accept bools as integer evidence.
    return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def reviewed_rewrite() -> dict:
    raw = REWRITE_PATH.read_bytes()
    if hashlib.sha256(raw).hexdigest() != REWRITE_SHA256:
        raise FreshnessError("KernelSU rewrite authorization hash changed")
    return json.loads(raw)


def historical_proof(proof: dict, schema: int) -> dict:
    result = dict(proof)
    if schema == 2:
        result["schema_version"] = 2
        del result["observed_fork_dev_head"]
    return result


def validate_rewrite_context(context: dict, integration: str, base: str) -> dict:
    authorization = reviewed_rewrite()
    if (not isinstance(context, dict)
            or ("selected" in context and not isinstance(context["selected"], dict))
            or set(context) != ({"family", "authorization_sha256", "predecessor"}
                                | ({"selected"} if "selected" in context else set()))
            or context["family"] != "android15-6.6"
            or context["family"] != authorization["family"]
            or context["authorization_sha256"] != REWRITE_SHA256
            or base != authorization["new"]["proof"]["sync_commit"]
            or integration != context.get("selected", {}).get("integration", authorization["new"]["proof"]["integration"])):
        raise FreshnessError("KernelSU rewrite is not the exact authorized Android15 pair")
    old = authorization["old"]["proof"]
    record = context["predecessor"]
    validate_recorded(record, old["integration"], old["sync_commit"], old["identity"])
    if not exact(record, historical_proof(old, record["schema_version"])):
        raise FreshnessError("KernelSU rewrite predecessor differs from the authorized observation")
    if "selected" in context:
        selected = context["selected"]
        if (not isinstance(selected, dict) or set(selected) != {"integration", "tree", "history", "anchor_history"}
                or HEX40.fullmatch(str(selected["integration"])) is None
                or selected["integration"] in {old["integration"], authorization["new"]["proof"]["integration"]}
                or selected["tree"] != authorization["new"]["tree"]):
            raise FreshnessError("KernelSU selected integration tree/commit changed")
        for history in (selected["history"], selected["anchor_history"]):
            if (not isinstance(history, dict) or set(history) != {"merge_base", "ahead_commit_count", "behind_commit_count"}
                    or HEX40.fullmatch(str(history["merge_base"])) is None
                    or any(type(history[key]) is not int or history[key] < 0
                           for key in ("ahead_commit_count", "behind_commit_count"))):
                raise FreshnessError("KernelSU selected integration history is malformed")
        authorization = copy.deepcopy(authorization)
        authorization["new"]["proof"]["integration"] = integration
        authorization["history"]["integration"] = selected["history"]
    return authorization


def selected_integration(repo: pathlib.Path, integration: str) -> dict:
    """Reconstruct full-tree and both histories without changing authorization."""
    authorization = reviewed_rewrite()
    if git(repo, "rev-parse", integration + "^{tree}") != authorization["new"]["tree"]:
        raise FreshnessError("KernelSU selected integration full tree changed")
    def history(old):
        return {"merge_base": git(repo, "merge-base", "--all", old, integration),
                "ahead_commit_count": int(git(repo, "rev-list", "--count", old + ".." + integration)),
                "behind_commit_count": int(git(repo, "rev-list", "--count", integration + ".." + old))}
    return {"integration": integration, "tree": authorization["new"]["tree"],
            "history": history(authorization["old"]["proof"]["integration"]),
            "anchor_history": history(authorization["new"]["proof"]["integration"])}


def rewrite_component(authorization: dict, name: str, context: dict) -> dict:
    integration = name == "kernelsu_next"
    pin, tree, history = (("integration", "tree", "integration") if integration
                          else ("sync_commit", "base_tree", "base"))
    return {"old": authorization["old"]["proof"][pin],
            "new": authorization["new"]["proof"][pin], "relation": REWRITE_RELATION,
            **context, "old_tree": authorization["old"][tree], "new_tree": authorization["new"][tree],
            **{("rewrite_merge_base" if key == "merge_base" else key): value
               for key, value in authorization["history"][history].items()}}


def rewrite_plan_context(plan: dict) -> dict | None:
    parts = plan.get("components", {})
    if not any(isinstance(item, dict) and item.get("relation") == REWRITE_RELATION
               for item in parts.values()):
        return None
    if "KERNELSU_COMMIT" in parts or not {"kernelsu_next", "kernelsu_base"} <= parts.keys():
        raise FreshnessError("KernelSU rewrite is Android15-only")
    item = parts["kernelsu_next"]
    context = {key: item.get(key) for key in ("family", "authorization_sha256", "predecessor")}
    if "selected" in item:
        context["selected"] = item["selected"]
    authorization = validate_rewrite_context(context, item.get("new"), parts["kernelsu_base"].get("new"))
    for name, ref in (("kernelsu_next", "refs/heads/dev-susfs"), ("kernelsu_base", "refs/heads/dev")):
        component = parts[name]
        evidence = {key: value for key, value in component.items() if key not in {"name", "url", "ref"}}
        if (component.get("url") != FORK or component.get("ref") != ref
                or not exact(evidence, rewrite_component(authorization, name, context))):
            raise FreshnessError("KernelSU rewrite component pair/evidence changed")
    return context


def audit_rewrite_pair(repo: pathlib.Path, authorization: dict) -> None:
    for side in ("old", "new"):
        value = authorization[side]
        proof = value["proof"]
        for pin, tree in (("integration", "tree"), ("sync_commit", "base_tree")):
            if git(repo, "rev-parse", f"{proof[pin]}^{{tree}}") != value[tree]:
                raise FreshnessError("KernelSU authorized rewrite tree changed")
        if git(repo, "merge-base", "--all", proof["integration"], proof["sync_commit"]) != proof["sync_commit"]:
            raise FreshnessError("KernelSU authorized rewrite synchronization changed")
    for label, pin in (("integration", "integration"), ("base", "sync_commit")):
        old, new = (authorization[side]["proof"][pin] for side in ("old", "new"))
        actual = {"merge_base": git(repo, "merge-base", "--all", old, new),
                  "ahead_commit_count": int(git(repo, "rev-list", "--count", f"{old}..{new}")),
                  "behind_commit_count": int(git(repo, "rev-list", "--count", f"{new}..{old}"))}
        if not exact(actual, authorization["history"][label]):
            raise FreshnessError("KernelSU authorized rewrite history changed")


def reprove_rewrite(fork_repo: pathlib.Path, official_repo: pathlib.Path, context: dict,
                    integration: str, base: str, fork_url: str, official_url: str) -> dict:
    validate_rewrite_context(context, integration, base)
    authorization = reviewed_rewrite()
    # Rewritten old objects may no longer be reachable from advertised refs.
    # Fetch the exact immutable objects; a missing object is a hard failure.
    for side in ("old", "new"):
        proof = authorization[side]["proof"]
        for repo, url, commits in ((fork_repo, fork_url, (proof["integration"], proof["sync_commit"])),
                                   (official_repo, official_url, (proof["sync_commit"],))):
            for commit in commits:
                try:
                    git(repo, "cat-file", "-e", f"{commit}^{{commit}}")
                except FreshnessError:
                    run("git", f"--git-dir={repo}", "fetch", "--no-tags", url, commit)
        reconstructed = prove(fork_repo, official_repo, proof["integration"], proof["sync_commit"],
                              proof["observed_official_head"], proof["observed_fork_dev_head"])
        if not exact(reconstructed, proof):
            raise FreshnessError("KernelSU authorized rewrite original proof changed")
    audit_rewrite_pair(fork_repo, authorization)
    if "selected" in context:
        if not exact(selected_integration(fork_repo, integration), context["selected"]):
            raise FreshnessError("KernelSU selected integration evidence changed")
        selected = prove(fork_repo, official_repo, integration, base,
                         authorization["new"]["proof"]["observed_official_head"],
                         authorization["new"]["proof"]["observed_fork_dev_head"])
        if not exact(selected, {**authorization["new"]["proof"], "integration": integration}):
            raise FreshnessError("KernelSU selected integration identity/consumed proof changed")
    return authorization


def run(*args: str) -> bytes:
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", LC_ALL="C")
    # Do not inherit injected Git config, credentials, or repository selection.
    for key in list(env):
        if key.startswith("GIT_CONFIG_") and key not in {"GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL"}:
            del env[key]
        if key in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"}:
            del env[key]
    try:
        return subprocess.run(args, env=env, check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=600).stdout
    except (subprocess.SubprocessError, OSError) as error:
        raise FreshnessError(f"KernelSU proof command failed: {args}: {getattr(error, 'stderr', b'')!r}") from error


def git(repo: pathlib.Path, *args: str) -> str:
    return run("git", f"--git-dir={repo}", *args).decode().strip()


def snapshot(url: str, fork: bool) -> dict:
    patterns = ["HEAD", "refs/heads/dev", "refs/heads/dev-susfs"] if fork else ["refs/heads/dev"]
    raw = run("git", "ls-remote", "--symref", "--refs" if not fork else "--exit-code",
              url, *patterns, "refs/tags/*")
    refs = {}
    default = None
    try:
        for line in raw.decode("utf-8").splitlines():
            if line == "ref: refs/heads/dev\tHEAD" and fork and default is None:
                default = "refs/heads/dev"
                continue
            fields = line.split("\t")
            if len(fields) != 2 or not HEX40.fullmatch(fields[0]) or fields[1] in refs:
                raise FreshnessError("malformed or ambiguous KernelSU remote refs")
            sha, ref = fields
            if ref not in patterns and not re.fullmatch(r"refs/tags/[^\s~^:?*\[\\]+(?:\^\{\})?", ref):
                raise FreshnessError("unexpected KernelSU remote ref")
            refs[ref] = sha
    except UnicodeError as error:
        raise FreshnessError("malformed KernelSU remote encoding") from error
    if "refs/heads/dev" not in refs or (fork and (
            default != "refs/heads/dev" or refs.get("HEAD") != refs["refs/heads/dev"]
            or "refs/heads/dev-susfs" not in refs)):
        raise FreshnessError("KernelSU exact branch/default binding is absent or changed")
    # Peeled lines are checked against fetched tag objects below as well.
    return {"refs": refs, "default": default}


def fetch(repo: pathlib.Path, url: str, observed: dict, fork: bool) -> None:
    run("git", "init", "--bare", str(repo))
    specs = ["+refs/heads/dev:refs/heads/dev", "+refs/tags/*:refs/tags/*"]
    if fork:
        specs.append("+refs/heads/dev-susfs:refs/heads/dev-susfs")
    run("git", f"--git-dir={repo}", "fetch", "--force", "--no-tags", url, *specs)
    if git(repo, "rev-parse", "--is-shallow-repository") != "false":
        raise FreshnessError("KernelSU identity history is shallow")
    local = dict(line.split(" ", 1)[::-1] for line in git(repo, "show-ref").splitlines())
    expected = {k: v for k, v in observed["refs"].items() if k != "HEAD" and not k.endswith("^{}")}
    if local != expected:
        raise FreshnessError("KernelSU remote/fetch binding changed")
    for ref, sha in observed["refs"].items():
        if ref.endswith("^{}") and git(repo, "rev-parse", ref) != sha:
            raise FreshnessError("KernelSU peeled tag binding changed")


def kernel(repo: pathlib.Path, commit: str) -> dict:
    """Close kernel/ over Git symlinks, never over checkout/host filesystem paths.

    Directory targets contribute their entire trees. Ancestor directories used
    only to locate targets do not bind unrelated siblings. Bound traversal size,
    directory depth and link expansion; unsupported or unresolved inputs fail.
    """
    nodes = {"": ("040000", "tree", git(repo, "rev-parse", f"{commit}^{{tree}}"))}
    directories, consumed, links = {}, {}, {}

    def children(path):
        if path not in directories:
            raw = run("git", f"--git-dir={repo}", "ls-tree", "-z", nodes[path][2])
            paths = []
            for line in raw.split(b"\0"):
                if not line:
                    continue
                try:
                    metadata, name = line.decode("utf-8").split("\t", 1)
                    mode, kind, oid = metadata.split(" ")
                except (UnicodeError, ValueError) as error:
                    raise FreshnessError("KernelSU consumed tree encoding is unsafe") from error
                if name in {"", ".", "..", ".git"} or "/" in name or not HEX40.fullmatch(oid):
                    raise FreshnessError("KernelSU consumed tree entry is unsafe")
                child = f"{path}/{name}" if path else name
                if child in nodes:
                    raise FreshnessError("KernelSU consumed tree entry is ambiguous")
                nodes[child] = (mode, kind, oid)
                paths.append(child)
                if len(nodes) > 100000:
                    raise FreshnessError("KernelSU consumed inventory exceeds traversal bound")
            directories[path] = paths
        return directories[path]

    def entry(path):
        mode, kind, oid = nodes[path]
        return f"{mode} {kind} {oid}\t{path}"

    def resolve(path, active=(), budget=None):
        budget = [40] if budget is None else budget
        if path in active or budget[0] == 0:
            raise FreshnessError("KernelSU consumed symlink cycle or expansion bound")
        budget[0] -= 1
        raw = run("git", f"--git-dir={repo}", "cat-file", "blob", nodes[path][2])
        try:
            target = raw.decode("utf-8")
        except UnicodeError as error:
            raise FreshnessError("KernelSU consumed symlink encoding is unsafe") from error
        if not target or len(raw) > 4096 or target.startswith("/") or "\0" in target:
            raise FreshnessError("KernelSU consumed symlink target is unsafe")
        current = path.rpartition("/")[0]
        for part in target.split("/"):
            if nodes[current][:2] != ("040000", "tree"):
                raise FreshnessError("KernelSU consumed symlink traverses a non-directory")
            if part in {"", "."}:
                continue
            if part == "..":
                if not current:
                    raise FreshnessError("KernelSU consumed symlink escapes repository")
                current = current.rpartition("/")[0]
                continue
            if part == ".git":
                raise FreshnessError("KernelSU consumed symlink targets Git metadata")
            children(current)
            current = f"{current}/{part}" if current else part
            if current not in nodes:
                raise FreshnessError("KernelSU consumed symlink target is unresolved")
            if nodes[current][:2] == ("120000", "blob"):
                current = resolve(current, (*active, path), budget)
        if git(repo, "cat-file", "-t", nodes[current][2]) != nodes[current][1]:
            raise FreshnessError("KernelSU consumed symlink target object type disagrees")
        links[path] = entry(current)
        return current

    def visit(path, active=()):
        if path in active or len(active) >= 256:
            raise FreshnessError("KernelSU consumed directory cycle or depth bound")
        if path in consumed:
            return
        mode, kind, _ = nodes[path]
        if (mode, kind) not in {("040000", "tree"), ("100644", "blob"),
                                ("100755", "blob"), ("120000", "blob")}:
            raise FreshnessError("KernelSU consumed object mode/type is unsupported")
        if mode == "040000":
            for child in children(path):
                visit(child, (*active, path))
        elif mode == "120000":
            visit(resolve(path), (*active, path))
        consumed[path] = entry(path)

    children("")
    if nodes.get("kernel", ())[:2] != ("040000", "tree"):
        raise FreshnessError("KernelSU consumed kernel is not a tree")
    visit("kernel")
    # Include intermediate links followed while resolving a target's components.
    while pending := set(links) - set(consumed):
        for path in sorted(pending):
            visit(path)
    tree = git(repo, "rev-parse", f"{commit}:kernel")
    entries = b"".join(consumed[path].encode("utf-8") + b"\0" for path in sorted(consumed))
    blobs = {}
    for path in ("kernel/setup.sh", "kernel/Kbuild"):
        entry = git(repo, "ls-tree", commit, "--", path)
        if re.fullmatch(r"100(?:644|755) blob [0-9a-f]{40}\t" + re.escape(path), entry) is None:
            raise FreshnessError(f"KernelSU consumed identity dependency is absent: {path}")
        blobs[path] = entry
    return {"tree": tree, "entries_sha256": hashlib.sha256(entries).hexdigest(),
            "resolved_links": dict(sorted(links.items())), **blobs}


def identity(repo: pathlib.Path, base: str) -> dict:
    tag = git(repo, "describe", "--tags", "--abbrev=0", base)
    if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag) is None:
        raise FreshnessError("KernelSU derived tag is malformed")
    return {"version": 30000 + int(git(repo, "rev-list", "--count", base)),
            "tag": tag, "tag_object": git(repo, "rev-parse", f"refs/tags/{tag}"),
            "tag_commit": git(repo, "rev-parse", f"refs/tags/{tag}^{{commit}}")}


def prove(fork_repo: pathlib.Path, official_repo: pathlib.Path,
          integration: str, base: str, head: str, fork_head: str | None = None) -> dict:
    fork_head = base if fork_head is None else fork_head
    for value in (integration, base, head, fork_head):
        if not isinstance(value, str) or HEX40.fullmatch(value) is None:
            raise FreshnessError("KernelSU proof commit is malformed")
    if (git(fork_repo, "merge-base", "--all", integration, fork_head) != base
            or git(fork_repo, "merge-base", "--all", base, fork_head) != base):
        raise FreshnessError("KernelSU integration fork synchronization point changed")
    if git(official_repo, "merge-base", "--all", base, head) != base:
        raise FreshnessError("official KernelSU is not a forward descendant of the sync commit")
    # Import the official history into the task-owned fork audit for exact merge-base.
    run("git", f"--git-dir={fork_repo}", "fetch", "--no-tags", str(official_repo), head)
    if git(fork_repo, "merge-base", "--all", integration, head) != base:
        raise FreshnessError("KernelSU integration official synchronization point changed")
    consumed = kernel(official_repo, base)
    if consumed != kernel(official_repo, head):
        raise FreshnessError("official KernelSU consumed kernel inputs changed; latest integration required")
    if consumed != kernel(fork_repo, base) or consumed != kernel(fork_repo, fork_head):
        raise FreshnessError("fork KernelSU consumed kernel inputs changed; latest integration required")
    derived = identity(official_repo, base)
    if derived != identity(fork_repo, base):
        raise FreshnessError("KernelSU fork/official tag-derived identity differs")
    return {"schema_version": 3, "official_repository": OFFICIAL, "official_ref": "refs/heads/dev",
            "fork_repository": FORK, "integration_ref": "refs/heads/dev-susfs", "base_ref": "refs/heads/dev",
            "integration": integration, "sync_commit": base, "observed_official_head": head,
            "observed_fork_dev_head": fork_head,
            "official_forward_count": int(git(official_repo, "rev-list", "--count", f"{base}..{head}")),
            "consumed_official_kernel": consumed, "consumed_integration_kernel": kernel(fork_repo, integration),
            "identity": derived}


def validate_recorded(evidence: dict, integration: str, base: str, expected: dict) -> None:
    if not isinstance(evidence, dict):
        raise FreshnessError("official KernelSU consumed-input proof is absent")
    keys = {"schema_version", "official_repository", "official_ref", "fork_repository", "integration_ref", "base_ref",
            "integration", "sync_commit", "observed_official_head", "official_forward_count",
            "consumed_official_kernel", "consumed_integration_kernel", "identity"}
    if "reviewed_integration" in evidence:
        keys.add("reviewed_integration")
        validate_rewrite_context(evidence["reviewed_integration"], integration, base)
        if "selected" not in evidence["reviewed_integration"]:
            raise FreshnessError("KernelSU selected integration evidence is absent")
    if evidence.get("schema_version") == 3:
        keys.add("observed_fork_dev_head")
    if (set(evidence) != keys or type(evidence["schema_version"]) is not int or evidence["schema_version"] not in {2, 3}
            or evidence["official_repository"] != OFFICIAL or evidence["official_ref"] != "refs/heads/dev"
            or evidence["fork_repository"] != FORK or evidence["integration_ref"] != "refs/heads/dev-susfs"
            or evidence["base_ref"] != "refs/heads/dev" or evidence["integration"] != integration
            or evidence["sync_commit"] != base or evidence["identity"] != expected
            or HEX40.fullmatch(str(evidence["observed_official_head"])) is None
            or not isinstance(evidence.get("observed_fork_dev_head", base), str)
            or HEX40.fullmatch(str(evidence.get("observed_fork_dev_head", base))) is None
            or type(evidence["official_forward_count"]) is not int or evidence["official_forward_count"] < 0
            or (evidence["official_forward_count"] == 0) != (evidence["observed_official_head"] == base)):
        raise FreshnessError("official KernelSU proof identity is malformed or stale")
    for field in ("consumed_official_kernel", "consumed_integration_kernel"):
        value = evidence[field]
        if (not isinstance(value, dict) or set(value) != {"tree", "entries_sha256", "resolved_links", "kernel/setup.sh", "kernel/Kbuild"}
                or HEX40.fullmatch(str(value["tree"])) is None
                or re.fullmatch(r"[0-9a-f]{64}", str(value["entries_sha256"])) is None):
            raise FreshnessError("official KernelSU consumed inventory is malformed")
        links = value["resolved_links"]
        def safe_path(path):
            return (isinstance(path, str) and "\0" not in path
                    and all(part not in {"", ".", "..", ".git"} for part in path.split("/")))
        if not isinstance(links, dict) or len(links) > 100000:
            raise FreshnessError("official KernelSU resolved link evidence is malformed")
        for path, target in links.items():
            if (not safe_path(path) or not isinstance(target, str)
                    or re.fullmatch(r"(?:040000 tree|100(?:644|755) blob) [0-9a-f]{40}\t[^\0]+", target) is None
                    or not safe_path(target.split("\t", 1)[1])):
                raise FreshnessError("official KernelSU resolved link evidence is malformed")
        for path in ("kernel/setup.sh", "kernel/Kbuild"):
            if re.fullmatch(r"100(?:644|755) blob [0-9a-f]{40}\t" + re.escape(path), str(value[path])) is None:
                raise FreshnessError("official KernelSU consumed blob evidence is malformed")


def verify_remote(integration: str, base: str, expected: dict | None = None,
                  recorded: dict | list[dict] | None = None, *, official_url=OFFICIAL, fork_url=FORK,
                  previous_head: str | None = None, rewrite: dict | None = None) -> dict:
    records = recorded if isinstance(recorded, list) else ([] if recorded is None else [recorded])
    for record in records:
        if isinstance(record, dict) and "reviewed_integration" in record:
            if rewrite is not None and not exact(rewrite, record["reviewed_integration"]):
                raise FreshnessError("KernelSU selected integration contexts disagree")
            rewrite = record["reviewed_integration"]
    authorization = None if rewrite is None else validate_rewrite_context(rewrite, integration, base)
    for record in records:
        if authorization is not None and isinstance(record, dict) and record.get("integration") == authorization["old"]["proof"]["integration"]:
            validate_rewrite_context({**rewrite, "predecessor": record}, integration, base)
        else:
            validate_recorded(record, integration, base, expected)
    before_fork, before_official = snapshot(fork_url, True), snapshot(official_url, False)
    if before_fork["refs"]["refs/heads/dev-susfs"] != integration:
        raise FreshnessError("latest KernelSU integration/fork pair changed")
    with tempfile.TemporaryDirectory(prefix="kernelsu-official-") as directory:
        root = pathlib.Path(directory)
        fork_repo, official_repo = root / "fork.git", root / "official.git"
        fetch(fork_repo, fork_url, before_fork, True)
        fetch(official_repo, official_url, before_official, False)
        head = before_official["refs"]["refs/heads/dev"]
        fork_head = before_fork["refs"]["refs/heads/dev"]
        if authorization is not None:
            reprove_rewrite(fork_repo, official_repo, rewrite, integration, base, fork_url, official_url)
            anchor = authorization["new"]["proof"]
            if (git(official_repo, "merge-base", "--all", anchor["observed_official_head"], head) != anchor["observed_official_head"]
                    or git(fork_repo, "merge-base", "--all", anchor["observed_fork_dev_head"], fork_head) != anchor["observed_fork_dev_head"]):
                raise FreshnessError("KernelSU rewrote the authorized successor observation")
        if previous_head is not None:
            if HEX40.fullmatch(str(previous_head)) is None:
                raise FreshnessError("previous official KernelSU observation is malformed")
            try:
                ancestor = git(official_repo, "merge-base", "--all", previous_head, head)
            except FreshnessError as error:
                raise FreshnessError("official KernelSU rewrote the persisted observed head") from error
            if ancestor != previous_head and not (authorization is not None
                    and previous_head == authorization["old"]["proof"]["observed_official_head"]):
                raise FreshnessError("official KernelSU rewrote the persisted observed head")
        proof = prove(fork_repo, official_repo, integration, base, head, fork_head)
        if rewrite is not None and "selected" in rewrite:
            proof["reviewed_integration"] = copy.deepcopy(rewrite)
        if expected is not None and proof["identity"] != expected:
            raise FreshnessError("KernelSU synchronization-point version/tag identity changed")
        for record in records:
            old_head = record["observed_official_head"]
            historical = (authorization is not None
                          and record["integration"] == authorization["old"]["proof"]["integration"])
            try:
                ancestor = git(official_repo, "merge-base", "--all", old_head, head)
            except FreshnessError as error:
                raise FreshnessError("official KernelSU rewrote or lost the recorded observed head") from error
            if ancestor != old_head and not historical:
                raise FreshnessError("official KernelSU rewrote the recorded observed head")
            old_fork_head = record.get("observed_fork_dev_head", record["sync_commit"])
            try:
                ancestor = git(fork_repo, "merge-base", "--all", old_fork_head, fork_head)
            except FreshnessError as error:
                raise FreshnessError("fork KernelSU rewrote or lost the recorded observed head") from error
            if ancestor != old_fork_head and not historical:
                raise FreshnessError("fork KernelSU rewrote the recorded observed head")
            reconstructed = prove(fork_repo, official_repo, record["integration"], record["sync_commit"], old_head,
                                  record.get("observed_fork_dev_head", record["sync_commit"]))
            reconstructed = historical_proof(reconstructed, record["schema_version"])
            if "reviewed_integration" in record:
                reconstructed["reviewed_integration"] = copy.deepcopy(rewrite)
            if not exact(reconstructed, record):
                raise FreshnessError("recorded official KernelSU consumed-input evidence was tampered")
    if snapshot(fork_url, True) != before_fork or snapshot(official_url, False) != before_official:
        raise FreshnessError("KernelSU refs or tags moved during consumed-input proof")
    return proof


def plan_tuple(plan: dict) -> tuple[str, str, dict]:
    parts, ksu = plan["components"], plan["kernelsu"]
    integration_key, base_key = (("KERNELSU_COMMIT", "KERNELSU_BASE_COMMIT")
                                if "KERNELSU_COMMIT" in parts else ("kernelsu_next", "kernelsu_base"))
    return parts[integration_key]["new"], parts[base_key]["new"], {
        "version": ksu["expected_version"], "tag": ksu["version_tag"],
        "tag_object": ksu["version_tag_object"], "tag_commit": ksu["version_tag_commit"]}


def validate_plan(plan: dict) -> None:
    context = rewrite_plan_context(plan)
    if FIELD in plan and not isinstance(plan[FIELD], dict):
        raise FreshnessError("official KernelSU consumed-input proof is absent")
    proof_context = plan.get(FIELD, {}).get("reviewed_integration")
    if proof_context is not None:
        if "KERNELSU_COMMIT" in plan.get("components", {}):
            raise FreshnessError("KernelSU rewrite is Android15-only")
        if context is not None and not exact(context, proof_context):
            raise FreshnessError("KernelSU selected integration plan/proof disagree")
    if context is not None and "selected" in context and not exact(context, proof_context):
        raise FreshnessError("KernelSU selected integration proof is absent")
    if context is not None:
        authorization = reviewed_rewrite()
        proof = plan.get(FIELD)
        new = authorization["new"]["proof"]
        if not isinstance(proof, dict) or any(not exact(proof.get(key), new[key]) for key in (
                "identity", "consumed_official_kernel", "consumed_integration_kernel")):
            raise FreshnessError("KernelSU authorized successor consumed proof changed")
    if FIELD in plan:
        validate_recorded(plan[FIELD], *plan_tuple(plan))
        parts = plan["components"]
        item = parts.get("KERNELSU_COMMIT", parts.get("kernelsu_next"))
        if "official_sync_remote_head" in item and item["official_sync_remote_head"] != plan[FIELD]["observed_official_head"]:
            raise FreshnessError("KernelSU observed official head fields disagree")


def prior_observation(report: pathlib.Path, approval_path: pathlib.Path | None = None) -> dict | None:
    """Read the original observation without changing its schema or tuple."""
    try:
        raw = report.read_bytes()
    except FileNotFoundError:
        return None
    prior = json.loads(raw)
    if FIELD not in prior:
        return None  # Historical evidence retains its original schema.
    validate_plan(prior)
    approval = json.loads((approval_path or report.with_name(report.stem + "-approval.json")).read_text())
    if approval.get("refresh_plan_sha256") != hashlib.sha256(raw).hexdigest():
        raise FreshnessError("persisted official KernelSU proof/approval binding changed")
    return prior[FIELD]


def prior_official_head(report: pathlib.Path, approval_path: pathlib.Path | None = None) -> str | None:
    """Keep the last persisted observation as an ancestry floor across refreshes."""
    record = prior_observation(report, approval_path)
    return None if record is None else record["observed_official_head"]


def reprove_plan(plan: dict, *, previous_head: str | None = None) -> dict:
    validate_plan(plan)
    context = rewrite_plan_context(plan)
    return verify_remote(*plan_tuple(plan), recorded=plan.get(FIELD), previous_head=previous_head,
                         **({"rewrite": context} if context is not None else {}))


def validate_phases(phases: dict, integration: str, base: str, expected: dict, recorded: dict | None = None,
                    *, workspace=None, family=None, expected_commit=None) -> None:
    if not isinstance(phases, dict) or set(phases) != {"pre_build", "post_compile", "pre_package"}:
        raise FreshnessError("KernelSU three-phase consumed-input attestation is incomplete")
    previous = recorded
    if recorded is not None:
        validate_recorded(recorded, integration, base, expected)
    for phase in ("pre_build", "post_compile", "pre_package"):
        proof = phases[phase]
        validate_recorded(proof, integration, base, expected)
        if previous is not None and (
                proof["official_forward_count"] < previous["official_forward_count"]
                or (proof["official_forward_count"] == previous["official_forward_count"]
                    and proof["observed_official_head"] != previous["observed_official_head"])
                or any(proof[key] != previous[key] for key in ("consumed_official_kernel", "consumed_integration_kernel"))):
            raise FreshnessError("KernelSU phase consumed-input attestations disagree")
        previous = proof


def reprove_calibration(plan: dict, result: dict) -> dict:
    validate_plan(plan)
    records = None
    if FIELD in plan:
        phases = result.get(FIELD)
        validate_phases(phases, *plan_tuple(plan), recorded=plan[FIELD])
        records = [plan[FIELD], *(phases[phase] for phase in ("pre_build", "post_compile", "pre_package"))]
    return verify_remote(*plan_tuple(plan), recorded=records)


def workspace_tuple(workspace: pathlib.Path, family: str) -> tuple[str, str, dict]:
    if family == "android15":
        data = json.loads((workspace / ".github/config/android15-6.6.json").read_text())
        return data["dependencies"]["kernelsu_next"], data["dependencies"]["kernelsu_base"], data["kernelsu_identity"]
    text = (workspace / "build-gki-5.10.sh").read_text()
    def value(name):
        matches = re.findall(r'^readonly ' + name + r'="([^"\n]+)"$', text, re.M)
        if len(matches) != 1:
            raise FreshnessError(f"KernelSU pin is ambiguous: {name}")
        return matches[0]
    return value("KERNELSU_COMMIT"), value("KERNELSU_BASE_COMMIT"), {
        "version": int(value("EXPECTED_KERNELSU_VERSION")), "tag": value("KERNELSU_TAG"),
        "tag_object": value("KERNELSU_TAG_OBJECT"), "tag_commit": value("KERNELSU_TAG_COMMIT")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=pathlib.Path, required=True)
    parser.add_argument("--family", choices=("android12", "android15"), required=True)
    parser.add_argument("--phase", choices=("pre_build", "post_compile", "pre_package"), required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    try:
        pins = workspace_tuple(args.workspace, args.family)
        plan_name = "latest-component-refresh.json" if args.family == "android12" else "android15-6.6-component-refresh.json"
        plan = json.loads((args.workspace / "reproducibility" / plan_name).read_text())
        recorded = plan.get(FIELD)
        if FIELD in plan:
            validate_recorded(recorded, *pins)
            if args.family == "android12" and "reviewed_integration" in recorded:
                raise FreshnessError("KernelSU rewrite is Android15-only")
        phases = {} if args.phase == "pre_build" else json.loads(args.output.read_text())
        required = {"pre_build": set(), "post_compile": {"pre_build"}, "pre_package": {"pre_build", "post_compile"}}[args.phase]
        if set(phases) != required:
            raise FreshnessError("KernelSU freshness phase sequence is incomplete")
        records = ([] if recorded is None else [recorded]) + list(phases.values())
        proof = verify_remote(*pins, recorded=records)
        phases[args.phase] = proof
        args.output.write_text(json.dumps(phases, indent=2, sort_keys=True) + "\n")
    except (FreshnessError, OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(f"KernelSU {args.phase}: sync={proof['sync_commit']} observed_fork_dev={proof['observed_fork_dev_head']} observed_official={proof['observed_official_head']} consumed_kernel={proof['consumed_official_kernel']['tree']}")


if __name__ == "__main__":
    main()
