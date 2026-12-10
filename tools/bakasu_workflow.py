"""Baka refresh handoff and compiled calibration emission."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess

try:
    from . import bakasu_contract
    from . import refresh_android15_6_6_components as refresh
except ImportError:
    import bakasu_contract
    import refresh_android15_6_6_components as refresh

BRANCH = "main"
PROFILE = ".github/config/android15-6.6.json"
PLAN = "reproducibility/android15-6.6-component-refresh.json"


def route(profile, ref):
    refresh.validate_config(profile)
    branch = ref.removeprefix("refs/heads/")
    if branch != "main":
        raise ValueError("parent branch/family mismatch")
    return branch


def bound_plan(root, profile, base, plan_hash, performed, *, plan_path=None):
    # A no-change refresh still supplies its genuine discovery plan.
    plan = refresh.load_bound_plan(plan_path if plan_path is not None else root / PLAN, plan_hash)
    refresh.validate_plan(plan, profile, applied=True, workspace=root)
    if (plan["base_repository_commit"] != base
            or refresh.calibration_state(profile, current_epoch=refresh.refresh_source_contract.gki.wild_build_epoch(profile)) != "frozen"
            or plan["calibration_required"] is not performed):
        raise ValueError("Baka child plan/base/calibration mismatch")


def publication(root, profile, archive, provenance):
    raw = (root / PLAN).read_bytes()
    plan = json.loads(raw)
    refresh.validate_plan(plan, profile, applied=True, workspace=root)
    approval = json.loads((root / "reproducibility/android15-6.6-component-refresh-approval.json").read_bytes())
    phases = provenance.get("root_pin_integrity")
    bakasu_contract.validate_phases(phases, profile)
    source = bakasu_contract.source_proof(bakasu_contract.active_selection(root, "android15"))
    expected_source = f"forgejo-refresh-run-{approval['forgejo_run_id']}-commit-{approval['candidate_repository_commit']}"
    if (refresh.calibration_state(profile) != "frozen"
            or approval.get("refresh_plan_sha256") != hashlib.sha256(raw).hexdigest()
            or approval.get("nomount") != refresh.nomount_identity()
            or profile["candidate_calibration"]["source"] != expected_source
            or archive.get("root_pin_integrity") != phases
            or archive.get("bakasu_source") != source
            or provenance.get("dependencies", {}).get("bakasu_source") != source):
        raise ValueError("Baka publication approval/source binding mismatch")


def emit(root, source, inventory, image, output):
    profile_path = root / PROFILE
    profile = json.loads(profile_path.read_bytes())
    plan_path = Path(os.environ["GKI_REFRESH_PLAN_FILE"])
    plan = refresh.load_bound_plan(plan_path, os.environ["GKI_REFRESH_PLAN_SHA256"])
    refresh.validate_plan(plan, profile, applied=True, workspace=root)
    if refresh.calibration_state(profile) != "pending":
        raise ValueError("calibration requires pending profile")
    compiled = json.loads(inventory.read_bytes())
    commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    result = {
        "schema_version": 1, "kind": "android15-6.6-calibration",
        "root_implementation": "bakasu",
        "candidate_repository_commit": commit,
        "base_repository_commit": plan["base_repository_commit"],
        "candidate_config_sha256": hashlib.sha256(profile_path.read_bytes()).hexdigest(),
        "refresh_plan_sha256": os.environ["GKI_REFRESH_PLAN_SHA256"],
        "forgejo_run_id": os.environ["GITHUB_RUN_ID"],
        "forgejo_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "1"),
        "freshness": {phase: "passed" for phase in ("pre_build", "post_compile", "pre_package")},
        "root_pin_integrity": json.loads((source / "bakasu-pin-integrity.json").read_bytes()),
        "bakasu_source": bakasu_contract.load_source_evidence(source, source=bakasu_contract.selected_source(root, "android15")),
        "susfs_patches": plan["susfs_patches"],
        "terminal_reason": "calibration-sentinel", "publishable": False,
        "components": profile["dependencies"],
        "selected_source": refresh.selected_source_identity(profile),
        "resolved_manifest": profile["resolved_manifest"],
        "droidspaces_contract": profile["droidspaces_contract"],
        "build_identity": profile["build_identity"],
        "observed_build_identity": compiled["build_identity"],
        "nomount_requested_value": profile["build_profile"]["nomount_requested_value"],
        "nomount": refresh.nomount_identity(), "kernelsu": profile["kernelsu_identity"],
        "toolchain": profile["official_toolchain"],
        "hashes": {"normal_image_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
                   "normalized_config_sha256": compiled["config_sha256"]},
    }
    refresh.atomic_write(output, (json.dumps(result, indent=2, sort_keys=True) + "\n").encode())
    try:
        refresh.parse_calibration(output, plan_path, commit, result["forgejo_run_id"],
                                  result["forgejo_run_attempt"], profile, result["candidate_config_sha256"])
    except BaseException:
        output.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("route")
    r.add_argument("ref")
    p = sub.add_parser("parent")
    p.add_argument("run", type=Path)
    p.add_argument("base")
    p.add_argument("plan_hash")
    p.add_argument("performed", choices=("true", "false"))
    p.add_argument("--plan", type=Path)
    e = sub.add_parser("emit")
    for name in ("root", "source", "inventory", "image", "output"):
        e.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.command == "emit":
        emit(args.root, args.source, args.inventory, args.image, args.output)
        return
    root = Path.cwd()
    profile = json.loads((root / PROFILE).read_bytes())
    if args.command == "route":
        print(route(profile, args.ref))
        return
    run = json.loads(args.run.read_bytes())
    run = run.get("workflow_run", run)
    refs = [run[key] for key in ("head_branch", "ref", "prettyref") if run.get(key)]
    if not refs:
        raise ValueError("parent ref missing")
    branches = {route(profile, ref) for ref in refs}
    if len(branches) != 1:
        raise ValueError("parent refs disagree")
    bound_plan(root, profile, args.base, args.plan_hash, args.performed == "true", plan_path=args.plan)
    print(branches.pop())


if __name__ == "__main__":
    main()
