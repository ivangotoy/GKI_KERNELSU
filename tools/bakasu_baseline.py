"""Pre-discovery Baka state and exact producer-owned candidate validation.

A migration record describes committed inputs, not a discovery plan or calibration.
Only refresh baseline validation can use it for the selected family.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re

try:
    from . import refresh_android12_components as a12
    from . import refresh_android15_6_6_components as a15
except ImportError:
    import refresh_android12_components as a12
    import refresh_android15_6_6_components as a15

REPORTS = {"android12-5.10": "latest-component-refresh",
           "android15-6.6": "android15-6.6-component-refresh"}


def encoded(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def migration_record(root, family):
    selected = a12.bakasu_contract.workspace_profile(root, family.split('-')[0])['kernelsu_identity']
    if selected != a12.bakasu_contract.identity():
        raise ValueError('historical migration record cannot authorize a selected root')
    if family == "android12-5.10":
        text = (root / "build-gki-5.10.sh").read_text()
        a12.validate_root(text)
        if not a12.calibration_is_pending(text):
            raise ValueError("migration baseline requires pending Android12 calibration")
        source = a12.selected_source_identity(text)
        manifest = a12.resolved_manifest_identity(text)
        components = {key: {**meta, "commit": a12.one_assignment(text, key)}
                      for key, meta in a12.COMPONENTS.items()}
        toolchain = a12.current_host_contract(text)
    else:
        config = json.loads((root / ".github/config/android15-6.6.json").read_bytes())
        a15.validate_config(config)
        if a15.calibration_state(config) != "pending":
            raise ValueError("migration baseline requires pending Android15 calibration")
        source = a15.selected_source_identity(config)
        manifest = config["resolved_manifest"]
        components = {key: {**meta, "commit": config["dependencies"][key]}
                      for key, meta in a15.COMPONENTS.items()}
        toolchain = config["official_toolchain"]
    path = root / manifest["path"]
    if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != manifest["sha256"]:
        raise ValueError("migration manifest bytes changed")
    pair = a12.nomount_contract.load_contract(root / ".github/config/nomount.json")
    a12.nomount_contract.cached_asset(pair)
    return {"schema_version": 1, "kind": "bakasu-migration-pending",
            "family": family, "root_implementation": "bakasu",
            "kernelsu": a12.bakasu_contract.identity(),
            "bakasu_source": a12.source_proof(),
            "selected_source": source, "resolved_manifest": manifest,
            "components": components, "toolchain": toolchain,
            # A sibling refresh may advance this shared contract before our discovery.
            # Validate its actual bytes/asset above; do not claim a discovered pair here.
            "nomount_contract_path": ".github/config/nomount.json",
            "susfs_patches": a12.susfs_patch_contract.load_contract(root),
            "discovery": "required", "calibration": "required", "publishable": False}


def migration_approval(record):
    return {"schema_version": 1, "status": "bakasu-migration-pending",
            "family": record["family"], "root_implementation": "bakasu",
            "record_sha256": hashlib.sha256(encoded(record)).hexdigest(),
            "approving_actor": None, "calibration_sha256": None, "publishable": False}


def validate_record(root, family, *, allow_pending, inactive=False, baseline=False):
    path = root / "reproducibility" / (REPORTS[family] + ".json")
    raw = path.read_bytes()
    plan = json.loads(raw)
    approval = json.loads(path.with_name(REPORTS[family] + "-approval.json").read_bytes())
    if plan.get("kind") == "bakasu-migration-pending":
        expected = migration_record(root, family)
        if raw != encoded(expected) or approval != migration_approval(expected):
            raise ValueError("migration record/approval differs from current inputs")
        if not allow_pending:
            raise ValueError("ordinary build rejects migration-pending calibration")
        return
    if baseline:
        current = a12.nomount_contract.load_contract(root / ".github/config/nomount.json")
        a12.nomount_contract.cached_asset(current)
    historical = baseline or inactive
    if family == "android12-5.10":
        text = (root / "build-gki-5.10.sh").read_text()
        pair = (a12.plan_nomount_identity(plan) if historical else
                a12.nomount_contract.load_contract(root / '.github/config/nomount.json'))
        a12.validate_plan(plan, text, expected_component_pins="new", nomount=pair, workspace=root, historical_host=historical)
        pending = a12.calibration_is_pending(text, nomount_pair=pair)
        a12.validate_refresh_approval_evidence(approval, plan, plan_path=path,
            build_text=text, pending_approval=a12.pending_refresh_approval(plan), historical_host=historical)
        if not pending:
            a12.validate_calibration_binding(approval, text,
                a12.calibration_bindings((root / "tests/validate-host-build.sh").read_text()), workspace=root, historical_host=historical)
    else:
        config = json.loads((root / ".github/config/android15-6.6.json").read_bytes())
        pair = (a15.reviewed_nomount(plan) if historical else
                a15.nomount_contract.load_contract(root / '.github/config/nomount.json'))
        a15.validate_plan(plan, config, applied=True, nomount=pair, workspace=root)
        pending = a15.calibration_state(config, nomount=pair) == "pending"
        if pending:
            expected = {"schema_version": 1, "status": "component-refresh-awaiting-approved-calibration",
                        "base_repository_commit": plan["base_repository_commit"],
                        "refresh_plan_sha256": hashlib.sha256(raw).hexdigest(),
                        "selected_source": plan["selected_source"], "resolved_manifest": plan["resolved_manifest"]}
            if approval != expected:
                raise ValueError("Android15 pending approval differs from producer plan")
        else:
            expected_keys = {"schema_version", "approving_actor", "forgejo_run_id", "forgejo_run_attempt",
                             "candidate_repository_commit", "refresh_plan_sha256", "calibration_sha256",
                             "selected_source", "nomount"}
            if (set(approval) != expected_keys or approval.get("schema_version") != 1
                    or any(type(approval.get(key)) is not int or approval[key] <= 0
                           for key in ("forgejo_run_id", "forgejo_run_attempt"))
                    or not re.fullmatch(r"[0-9a-f]{40}", str(approval.get("candidate_repository_commit", "")))
                    or approval.get("candidate_repository_commit") == "0" * 40
                    or approval.get("refresh_plan_sha256") != hashlib.sha256(raw).hexdigest()
                    or approval.get("selected_source") != plan["selected_source"]
                    or approval.get("nomount") != plan["nomount"]["new"]
                    or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", str(approval.get("approving_actor", "")))
                    or not re.fullmatch(r"[0-9a-f]{64}", str(approval.get("calibration_sha256", "")))
                    or approval.get("calibration_sha256") == "0" * 64
                    or config["candidate_calibration"]["source"] !=
                    f"forgejo-refresh-run-{approval.get('forgejo_run_id')}-commit-{approval.get('candidate_repository_commit')}"):
                raise ValueError("Android15 frozen approval/source binding mismatch")
    # Baselines and historical siblings retain validated assets and manifest bytes;
    # they are evidence only and cannot authorize a build with the shared pair.
    a12.nomount_contract.cached_asset(pair)
    manifest = root / plan['resolved_manifest']['path']
    if manifest.is_symlink() or hashlib.sha256(manifest.read_bytes()).hexdigest() != plan['resolved_manifest']['sha256']:
        raise ValueError("recorded manifest bytes changed")
    if pending and not allow_pending:
        raise ValueError("ordinary build rejects pending calibration")


def validate(root, *, baseline=False, family=None):
    if family is not None and family not in REPORTS:
        raise ValueError("unknown validation family")
    generated = os.environ.get("GKI_REFRESH_PLAN_FILE", "")
    digest = os.environ.get("GKI_REFRESH_PLAN_SHA256", "")
    if bool(generated) != bool(digest) or baseline and generated:
        raise ValueError("invalid baseline/generated plan mode")
    active = None
    if generated:
        path = Path(generated)
        if path.is_symlink() or not path.is_file():
            raise ValueError("unsafe generated plan path")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("generated plan hash mismatch")
        reviewed = json.loads(raw)
        active = reviewed.get("family")
        if active not in REPORTS or family and active != family:
            raise ValueError("generated plan family mismatch")
        if reviewed.get("kind") == "bakasu-migration-pending":
            raise ValueError("migration record is not a generated discovery plan")
        if raw != (root / "reproducibility" / (REPORTS[active] + ".json")).read_bytes():
            raise ValueError("generated plan differs from committed report")
    for selected in REPORTS:
        # Sibling pending state cannot authorize this family's build.
        sibling = (active or family) is not None and selected != (active or family)
        validate_record(root, selected, allow_pending=baseline or active == selected or sibling,
                        inactive=sibling, baseline=baseline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh-baseline-only", action="store_true")
    parser.add_argument("--family", choices=REPORTS)
    args = parser.parse_args()
    validate(Path(__file__).resolve().parents[1], baseline=args.refresh_baseline_only, family=args.family)


if __name__ == "__main__":
    main()
