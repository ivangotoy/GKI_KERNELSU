"""Bounded review of the shared NoMount source and upstream-built module pair."""
import hashlib
import email.utils
import json
import pathlib
import os
import stat
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

if __package__:
    from . import nomount_contract as contract
else:
    import nomount_contract as contract

API = "https://api.github.com/repos/maxsteeel/nomount/"
MAX_BYTES = 8 * 1024 * 1024
MAX_COMMITS = 100
# One anonymous quota window plus a two-second margin, shared by all requests
# in this CLI process (including discovery and closing freshness proofs).
# Both build scripts invoke this CLI directly; both refresh producers import it
# without an enclosing subprocess timeout. Their Forgejo jobs remain bounded at
# 180/240 minutes. Git/curl's 60/90s limits do not enclose these calls. Do not
# enlarge those job limits or reset this budget at a request/phase boundary.
RATE_LIMIT_WAIT_BUDGET = 3602
RATE_LIMIT_MARGIN = 2
_rate_limit_wait_used = 0.0
# The approved release pair, not a search for an older successful build.
APPROVED_COMMIT = "64478a36a65c11c6e647ac5ced73a69e54c2dc97"
APPROVED_RUN = 38119787363
APPROVED_PAIR_SHA256 = "df20e1610c15bb217e4a51404682c2a9df2ed87e8ed75661cee0a9a6877e02e5"
CROWDIN_HEAD = "007f933dfd17be68a7ca2ce7f7117eed78b084ef"
SNAPSHOT_FRESHNESS = {
    "consumed_commit": APPROVED_COMMIT,
    "observed_head": CROWDIN_HEAD,
    "consumed_tree": "3987c5f0a874bba5515046d779fdbb8276dd1a94",
    "observed_tree": "c38b50a6c2b676209de95b1ab898828661f6b559",
    "changed_paths": ["crowdin.yml"],
}


def github_origin(url):
    """Only the exact HTTPS API origin may receive the explicit credential."""
    try:
        parsed = urllib.parse.urlsplit(url)
        return parsed.scheme == "https" and parsed.netloc in ("api.github.com", "api.github.com:443")
    except ValueError:
        return False


def github_token():
    """Read only an explicitly selected, owned private regular file."""
    path = os.environ.get("GKI_GITHUB_TOKEN_FILE")
    if path is None:
        return None
    try:
        if not path or not os.path.isabs(path):
            raise ValueError
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or not info.st_mode & 0o400):
                raise ValueError
            token = stream.read(257)
        if not re.fullmatch(rb"[A-Za-z0-9_]{1,255}\n?", token):
            raise ValueError
        return token.rstrip(b"\n").decode("ascii")
    except (OSError, ValueError):
        raise contract.ContractError("NoMount explicit GitHub credential file is invalid") from None


class HTTPSRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        try:
            secure = urllib.parse.urlsplit(newurl).scheme == "https"
        except ValueError:
            secure = False
        if not secure:
            raise contract.ContractError("NoMount download redirect left HTTPS") from None
        redirected = super().redirect_request(request, fp, code, message, headers, newurl)
        if redirected is not None and not (
                github_origin(request.full_url) and github_origin(newurl)
                and request.get_method() == redirected.get_method() == "GET"):
            redirected.remove_header("Authorization")
        return redirected


def rate_limit_delay(url, error):
    """Accept only unambiguous public GitHub rate-limit deadlines."""
    if (urllib.parse.urlsplit(url).scheme != "https"
            or urllib.parse.urlsplit(url).netloc != "api.github.com"
            or urllib.parse.urlsplit(error.url).scheme != "https"
            or urllib.parse.urlsplit(error.url).netloc != "api.github.com"
            or error.code not in (403, 429)):
        raise contract.ContractError("NoMount public upstream request failed")
    invalid = "NoMount GitHub rate-limit deadline missing, invalid or outside 3602s process wait budget"
    headers = {}
    for name in ("X-RateLimit-Remaining", "X-RateLimit-Reset", "Retry-After"):
        values = error.headers.get_all(name, []) if error.headers is not None else []
        if len(values) > 1:
            raise contract.ContractError(invalid)
        headers[name] = values[0] if values else None
    remaining, reset, retry = headers.values()
    for value in (remaining, reset):
        if value is not None and not re.fullmatch(r"[0-9]{1,12}", value):
            raise contract.ContractError(invalid)
    now = time.time()
    delays = []
    if remaining == "0" and reset is not None:
        delays.append(int(reset) - now)
    if retry is not None:
        if re.fullmatch(r"[0-9]{1,12}", retry):
            delays.append(int(retry))
        else:
            try:
                date = email.utils.parsedate_to_datetime(retry)
                if email.utils.format_datetime(date, usegmt=True) != retry:
                    raise ValueError
                delays.append(date.timestamp() - now)
            except (ValueError, TypeError, OverflowError):
                raise contract.ContractError(invalid) from None
    if not delays or any(delay < 0 or delay + RATE_LIMIT_MARGIN > RATE_LIMIT_WAIT_BUDGET for delay in delays):
        raise contract.ContractError(invalid)
    return max(delays) + RATE_LIMIT_MARGIN


