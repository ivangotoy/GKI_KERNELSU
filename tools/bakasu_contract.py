"""Pinned BakaSU identity; no claims of calibration or Next approval."""
import argparse
import copy
import hashlib
import json
import re
from pathlib import Path

try:
    from . import bakasu_source
except ImportError:
    import bakasu_source

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "reproducibility/android15-6.6-bakasu.json"
# Auxiliary patches only: the family-specific upstream SUSFS kernel patch is
# applied and verified separately by source integration.
SUSFS_PATCHES = {
    "schema_version": 2,
    "root_implementation": "bakasu",
    "root_identity": {
        "implementation": "BakaSU",
        "repository": "https://github.com/Baka-SU/BakaSU.git",
        "commit": bakasu_source.COMMIT,
        "version": bakasu_source.COMMIT_COUNT + bakasu_source.VERSION_OFFSET,
        "commit_count": bakasu_source.COMMIT_COUNT,
        "version_offset": bakasu_source.VERSION_OFFSET,
        "tag": bakasu_source.TAG,
        "tag_commit": bakasu_source.TAG_COMMIT,
        "full_version": f"{bakasu_source.TAG}-{bakasu_source.COMMIT[:8]}",
        "manager": "BakaSU Manager",
        "wild_root_setup_commit": bakasu_source.WILD_COMMIT,
    },
    "patches": [],
    "open_redirect": "y",
}

PLANS = {"android12": "latest-component-refresh.json",
         "android15": "android15-6.6-component-refresh.json"}
FAMILIES = {"android12": "android12-5.10", "android15": "android15-6.6"}


def validate_selection(selection, family):
    """Validate retained source bytes; live ancestry is reproved by the producer."""
    if (not isinstance(selection, dict) or set(selection) !=
            {"family", "component", "identity", "source", "transformation"}
            or selection["family"] != FAMILIES[family]):
        raise ValueError("BakaSU selected source family/schema mismatch")
    source = selection["source"]
    files = {name: bakasu_source.source_file(source, name) for name in bakasu_source.validate_closure(source)}
    expected_fields = {'identity', 'hashes', 'files'} | ({'modes'} if len(files) > len(bakasu_source.SOURCE_PATHS) else set())
    if set(source) != expected_fields or set(source["files"]) != set(files) or set(source["hashes"]) != set(files):
        raise ValueError("BakaSU selected source file set changed")
    try:
        from . import selinux_hide_compat, susfs_read_context
    except ImportError:
        import selinux_hide_compat, susfs_read_context
    selinux_hide_compat.validate_candidate(files)
    susfs_read_context.validate_signature(files['kernel/runtime/ksud_integration.c'].encode(),
                                         files['kernel/runtime/ksud.h'].encode())
    selected = identity(source=source)
    if family == 'android15':
        from_source = source['hashes']['kernel/tools/susfs_compat.mk'] == selinux_hide_compat.A15_CURRENT_HASHES['kernel/tools/susfs_compat.mk']
        if (from_source and selected['commit'] != selinux_hide_compat.A15_CURRENT
                and not selinux_hide_compat.android12_extended(source)):
            raise ValueError('unsupported Android15 BakaSU identity')
        if len(files) > len(bakasu_source.SOURCE_PATHS):
            selinux_hide_compat.android15_producer(source)
    if selected['commit'] == bakasu_source.COMMIT:
        historical = dict(zip(bakasu_source.SOURCE_PATHS[:2], bakasu_source.SOURCE_SHA256), **bakasu_source.IMMUTABLE)
        if selected != identity() or any(source['hashes'][name] != value for name, value in historical.items()):
            raise ValueError("historical BakaSU source changed")
    component = selection['component']
    old = component.get('old', '')
    expected = dict(name='BakaSU', url=selected['repository'], ref='refs/heads/main',
                    old=old, new=selected['commit'],
                    relation='unchanged' if old == selected['commit'] else 'forward')
    if (re.fullmatch('[0-9a-f]{40}', old) is None or old == '0' * 40
            or component != expected or selection['identity'] != selected):
        raise ValueError("BakaSU selected component/identity mismatch")
    paths = bakasu_source.SOURCE_PATHS[:2]
    after = bakasu_source.transform(*(files[name] for name in paths), source=source)
    proof = {name: dict(before_sha256=hashlib.sha256(files[name].encode()).hexdigest(),
                        after_sha256=hashlib.sha256(value.encode()).hexdigest())
             for name, value in zip(paths, after)}
    if len(files) > len(bakasu_source.SOURCE_PATHS):
        proof['upstream_source_sha256'] = dict(source['hashes'])
        proof['upstream_source_modes'] = dict(source['modes'])
    if selection['transformation'] != proof:
        raise ValueError("BakaSU selected transformation changed")
    return selection


