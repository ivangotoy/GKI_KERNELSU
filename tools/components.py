#!/usr/bin/env python3
"""Upstream pins of the GKI kernels (both, or one selected with --kernels): check, candidate, env, fresh, record, promote,
summary.

upstreams.json lists every upstream the kernels take code from with the commit
it is pinned at; manifests/<family>.xml pins every kernel manifest project. A
run compares the pins with the live heads, writes the live heads into a
candidate commit on top of main in a disk-backed stage (never pushed as a
branch), builds from that commit, and only after every gate passed
fast-forwards main with the candidate and the build record in one atomic push.
summary prints Markdown for the run page: every checked pin against its live
head and the kernels this run built and recorded.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import http.client
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
PINS = "upstreams.json"
AOSP = "https://android.googlesource.com"
HEX40 = re.compile(r"[0-9a-f]{40}")
TRIES = 5
# --kernels value -> family; "both" (or anything else) selects every family.
KERNELS = {"5.10": "android12-5.10", "6.6": "android15-6.6"}
AUTHOR = ["-c", "user.name=Ivan Angelov", "-c", "user.email=ivangotoy@gmail.com"]


class ComponentError(RuntimeError):
    pass


def run_git(*args: str, cwd: pathlib.Path | None = None, check: bool = True,
            env: dict | None = None) -> subprocess.CompletedProcess:
    result = subprocess.run(["git", "-c", "credential.helper=", *args], cwd=cwd, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=600, env=env)
    if check and result.returncode:
        raise ComponentError(f"git {' '.join(args[:3])} failed: {result.stderr.strip()[-300:]}")
    return result


def retry(function, *args):
    for attempt in range(1, TRIES + 1):
        try:
            return function(*args)
        # http.client.HTTPException (e.g. IncompleteRead from a body cut short) is not an OSError.
        except (ComponentError, OSError, http.client.HTTPException, subprocess.TimeoutExpired) as error:
            if attempt == TRIES:
                raise ComponentError(str(error)) from error
            time.sleep(5 * attempt)
    raise AssertionError


def ls_remote(url: str, ref: str) -> str:
    def lookup():
        lines = run_git("ls-remote", "--refs", url, ref).stdout.splitlines()
        if len(lines) != 1 or lines[0].split()[1:] != [ref] or not HEX40.fullmatch(lines[0].split()[0]):
            raise ComponentError(f"live ref is absent, ambiguous or malformed: {url} {ref}")
        return lines[0].split()[0]
    return retry(lookup)


def load(workspace: pathlib.Path | None = None) -> dict:
    return json.loads(((workspace or ROOT) / PINS).read_text())


def live_heads(pins: dict) -> dict:
    wanted = {(c["url"], c["ref"]) for f in pins["families"].values() for c in f["components"].values()}
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        return dict(zip(wanted, pool.map(lambda item: ls_remote(*item), wanted)))


def kernel_version(commit: str) -> str:
    def lookup():
        url = f"{AOSP}/kernel/common/+/{commit}/Makefile?format=TEXT"
        with urllib.request.urlopen(url, timeout=60) as response:
            return base64.b64decode(response.read()).decode()
    text = retry(lookup)
    parts = [re.findall(rf"^{key}\s*=\s*(\d+)\s*$", text, re.M) for key in ("VERSION", "PATCHLEVEL", "SUBLEVEL")]
    if any(len(part) != 1 for part in parts):
        raise ComponentError("kernel Makefile version is malformed")
    return ".".join(part[0] for part in parts)


def resolve_manifest(manifest_commit: str, common_commit: str, lts: str, scratch: pathlib.Path) -> bytes:
    """Pin every project of the manifest commit to its live branch head and common to its pin."""
    repository = scratch / f"manifest-{manifest_commit}.git"
    run_git("init", "-q", "--bare", str(repository))
    retry(run_git, "--git-dir", str(repository), "fetch", "-q", "--depth=1", f"{AOSP}/kernel/manifest", manifest_commit)
    root = ET.fromstring(run_git("--git-dir", str(repository), "show", f"{manifest_commit}:default.xml").stdout)
    default = root.find("default")
    remotes = {remote.get("name"): remote.get("fetch") for remote in root.findall("remote")}
    projects = root.findall("project")
    if [p.get("name") for p in projects].count("kernel/common") != 1:
        raise ComponentError("manifest must contain exactly one kernel/common project")
    jobs = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        for project in projects:
            branch = project.get("revision") or default.get("revision")
            if project.get("name") == "kernel/common":
                if branch != lts:
                    raise ComponentError(f"manifest kernel/common branch is {branch}, expected {lts}")
            elif not HEX40.fullmatch(branch):
                fetch = remotes[project.get("remote") or default.get("remote")]
                base = AOSP if fetch == ".." else fetch.rstrip("/")
                jobs[project.get("name")] = pool.submit(ls_remote, f"{base}/{project.get('name')}", f"refs/heads/{branch}")
    for project in projects:
        name, branch = project.get("name"), project.get("revision") or default.get("revision")
        if name != "kernel/common" and name not in jobs:
            continue
        project.set("revision", common_commit if name == "kernel/common" else jobs[name].result())
        project.set("upstream", branch)
        project.set("dest-branch", branch)
        if project.get("path") == name:
            del project.attrib["path"]
    ET.indent(root, space="  ")
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root) + b"\n"


def selected(pins: dict, kernels) -> list[str]:
    family = KERNELS.get(kernels) if isinstance(kernels, str) else None
    return [family] if family else sorted(pins["families"])


def set_output(**values) -> None:
    path = os.environ.get("FORGEJO_ENV") or os.environ.get("GITHUB_ENV")
    if path:
        with open(path, "a") as stream:
            stream.writelines(f"{key}={value}\n" for key, value in values.items())


def cmd_check(args) -> None:
    pins = load()
    families = selected(pins, args.kernels)
    pins = {"families": {family: pins["families"][family] for family in families}}
    heads = live_heads(pins)
    rows, changed = {}, 0
    for family, entry in pins["families"].items():
        for name, item in entry["components"].items():
            tip = heads[(item["url"], item["ref"])]
            new = tip != item["pin"]
            changed += new
            rows.setdefault(family, {})[name] = tip
            print(f"{family:15} {name:15} {'NEW ' + tip[:12] if new else 'current ' + item['pin'][:12]}")
    args.stage.mkdir(parents=True, exist_ok=True)
    (args.stage / "check.json").write_text(json.dumps(rows, indent=2, sort_keys=True) + "\n")
    print(f"updates: {changed}")
    set_output(GKI_UPDATES=int(changed > 0))


def cmd_candidate(args) -> None:
    """Clone main into the stage, write the live heads as pins and commit them."""
    tips = json.loads((args.stage / "check.json").read_text())
    workspace = args.stage / "src"
    if workspace.exists():
        raise ComponentError(f"candidate workspace exists: {workspace}")
    run_git("clone", "-q", "--no-local", "--no-checkout", str(ROOT), str(workspace))
    run_git("checkout", "-q", "--detach", args.expect_main, cwd=workspace)
    if run_git("rev-parse", "HEAD", cwd=workspace).stdout.strip() != args.expect_main:
        raise ComponentError("candidate base differs from the dispatched main commit")
    pins = load(workspace)
    moved = []
    for family, entry in pins["families"].items():
        if family not in tips:
            continue  # not selected for this run: its pins and manifest stay as they are
        for name, item in entry["components"].items():
            if item["pin"] != tips[family][name]:
                moved.append(f"{family}:{name}")
                item["pin"] = tips[family][name]
        common = entry["components"]["COMMON"]["pin"]
        entry["kernel_version"] = kernel_version(common)
        if not entry["kernel_version"].startswith(family.split("-")[1] + "."):
            raise ComponentError(f"{family} kernel/common is {entry['kernel_version']}")
        manifest = resolve_manifest(entry["components"]["MANIFEST"]["pin"], common,
                                    entry["components"]["COMMON"]["ref"].removeprefix("refs/heads/"), args.stage)
        (workspace / "manifests" / f"{family}.xml").write_bytes(manifest)
    (workspace / PINS).write_text(json.dumps(pins, indent=2) + "\n")
    run_git("add", PINS, "manifests", cwd=workspace)
    if run_git("diff", "--cached", "--quiet", cwd=workspace, check=False).returncode:
        run_git(*AUTHOR, "commit", "-q", "-m", "Update GKI upstream pins: " + (", ".join(moved) or "manifest projects"),
                cwd=workspace)
    print(f"candidate {run_git('rev-parse', 'HEAD', cwd=workspace).stdout.strip()} on main {args.expect_main}")
    set_output(GKI_SRC=workspace)


def cmd_env(args) -> None:
    entry = load(args.workspace)["families"][args.family]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", entry["kernel_version"]):
        raise ComponentError("malformed kernel version pin")
    for name, item in sorted(entry["components"].items()):
        if not re.fullmatch(r"[A-Z_]+", name) or not HEX40.fullmatch(item["pin"]):
            raise ComponentError(f"malformed pin: {name}")
        print(f"{name}_COMMIT={item['pin']}")
    print(f"KERNEL_VERSION={entry['kernel_version']}")


def cmd_fresh(args) -> None:
    """Freshness gate: every pin must still equal the live head of its upstream."""
    pins = load(args.workspace)
    families = [args.family] if args.family else selected(pins, args.kernels)
    heads = live_heads({"families": {f: pins["families"][f] for f in families}})
    moved = []
    for family in families:
        for name, item in sorted(pins["families"][family]["components"].items()):
            live = heads[(item["url"], item["ref"])]
            if live != item["pin"]:
                moved.append(name)
                print(f"ERROR: component freshness: phase={args.phase} family={family} component={name} "
                      f"pin={item['pin']} live={live}", file=sys.stderr)
    if moved:
        raise ComponentError(f"moved upstream during the run: {', '.join(sorted(set(moved)))}")
    print(f"component freshness {args.phase}: all pins of {', '.join(families)} are at their live heads")


def cmd_record(args) -> None:
    """Commit the provenance of the delivered ZIPs on top of the candidate.

    A family not built in this run keeps its record from the previous build.
    """
    workspace = args.workspace
    build = {"schema_version": 1, "candidate_commit": run_git("rev-parse", "HEAD", cwd=workspace).stdout.strip(),
             "run": args.run, "artifacts": {}}
    for path in sorted(args.provenance):
        record = json.loads(path.read_text())
        build["artifacts"][record["family"]] = {**record, "run": args.run}
    built = sorted(build["artifacts"])
    previous_path = workspace / "last-build.json"
    if previous_path.exists():
        previous = json.loads(previous_path.read_text())
        for family, record in previous.get("artifacts", {}).items():
            build["artifacts"].setdefault(family, {**record, "run": record.get("run", previous.get("run"))})
    if not built or sorted(build["artifacts"]) != sorted(load(workspace)["families"]):
        raise ComponentError("the build record must cover every family")
    previous_path.write_text(json.dumps(build, indent=2, sort_keys=True) + "\n")
    run_git("add", "last-build.json", cwd=workspace)
    names = ", ".join(build["artifacts"][family]["artifact"] for family in built)
    run_git(*AUTHOR, "commit", "-q", "-m", f"Record GKI build {args.run}: {names}", cwd=workspace)
    print(f"record {run_git('rev-parse', 'HEAD', cwd=workspace).stdout.strip()}")


def cmd_promote(args) -> None:
    """Fast-forward main to the recorded candidate in one atomic push; verified by ls-remote."""
    workspace, base = args.workspace, args.expect_main
    head = run_git("rev-parse", "HEAD", cwd=workspace).stdout.strip()
    if run_git("merge-base", "--is-ancestor", base, head, cwd=workspace, check=False).returncode:
        raise ComponentError("candidate is not a fast-forward of main")
    token = os.environ.get("TOKEN", "")
    env = None
    if token:
        # Hand git the header through its config environment: argv is world-readable in /proc.
        index = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
        env = {**os.environ, "GIT_CONFIG_COUNT": str(index + 1), f"GIT_CONFIG_KEY_{index}": "http.extraHeader",
               f"GIT_CONFIG_VALUE_{index}": "Authorization: basic " +
               base64.b64encode(f"x-access-token:{token}".encode()).decode()}

    def try_git(*git_args: str, **kwargs) -> subprocess.CompletedProcess:
        # A stalled call is a failed attempt: a push may have landed while its client hung.
        try:
            return run_git(*git_args, check=False, env=env, **kwargs)
        except subprocess.TimeoutExpired as error:
            return subprocess.CompletedProcess(error.cmd, 124, "", f"timed out after {error.timeout} s")
    # One more ls-remote than pushes, so a push that succeeds on the last attempt is verified too.
    for attempt in range(1, TRIES + 2):
        refs = try_git("ls-remote", args.repo_url, "refs/heads/main")
        main = refs.stdout.split()[0] if refs.returncode == 0 and refs.stdout.split() else None
        if main == head:
            print(f"main fast-forwarded {base[:12]}..{head[:12]} (verified by ls-remote)")
            return
        if main is not None and main != base:
            raise ComponentError(f"main moved during the run: server {main[:12]}, run started at {base[:12]}; nothing pushed")
        if attempt > TRIES:
            break
        if attempt > 1:
            time.sleep(5 * attempt)
        pushed = try_git("push", "-q", "--atomic", f"--force-with-lease=refs/heads/main:{base}",
                         args.repo_url, "HEAD:refs/heads/main", cwd=workspace)
        if pushed.returncode:
            print(f"push attempt {attempt} failed: {pushed.stderr.strip()[-300:]}", flush=True)
    raise ComponentError(f"main is not at {head[:12]} after {TRIES} push attempts")


def cmd_summary(args) -> None:
    """Markdown for the job summary; it reads only what the run left behind and never fails on a missing part."""
    lines = ["## GKI kernels", ""]
    check = args.stage / "check.json"
    if check.is_file():
        tips, pins = json.loads(check.read_text()), load()["families"]
        lines += ["| Kernel | Component | Pin | Live head |", "|---|---|---|---|"]
        for family, heads in sorted(tips.items()):
            for name, tip in sorted(heads.items()):
                pin = pins[family]["components"][name]["pin"]
                lines.append(f"| {family} | {name} | `{pin[:12]}` | " + (f"**`{tip[:12]}` (new)**" if tip != pin
                                                                         else "current") + " |")
    else:
        lines.append("The upstream check did not finish.")
    lines.append("")
    record = args.workspace / "last-build.json" if args.workspace else None
    build = json.loads(record.read_text()) if record and record.is_file() else {}
    built = {family: entry for family, entry in build.get("artifacts", {}).items()
             if str(entry.get("run")) == str(args.run)}
    if built:
        lines += ["| Kernel | Artifact | Image sha256 |", "|---|---|---|"]
        lines += [f"| {family} | {entry['artifact']} | `{entry['verified_image']['image']['sha256']}` |"
                  for family, entry in sorted(built.items())]
    else:
        lines.append("No kernel was built and recorded in this run.")
    print("\n".join(lines))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    check.add_argument("--stage", type=pathlib.Path, required=True)
    check.add_argument("--kernels", choices=["both", *KERNELS], default="both")
    candidate = commands.add_parser("candidate")
    candidate.add_argument("--stage", type=pathlib.Path, required=True)
    candidate.add_argument("--expect-main", required=True)
    env = commands.add_parser("env")
    env.add_argument("family")
    env.add_argument("--workspace", type=pathlib.Path, default=ROOT)
    fresh = commands.add_parser("fresh")
    fresh.add_argument("phase")
    fresh.add_argument("--family")
    fresh.add_argument("--kernels", choices=["both", *KERNELS], default="both")
    fresh.add_argument("--workspace", type=pathlib.Path, default=ROOT)
    record = commands.add_parser("record")
    record.add_argument("--workspace", type=pathlib.Path, required=True)
    record.add_argument("--run", required=True)
    record.add_argument("provenance", type=pathlib.Path, nargs="+")
    promote = commands.add_parser("promote")
    promote.add_argument("--workspace", type=pathlib.Path, required=True)
    promote.add_argument("--expect-main", required=True)
    promote.add_argument("--repo-url", required=True)
    summary = commands.add_parser("summary")
    summary.add_argument("--stage", type=pathlib.Path, required=True)
    summary.add_argument("--run", required=True)
    summary.add_argument("--workspace", type=pathlib.Path)
    args = parser.parse_args()
    try:
        globals()["cmd_" + args.command](args)
    except (ComponentError, OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