def request_bytes(url):
    # Public endpoints only. Never consume ambient tokens, netrc or Git config.
    global _rate_limit_wait_used
    token = github_token()
    request = urllib.request.Request(url, headers={"User-Agent": "gki-nomount-refresh", "Accept": "application/vnd.github+json"})
    if token is not None and github_origin(url) and request.get_method() == "GET":
        request.add_header("Authorization", "Bearer " + token)
    for attempt in range(2):
        try:
            with urllib.request.build_opener(HTTPSRedirect()).open(request, timeout=30) as response:
                if urllib.parse.urlsplit(response.url).scheme != "https":
                    raise contract.ContractError("NoMount download left HTTPS")
                payload = response.read(MAX_BYTES + 1)
            break
        except urllib.error.HTTPError as error:
            try:
                if attempt:
                    raise contract.ContractError("NoMount public upstream request failed after one rate-limit retry")
                delay = rate_limit_delay(url, error)
            except contract.ContractError as failure:
                raise failure from None
            finally:
                error.close()
            if _rate_limit_wait_used + delay > RATE_LIMIT_WAIT_BUDGET:
                raise contract.ContractError("NoMount GitHub rate-limit 3602s process wait budget exhausted") from None
            _rate_limit_wait_used += delay
            print(f"NoMount GitHub rate limit: waiting {delay:.2f}s; one retry; "
                  f"{RATE_LIMIT_WAIT_BUDGET - _rate_limit_wait_used:.2f}s process wait budget left", file=sys.stderr)
            time.sleep(delay)
        except (OSError, urllib.error.URLError):
            raise contract.ContractError("NoMount public upstream request failed") from None
    if len(payload) > MAX_BYTES:
        raise contract.ContractError("NoMount upstream response exceeds review bound")
    return payload


def api(path):
    try:
        return json.loads(request_bytes(API + path))
    except (ValueError, UnicodeError):
        raise contract.ContractError("NoMount upstream JSON is malformed") from None


def kernel_tree(commit):
    tree = commit
    for component in ("kernel", "src"):
        response = api("git/trees/" + tree)
        if response.get("truncated") is not False:
            raise contract.ContractError("NoMount source tree review is truncated")
        entries = [item for item in response.get("tree", []) if item.get("path") == component and item.get("type") == "tree"]
        if len(entries) != 1 or not re.fullmatch(r"[0-9a-f]{40}", str(entries[0].get("sha"))):
            raise contract.ContractError("NoMount kernel/src tree is absent or ambiguous")
        tree = entries[0]["sha"]
    return tree


def check_run(run, head, run_id=None, branch=None):
    contract.branch_flavor(run.get("head_branch"))
    if (type(run.get("id")) is not int or run["id"] <= 0
            or (run_id is not None and run["id"] != run_id)
            or (branch is not None and run.get("head_branch") != branch)
            or run.get("head_sha") != head
            or run.get("event") not in ("push", "workflow_dispatch")
            or run.get("status") != "completed" or run.get("conclusion") != "success"
            or run.get("name") != "build module" or run.get("path") != ".github/workflows/build.yml"
            or run.get("repository", {}).get("full_name") != "maxsteeel/nomount"
            or run.get("head_repository", {}).get("full_name") != "maxsteeel/nomount"):
        raise contract.ContractError("NoMount module run is not a successful exact-source upstream build")