def plan_selection(plan, family, pin=None, *, applied=True):
    selection = plan.get('root_selection')
    key = 'KERNELSU_COMMIT' if family == 'android12' else 'bakasu'
    if selection is None:
        expected = dict(name='BakaSU', url=identity()['repository'], ref=bakasu_source.COMMIT,
                        old=bakasu_source.COMMIT, new=bakasu_source.COMMIT, relation='pinned-boot-tested')
        if (plan.get('family') != FAMILIES[family] or plan.get('root_implementation') != 'bakasu'
                or plan.get('kernelsu') != identity() or plan.get('bakasu_source') != source_proof()
                or plan.get('components', {}).get(key) != expected
                or pin not in (None, bakasu_source.COMMIT)):
            raise ValueError('historical BakaSU plan identity/source changed')
        return None
    validate_selection(selection, family)
    if (plan.get('family') != FAMILIES[family] or plan.get('root_implementation') != 'bakasu'
            or plan.get('components', {}).get(key) != selection['component']
            or plan.get('kernelsu') != selection['identity']
            or plan.get('bakasu_source') != selection['transformation']
            or pin is not None and pin != selection['component']['new' if applied else 'old']):
        raise ValueError('BakaSU plan selected source/pin mismatch')
    return selection


def active_selection(workspace, family):
    workspace = Path(workspace)
    if family == 'android12':
        matches = re.findall(r'^readonly KERNELSU_COMMIT="([^"\n]+)"$', (workspace / 'build-gki-5.10.sh').read_text(), re.M)
        if len(matches) != 1:
            raise ValueError('BakaSU family pin missing')
        pin = matches[0]
    else:
        pin = json.loads((workspace / '.github/config/android15-6.6.json').read_text())['dependencies']['bakasu']
    path = workspace / 'reproducibility' / PLANS[family]
    if path.is_file():
        plan = json.loads(path.read_text())
        if 'root_selection' in plan:
            return plan_selection(plan, family, pin)
    if pin != bakasu_source.COMMIT:
        raise ValueError('selected BakaSU source record missing')
    return None


def selected_identity(selection):
    return identity() if selection is None else selection['identity']


def source_proof(selection=None):
    return (json.loads(RECORD.read_text())['source_transformation'] if selection is None
            else selection['transformation'])


def selected_source(workspace, family):
    selection = active_selection(workspace, family)
    return None if selection is None else selection['source']


def patches(root_identity):
    result = copy.deepcopy(SUSFS_PATCHES)
    result['root_identity'] = root_identity
    return result


def validate_identity(value):
    if not isinstance(value, dict):
        raise ValueError("BakaSU root identity missing")
    metadata = bakasu_source.validate_identity({key: value.get(key) for key in
        ('commit', 'commit_count', 'tag', 'tag_commit')})
    expected = identity()
    expected.update(metadata, version=metadata['commit_count'] + bakasu_source.VERSION_OFFSET,
                    full_version=f"{metadata['tag']}-{metadata['commit'][:8]}")
    if value != expected or value['commit'] == bakasu_source.COMMIT and value != identity():
        raise ValueError('BakaSU root identity malformed')
    return value


