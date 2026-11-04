"""Validate the exact discovery plan carried by a source calibration fixture."""
import hashlib
import json
import zipfile
from . import refresh_android12_components as a12
from . import refresh_android15_6_6_components as a15

def verify(root, family, archive, digest, base, changed, performed):
    with zipfile.ZipFile(archive) as bundle:
        members = bundle.infolist()
        if (len(members) != 1 or members[0].filename != "refresh-plan.json"
                or members[0].file_size > 4 * 1024 * 1024 or bundle.testzip() is not None):
            raise ValueError("parent plan artifact member/size mismatch")
        raw = bundle.read(members[0])
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("parent discovery plan hash mismatch")
    plan = json.loads(raw)
    if (plan.get("family") != family or plan.get("base_repository_commit") != base
            or plan.get("changes_detected") is not changed
            or plan.get("calibration_required") is not performed):
        raise ValueError("parent plan family/base/decision mismatch")
    if family == "android12-5.10":
        text = (root / "build-gki-5.10.sh").read_text()
        a12.validate_plan(plan, text, expected_component_pins="new", workspace=root)
        if a12.calibration_is_pending(text) or a12.calibration_is_stale(text):
            raise ValueError("child requires frozen Android12 calibration")
        report = root / "reproducibility/latest-component-refresh.json"
    else:
        data = json.loads((root / ".github/config/android15-6.6.json").read_bytes())
        a15.validate_plan(plan, data, applied=True, workspace=root)
        if a15.calibration_state(data, current_epoch=a15.refresh_source_contract.gki.wild_build_epoch(data)) != "frozen":
            raise ValueError("child requires frozen Android15 calibration")
        report = root / "reproducibility/android15-6.6-component-refresh.json"
    if performed and report.read_bytes() != raw:
        raise ValueError("calibrated child report differs from parent discovery")