def select_artifact(run_id, head, branch="dev"):
    flavor = contract.branch_flavor(branch)
    response = api(f"actions/runs/{run_id}/artifacts?per_page=100")
    artifacts = response.get("artifacts", [])
    if type(response.get("total_count")) is not int or response["total_count"] != len(artifacts) or len(artifacts) > 100:
        raise contract.ContractError("NoMount artifact listing is incomplete")
    candidates = [a for a in artifacts if re.fullmatch(
        r"NoMount-v[0-9]+\.[0-9]+\.[0-9]+-" + flavor + "-" + head[:7] + r"-[1-9][0-9]*", str(a.get("name")))]
    if len(candidates) != 1:
        raise contract.ContractError("NoMount matched module artifact is absent or ambiguous")
    artifact = candidates[0]
    workflow = artifact.get("workflow_run", {})
    if (artifact.get("expired") is not False
            or type(artifact.get("id")) is not int or artifact["id"] <= 0
            or workflow.get("id") != run_id or workflow.get("head_sha") != head or workflow.get("head_branch") != branch
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", str(artifact.get("digest")))
            or type(artifact.get("size_in_bytes")) is not int or not 0 < artifact["size_in_bytes"] <= MAX_BYTES):
        raise contract.ContractError("NoMount artifact source/digest metadata is invalid")
    return artifact