def calibration_state(profile, *, current_epoch=None):
    calibration = profile.get("candidate_calibration")
    pending = json.loads(RECORD.read_text())["calibration"]
    if calibration == pending:
        return "pending"
    if (not isinstance(calibration, dict)
            or set(calibration) != set(pending) | {"build_epoch"}
            or calibration.get("status") != "frozen"
            or any(not isinstance(calibration.get(key), str)
                   or re.fullmatch(r"[0-9a-f]{64}", calibration[key]) is None
                   or calibration[key] == "0" * 64
                   for key in ("expected_compiled_config_sha256", "observed_normal_image_sha256"))
            or re.fullmatch(r"forgejo-refresh-run-[1-9][0-9]*-commit-[0-9a-f]{40}",
                            str(calibration.get("source", ""))) is None
            or type(calibration.get("build_epoch")) is not int
            or calibration["build_epoch"] <= 0):
        raise ValueError("BakaSU calibration is malformed")
    return "stale" if current_epoch is not None and calibration["build_epoch"] != current_epoch else "frozen"


def review_metadata():
    """Return producer-bound profile metadata, independent of later source audits."""
    review = json.loads((ROOT / "reproducibility/wild-upstream-review.json").read_text())
    metadata = review["production_profile_review_metadata"]
    if (set(metadata) != {"wild_updates_through_commit", "wild_updates_through_date"}
            or not any(batch["through_inclusive"] == metadata["wild_updates_through_commit"]
                       for batch in review["review_batches"])):
        raise ValueError("production profile source review boundary is not retained")
    return metadata


def validate_profile(profile):
    """Validate Baka and retain non-root fields, with ledger-bound review metadata."""
    record = json.loads(RECORD.read_text())
    calibration_state(profile)
    identity = profile.get("kernelsu_identity")
    validate_identity(identity)
    if (profile.get("root_implementation") != "bakasu"
            or profile.get("dependencies", {}).get("bakasu") != identity['commit']):
        raise ValueError("BakaSU root identity changed")
    baseline_nonroot = record["retained_nonroot_profile"]
    if set(profile) != set(baseline_nonroot) | {"root_implementation", "kernelsu_identity", "candidate_calibration"}:
        raise ValueError("BakaSU profile field set changed")
    deps = profile.get("dependencies")
    if (not isinstance(deps, dict) or set(deps) != set(baseline_nonroot["dependencies"]) | {"bakasu"}
            or any(not isinstance(pin, str) or re.fullmatch(r"[0-9a-f]{40}", pin) is None
                   or pin == "0" * 40 for pin in deps.values())):
        raise ValueError("BakaSU dependency identity malformed")
    retained = copy.deepcopy(profile)
    for key in ("root_implementation", "kernelsu_identity", "candidate_calibration"):
        retained.pop(key)
    retained["dependencies"].pop("bakasu")
    baseline = copy.deepcopy(record["retained_nonroot_profile"])
    # A new source review advances metadata, not the historical root migration
    # baseline or any compiled/calibration evidence. Bind both fields exactly;
    # arbitrary review identities must still fail profile validation.
    for key, expected in review_metadata().items():
        if retained[key] != expected:
            raise ValueError("BakaSU source review metadata differs from ledger: " + key)
        retained[key] = baseline[key]
    try:
        from .zyc18_toolchain import EXPECTED
    except ImportError:
        if __package__:
            from .zyc18_toolchain import EXPECTED
        else:
            from zyc18_toolchain import EXPECTED
    if retained['official_toolchain'] != EXPECTED:
        raise ValueError('BakaSU selected compiler identity differs from ZyC18 contract')
    retained['official_toolchain'] = baseline['official_toolchain']
    moving = {"dependencies", "selected_head_commit", "kernel_version", "sublevel",
              "source_date_epoch", "source_date_iso8601", "resolved_manifest", "build_identity"}
    for key in moving:
        retained.pop(key)
        baseline.pop(key)
    for key in ("source_commit", "document", "config_groups"):
        retained["droidspaces_contract"].pop(key)
        baseline["droidspaces_contract"].pop(key)
    if retained != baseline:
        raise ValueError("BakaSU ROOT CORE changed retained non-root fields")


def identity(*, source=None):
    result = json.loads(RECORD.read_text())["identity"]
    if source is not None:
        selected = bakasu_source.validate_identity(source['identity'])
        # This is metadata for a source proof, not a calibration/phase approval.
        for name in bakasu_source.validate_closure(source):
            bakasu_source.source_file(source, name)
        result.update(selected)
        result['version'] = selected['commit_count'] + bakasu_source.VERSION_OFFSET
        result['full_version'] = f"{selected['tag']}-{selected['commit'][:8]}"
    return result


def workspace_profile(workspace, family):
    selected = selected_identity(active_selection(workspace, family))
    if family == "android12":
        text = (workspace / "build-gki-5.10.sh").read_text()
        expected = {"KERNELSU_COMMIT": selected['commit'],
                    "EXPECTED_KERNELSU_VERSION": str(selected["version"]),
                    "KERNELSU_TAG": selected['tag'],
                    "BAKASU_REPOSITORY": selected["repository"]}
        for name, value in expected.items():
            if re.findall(r'^readonly ' + name + r'="([^"\n]+)"$', text, re.M) != [value]:
                raise ValueError("Android12 BakaSU identity changed: " + name)
        return {"family": "android12-5.10", "root_implementation": "bakasu",
                "kernelsu_identity": selected}
    if family != "android15":
        raise ValueError("unknown Baka family")
    profile = json.loads((workspace / ".github/config/android15-6.6.json").read_text())
    validate_profile(profile)
    if profile['kernelsu_identity'] != selected:
        raise ValueError('BakaSU profile differs from selected source')
    return profile


def validate_phase_profile(profile):
    if profile.get("family") == "android12-5.10":
        if profile != {"family": "android12-5.10", "root_implementation": "bakasu",
                       "kernelsu_identity": validate_identity(profile.get('kernelsu_identity'))}:
            raise ValueError("Android12 phase root identity changed")
    else:
        validate_profile(profile)


def validate_root_phases(phases, selection=None):
    expected = {"schema_version": 1, "policy": "frozen-immutable-pins",
                "identity": selected_identity(selection), "phases": ["pre_build", "post_compile", "pre_package"]}
    if phases != expected:
        raise ValueError("BakaSU pinned-source phase evidence mismatch")


def validate_phases(phases, profile):
    validate_phase_profile(profile)
    expected = {"schema_version": 1, "policy": "frozen-immutable-pins",
                "identity": profile["kernelsu_identity"],
                "phases": ["pre_build", "post_compile", "pre_package"]}
    if phases != expected:
        raise ValueError("BakaSU pinned-source phase evidence mismatch")


def validate_artifact_phases(phases, workspace, family, *, expected_commit=None):
    """Calibration uses root phases; frozen releases retain their repository input binding."""
    profile = workspace_profile(workspace, family)
    validate_phases(phases, profile)


def load_source_evidence(source_root, *, source=None, family=None):
    evidence = json.loads((source_root / "bakasu-source.json").read_text())
    expected = (json.loads(RECORD.read_text())["source_transformation"] if source is None
                else bakasu_source.verify(source_root / 'kernel/BakaSU', source=source, family=family))
    if evidence != expected:
        raise ValueError("BakaSU source transformation evidence mismatch")
    return evidence


def record_phase(output, phase, profile):
    validate_phase_profile(profile)
    order = ["pre_build", "post_compile", "pre_package"]
    evidence = {"schema_version": 1, "policy": "frozen-immutable-pins",
                "identity": profile["kernelsu_identity"], "phases": []}
    if output.exists():
        evidence = json.loads(output.read_text())
    expected = {"schema_version": 1, "policy": "frozen-immutable-pins",
                "identity": profile["kernelsu_identity"], "phases": order[:order.index(phase)]}
    if evidence != expected:
        raise ValueError("BakaSU pinned-source phase order/identity mismatch")
    evidence["phases"].append(phase)
    output.write_text(json.dumps(evidence, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--family", choices=("android12", "android15"), default="android15")
    parser.add_argument("--phase", choices=("pre_build", "post_compile", "pre_package"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    profile = workspace_profile(args.workspace, args.family)
    record_phase(args.output, args.phase, profile)