def assert_approved_pair(pair):
    contract.validate_contract(pair)
    digest = hashlib.sha256(json.dumps(pair, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if digest != APPROVED_PAIR_SHA256:
        raise contract.ContractError("NoMount pair is not the exact approved snapshot/module identity")


def root_entries(tree):
    response = api("git/trees/" + tree)
    entries = response.get("tree", [])
    if response.get("sha") != tree or response.get("truncated") is not False or not entries:
        raise contract.ContractError("NoMount freshness root tree is absent or truncated")
    result = {}
    for entry in entries:
        path = entry.get("path")
        if (not isinstance(path, str) or not path or "/" in path or path in (".", "..")
                or path in result or not re.fullmatch(r"[0-9a-f]{40}", str(entry.get("sha")))
                or (entry.get("mode"), entry.get("type")) not in (
                    ("100644", "blob"), ("100755", "blob"), ("040000", "tree"))):
            raise contract.ContractError("NoMount freshness root inventory is malformed")
        result[path] = (entry["mode"], entry["type"], entry["sha"])
    return result


def assert_current(pair, observed_head):
    """Allow only the reviewed one-parent Crowdin move; keep consumed SHA exact."""
    contract.validate_contract(pair)
    if pair["commit"] in contract.REVIEWED_REWRITES:
        if observed_head != pair["commit"]:
            raise contract.ContractError("NoMount reviewed rewrite branch tip moved")
        reprove_source_rewrite(pair["commit"])
        return None
    if pair["commit"] == APPROVED_COMMIT:
        assert_approved_pair(pair)
    if observed_head == pair["commit"]:
        return None
    assert_approved_pair(pair)
    if observed_head != CROWDIN_HEAD:
        raise contract.ContractError("NoMount live source is not the reviewed Crowdin successor")
    for commit, tree in ((APPROVED_COMMIT, SNAPSHOT_FRESHNESS["consumed_tree"]),
                         (CROWDIN_HEAD, SNAPSHOT_FRESHNESS["observed_tree"])):
        obj = api("git/commits/" + commit)
        if obj.get("sha") != commit or obj.get("tree", {}).get("sha") != tree:
            raise contract.ContractError("NoMount freshness commit/tree identity changed")
        if commit == CROWDIN_HEAD and [p.get("sha") for p in obj.get("parents", [])] != [APPROVED_COMMIT]:
            raise contract.ContractError("NoMount successor is not the exact sole-parent forward advance")
    before = root_entries(SNAPSHOT_FRESHNESS["consumed_tree"])
    after = root_entries(SNAPSHOT_FRESHNESS["observed_tree"])
    if "crowdin.yml" in before or after.pop("crowdin.yml", None) != (
            "100644", "blob", "f4ae1db39a483741591450c66ed001ab90818c27"):
        raise contract.ContractError("NoMount reviewed Crowdin addition changed")
    if before != after or not {"kernel", "module", "userspace", ".github"} <= before.keys():
        raise contract.ContractError("NoMount consumed source/module/build inputs changed")
    # Recheck availability and exact provenance, including expiry, at every gate.
    build = pair["module_build"]
    check_run(api(f"actions/runs/{APPROVED_RUN}"), APPROVED_COMMIT, APPROVED_RUN, "dev")
    artifact = select_artifact(APPROVED_RUN, APPROVED_COMMIT)
    if (artifact["id"] != build["artifact_id"] or artifact["name"] != pair["module_artifact_name"]
            or artifact["digest"] != build["artifact_digest"]
            or artifact["size_in_bytes"] != pair["module_asset_size"]):
        raise contract.ContractError("NoMount approved artifact identity changed")
    return {**SNAPSHOT_FRESHNESS, "changed_paths": ["crowdin.yml"]}


def assert_transition_live(value, ls_remote):
    pair = value["new"]
    rewrite = pair["commit"] in contract.REVIEWED_REWRITES
    if rewrite:
        validate_transition(value, value["old"])
    observed = ls_remote(pair["repository"], pair["source_ref"])
    expected = value.get("freshness", {}).get("observed_head", pair["commit"])
    if observed != expected or assert_current(pair, observed) != value.get("freshness"):
        raise contract.ContractError("NoMount source moved during component review")
    if ("freshness" in value or rewrite) and ls_remote(pair["repository"], pair["source_ref"]) != observed:
        raise contract.ContractError("NoMount source moved during freshness proof")


def reprove_snapshot(value, ls_remote):
    if value["new"]["commit"] in (APPROVED_COMMIT, *contract.REVIEWED_REWRITES) or "freshness" in value:
        assert_transition_live(value, ls_remote)


def rewrite_comparison(comparison):
    """Ancestry evidence only; compare.files uses the wrong base for source review."""
    return {**{k: comparison.get(k) for k in ("status", "ahead_by", "behind_by", "total_commits")},
            **{k: {"sha": comparison.get(k, {}).get("sha")} for k in ("base_commit", "merge_base_commit")},
            "commits": [{"sha": c.get("sha")} for c in comparison.get("commits", [])]}


def reprove_source_rewrite(head=contract.REVIEWED_REWRITE_HEAD):
    evidence = contract.reviewed_source_rewrite(head)
    old, new, audit = evidence["old"], evidence["new"], evidence["audit"]
    comparison = api(f"compare/{old['commit']}...{new['commit']}?per_page={MAX_COMMITS}")
    if rewrite_comparison(comparison) != audit["comparison"]:
        raise contract.ContractError("NoMount reviewed rewrite ancestry/counts changed")
    # Compare complete direct old/new inventories, including modes and all trees.
    # This binds unchanged inputs too and never substitutes a merge-base diff.
    for side, pair in (("old", old), ("new", new)):
        obj = api("git/commits/" + pair["commit"])
        tree = audit[side + "_root_tree"]
        if obj.get("sha") != pair["commit"] or obj.get("tree", {}).get("sha") != tree:
            raise contract.ContractError("NoMount reviewed rewrite commit/tree changed")
        if ("commit_parents" in audit
                and [p.get("sha") for p in obj.get("parents", [])] != audit["commit_parents"][side]):
            raise contract.ContractError("NoMount reviewed rewrite commit parents changed")
        obj = api(f"git/trees/{tree}?recursive=1")
        entries = [{k: e.get(k) for k in ("path", "mode", "type", "sha")} for e in obj.get("tree", [])]
        if (obj.get("sha") != tree or obj.get("truncated") is not False
                or any(not isinstance(e["path"], str) for e in entries)
                or sorted(entries, key=lambda e: e["path"]) != audit["inventories"][side]):
            raise contract.ContractError("NoMount reviewed rewrite direct source inventory changed")
    build = new["module_build"]
    check_run(api(f"actions/runs/{build['run_id']}"), new["commit"], build["run_id"], "dev")
    artifact = select_artifact(build["run_id"], new["commit"], "dev")
    if (artifact["id"] != build["artifact_id"] or artifact["name"] != new["module_artifact_name"]
            or artifact["digest"] != build["artifact_digest"]
            or artifact["size_in_bytes"] != new["module_asset_size"]):
        raise contract.ContractError("NoMount reviewed rewrite module artifact changed")


def validate_transition(value, current, *, applied=False):
    if not isinstance(value, dict) or set(value) not in ({"old", "new", "audit"}, {"old", "new", "audit", "freshness"}):
        raise contract.ContractError("NoMount transition schema is invalid")
    old, new, audit = value["old"], value["new"], value["audit"]
    contract.validate_contract(old)
    contract.validate_contract(new)
    if "freshness" in value:
        assert_approved_pair(new)
        if value["freshness"] != SNAPSHOT_FRESHNESS:
            raise contract.ContractError("NoMount snapshot freshness evidence changed")
    if (new if applied else old) != current:
        raise contract.ContractError("NoMount transition is stale for the shared contract")
    if old == new:
        if audit is not None:
            raise contract.ContractError("unchanged NoMount pair has transition evidence")
        return False
    if new["commit"] in contract.REVIEWED_REWRITES:
        if value != contract.reviewed_source_rewrite(new["commit"]):
            raise contract.ContractError("NoMount transition is not the exact reviewed source rewrite")
        return True
    if (new["schema_version"] != 3 or old["commit"] == new["commit"]
            or int(new["module_properties"]["versionCode"]) <= int(old["module_properties"]["versionCode"])):
        raise contract.ContractError("NoMount source/module advance is not strictly forward")
    if not isinstance(audit, dict) or set(audit) != {"merge_base", "commits", "changed_paths", "old_kernel_source_tree", "new_kernel_source_tree"}:
        raise contract.ContractError("NoMount source audit is incomplete")
    commits, paths = audit["commits"], audit["changed_paths"]
    if (audit["merge_base"] != old["commit"]
            or audit["old_kernel_source_tree"] != old["kernel_source_tree"]
            or audit["new_kernel_source_tree"] != new["kernel_source_tree"]
            or not isinstance(commits, list) or not 0 < len(commits) <= MAX_COMMITS
            or any(not isinstance(c, str) or not re.fullmatch(r"[0-9a-f]{40}", c) for c in commits)
            or len(set(commits)) != len(commits) or old["commit"] in commits or commits[-1] != new["commit"]
            or not isinstance(paths, list) or not paths or len(paths) >= 300
            or any(not isinstance(p, str) or not p or "\x00" in p or "\\" in p
                   or pathlib.PurePosixPath(p).is_absolute() or ".." in pathlib.PurePosixPath(p).parts for p in paths)
            or paths != sorted(set(paths))):
        raise contract.ContractError("NoMount source audit is malformed or unbounded")
    return True


def discover(workspace, output_dir, ls_remote):
    old = contract.load_contract(workspace / ".github/config/nomount.json")
    contract.cached_asset(old)
    head = ls_remote(old["repository"], old["source_ref"])
    observed_head = head
    if head == CROWDIN_HEAD:
        head = APPROVED_COMMIT
    if head == old["commit"]:
        transition = {"old": old, "new": old, "audit": None}
        if head in contract.REVIEWED_REWRITES:
            assert_transition_live(transition, ls_remote)
            return transition
        proof = assert_current(old, observed_head)
        if proof is not None:
            transition["freshness"] = proof
            assert_transition_live(transition, ls_remote)
        return transition
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise contract.ContractError("NoMount live source is malformed")
    comparison = api(f"compare/{old['commit']}...{head}?per_page={MAX_COMMITS}")
    commits = comparison.get("commits", [])
    rewrite = head in contract.REVIEWED_REWRITES
    if rewrite:
        evidence = contract.reviewed_source_rewrite(head)
        if old != evidence["old"] or rewrite_comparison(comparison) != evidence["audit"]["comparison"]:
            raise contract.ContractError("NoMount source is not the exact reviewed rewrite")
    elif (comparison.get("status") != "ahead" or comparison.get("behind_by") != 0
            or type(comparison.get("ahead_by")) is not int or not 0 < comparison["ahead_by"] <= MAX_COMMITS
            or comparison.get("total_commits") != len(commits) or comparison["ahead_by"] != len(commits)
            or comparison.get("base_commit", {}).get("sha") != old["commit"]
            or comparison.get("merge_base_commit", {}).get("sha") != old["commit"]):
        raise contract.ContractError("NoMount source is not a bounded forward descendant")
    old_tree, new_tree = ((evidence["old"]["kernel_source_tree"], evidence["new"]["kernel_source_tree"])
                          if rewrite else (kernel_tree(old["commit"]), kernel_tree(head)))
    exact_run = evidence["new"]["module_build"]["run_id"] if rewrite else APPROVED_RUN
    response = ({"total_count": 1, "workflow_runs": [api(f"actions/runs/{exact_run}")]}
                if rewrite or head == APPROVED_COMMIT else
                api(f"actions/workflows/build.yml/runs?head_sha={head}&status=success&per_page=100"))
    runs = response.get("workflow_runs", [])
    if type(response.get("total_count")) is not int or response["total_count"] != len(runs) or not 0 < len(runs) <= 100:
        raise contract.ContractError("NoMount exact-source module build is absent or listing incomplete")
    runs = [run for run in runs if run.get("head_branch") in ("dev", "master")]
    if not runs:
        raise contract.ContractError("NoMount exact-source module build has no authorized branch")
    for run in runs:
        check_run(run, head)
    selected = max(runs, key=lambda r: r["id"])
    run_id, branch = selected["id"], selected["head_branch"]
    run = api(f"actions/runs/{run_id}")
    check_run(run, head, run_id, branch)
    artifact = select_artifact(run_id, head, branch)
    name = artifact["name"]
    url = f"https://nightly.link/maxsteeel/nomount/actions/runs/{run_id}/{name}.zip"
    new = {
        **old, "schema_version": 3, "commit": head, "kernel_source_tree": new_tree,
        "module_asset_path": f"resources/nomount/{name}.zip", "module_asset_url": url,
        "module_asset_sha256": artifact["digest"].removeprefix("sha256:"), "module_asset_size": artifact["size_in_bytes"],
        "module_artifact_name": name,
        "module_properties": contract.artifact_properties(name, head, branch),
        "module_build": {"run_id": run_id, "artifact_id": artifact["id"],
                         "run_url": f"https://github.com/maxsteeel/nomount/actions/runs/{run_id}",
                         "head_sha": head, "head_branch": branch, "conclusion": "success",
                         "workflow_path": ".github/workflows/build.yml", "workflow_name": "build module", "artifact_digest": artifact["digest"]},
    }
    transition = {"old": old, "new": new, "audit": {
        "merge_base": comparison["merge_base_commit"]["sha"], "commits": [c["sha"] for c in commits],
        "changed_paths": sorted(f["filename"] for f in comparison.get("files", [])),
        "old_kernel_source_tree": old_tree, "new_kernel_source_tree": new_tree}}
    if rewrite:
        transition["audit"] = evidence["audit"]
    proof = assert_current(new, observed_head)
    if proof is not None:
        transition["freshness"] = proof
    validate_transition(transition, old)
    payload = request_bytes(url)
    if len(payload) != new["module_asset_size"] or hashlib.sha256(payload).hexdigest() != new["module_asset_sha256"]:
        raise contract.ContractError("NoMount upstream module bytes differ from artifact digest/size")
    output_dir.mkdir(parents=True, exist_ok=True)
    asset = output_dir / (name + ".zip")
    stream = asset.open("xb")
    # The asset is kept only for a returned transition; a failed review must
    # not leave it behind to block the next refresh into this directory.
    try:
        with stream:
            stream.write(payload)
        try:
            contract.verify_module_asset(new, asset)
        except contract.ContractError:
            raise contract.ContractError("NoMount upstream module contents failed validation") from None
        # Close source/run/artifact movement races before producing a review plan.
        check_run(api(f"actions/runs/{run_id}"), head, run_id, branch)
        if select_artifact(run_id, head, branch) != artifact:
            raise contract.ContractError("NoMount source/module pair moved during review")
        assert_transition_live(transition, ls_remote)
    except BaseException:
        asset.unlink(missing_ok=True)
        raise
    return transition


def asset_bytes(value, directory):
    new = value["new"]
    path = directory / pathlib.PurePosixPath(new["module_asset_path"]).name
    if any(p.is_symlink() for p in (path, *path.parents)) or not path.is_file():
        raise contract.ContractError("NoMount reviewed asset is missing or unsafe")
    try:
        contract.verify_module_asset(new, path)
    except contract.ContractError:
        raise contract.ContractError("NoMount reviewed module contents failed validation") from None
    payload = path.read_bytes()
    if len(payload) != new["module_asset_size"] or hashlib.sha256(payload).hexdigest() != new["module_asset_sha256"]:
        raise contract.ContractError("NoMount reviewed asset moved before apply")
    return payload


def main():
    import argparse
    if __package__:
        from .remote_branch import exact_remote_branch
    else:
        from remote_branch import exact_remote_branch

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=pathlib.Path, required=True)
    parser.add_argument("--live")
    args = parser.parse_args()
    pair = contract.load_contract(args.contract)
    observed = args.live or exact_remote_branch(pair["repository"], pair["source_ref"])
    proof = assert_current(pair, observed)
    if (proof is not None or pair["commit"] in contract.REVIEWED_REWRITES) and exact_remote_branch(pair["repository"], pair["source_ref"]) != observed:
        raise contract.ContractError("NoMount source moved during freshness proof")
    print(json.dumps({"consumed_commit": pair["commit"], "observed_head": observed, "freshness": proof}, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except contract.ContractError as error:
        raise SystemExit(str(error)) from None
