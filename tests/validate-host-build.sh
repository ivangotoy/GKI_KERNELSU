#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
readonly ROOT
readonly EXPECTED_BUILD_SCRIPT_SHA256="2c73e0de5c5156425b314476c17b1817b8dfde7a1ac739ec31d6ca8db0ad98f2"
readonly BUILD_510="$ROOT/build-gki-5.10.sh"
readonly BUILD_66="$ROOT/build-gki-6.6.sh"
readonly CONFIG_510="$ROOT/.github/config/android12-5.10.json"
readonly CONFIG_66="$ROOT/.github/config/android15-6.6.json"
readonly MANIFEST_510="$ROOT/.github/config/manifests/android12-5.10.269-lts-head.xml"
readonly MANIFEST_66="$ROOT/.github/config/manifests/android15-6.6.144-lts-head.xml"
readonly NOMOUNT="$ROOT/.github/config/nomount.json"

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
require_file() { [[ -f "$1" && ! -L "$1" ]] || fail "required regular file is missing or unsafe: $1"; }
require_literal() {
  local literal="$1" file="$2"
  grep -Fq -- "$literal" "$file" || fail "required contract is absent from ${file#$ROOT/}: $literal"
}
forbid_literal() {
  local literal="$1" file="$2"
  ! grep -Fq -- "$literal" "$file" || fail "forbidden contract remains in ${file#$ROOT/}: $literal"
}

validate_public_layout() {
  [[ ! -e "$ROOT/.forgejo" ]] || fail "automation directory must be absent"
  [[ ! -e "$ROOT/.github/workflows" ]] || fail "workflow directory must be absent"
  [[ ! -e "$ROOT/.github/ISSUE_TEMPLATE" ]] || fail "issue templates must be absent"
  [[ ! -e "$ROOT/.source-commit" ]] || fail "private source marker must be absent"
  [[ ! -e "$ROOT/tools/forgejo_artifact_contract.py" ]] || fail "publication contract must be absent"
  [[ ! -e "$ROOT/tests/test_forgejo_artifact_publication.py" ]] || fail "publication test must be absent"

  mapfile -t entries < <(find "$ROOT" -xdev -maxdepth 1 -type f -name 'build-*.sh' -printf '%f\n' | sort)
  [[ "${#entries[@]}" == 2 ]] || fail "expected exactly two direct build entry points"
  [[ "${entries[0]}" == build-gki-5.10.sh && "${entries[1]}" == build-gki-6.6.sh ]] ||
    fail "direct build entry points are not the two GKI families"

  mapfile -t target_configs < <(find "$ROOT/.github/config" -xdev -maxdepth 1 -type f \
    -name 'android*-*.json' -printf '%f\n' | sort)
  [[ "${target_configs[*]}" == "android12-5.10.json android15-6.6.json" ]] ||
    fail "public target matrix is not exactly GKI 5.10 and GKI 6.6"

  if find "$ROOT" -xdev -path "$ROOT/.git" -prune -o -type f \
      \( -name '*.zip' -o -name Image \) -print -quit | grep -q .; then
    fail "output archive or kernel Image is present in the source snapshot"
  fi

  python3 - "$ROOT" <<'PY'
import pathlib
import gzip
import sys

root = pathlib.Path(sys.argv[1])
terms = (
    "nothing" + " phone", "nothing_" + "phone" + "3", "nothing-" + "phone" + "3",
    "phone" + "3", "n" + "p3", "metro" + "id", "sm" + "8735",
    "dit" + "ing", "/home/" + "ivan", "ai" + "max",
)
bypass_markers = ("bypass" + ".patch", "bypass" + "-image", "bypass" + "_image")
violations = []
for path in root.rglob("*"):
    if ".git" in path.parts or ".codex-work" in path.parts or not path.is_file():
        continue
    relative = path.relative_to(root).as_posix().lower()
    raw = path.read_bytes()
    if path.suffix.lower() == ".gz" or raw.startswith(b"\x1f\x8b"):
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError):
            violations.append(f"{relative}: invalid gzip fixture")
            continue
        text = raw.decode("utf-8", errors="replace").lower()
    else:
        try:
            text = raw.decode("utf-8").lower()
        except UnicodeDecodeError:
            continue
    if any(term in relative or term in text for term in terms):
        violations.append(f"{relative}: forbidden private/device identity")
    if any(marker in relative or marker in text for marker in bypass_markers):
        violations.append(f"{relative}: forbidden alternate payload path")
if violations:
    raise SystemExit("\n".join(violations))
PY
}

validate_pinned_sources() {
  local android15_manifest
  android15_manifest="$(cd "$ROOT" && python3 - <<'PYMANIFEST'
import hashlib, json, pathlib, sys
sys.path.insert(0, "tools")
import refresh_android15_6_6_components as refresh
root = pathlib.Path.cwd()
data = json.loads((root / ".github/config/android15-6.6.json").read_text())
plan = json.loads((root / "reproducibility/android15-6.6-component-refresh.json").read_text())
refresh.validate_config(data)
refresh.committed_component_contract(plan, data)
manifest = root / data["resolved_manifest"]["path"]
if manifest.is_symlink() or hashlib.sha256(manifest.read_bytes()).hexdigest() != data["resolved_manifest"]["sha256"]:
    raise SystemExit("Android15 manifest bytes differ from validated evidence")
expected = {pathlib.Path(".github/config/manifests/android12-5.10.269-lts-head.xml"),
            pathlib.Path(data["resolved_manifest"]["path"])}
actual = set(pathlib.Path(".github/config/manifests").iterdir())
if actual != expected or any(p.is_symlink() or not p.is_file() for p in actual):
    raise SystemExit("unexpected manifest file set")
print(data["resolved_manifest"]["path"])
PYMANIFEST
  )" || fail "validated manifest ownership failed"
  for file in "$BUILD_510" "$BUILD_66" "$CONFIG_510" "$CONFIG_66" \
              "$MANIFEST_510" "$MANIFEST_66" "$NOMOUNT"; do
    require_file "$file"
  done
  python3 "$ROOT/tools/gki_6_6_contract.py" validate "$CONFIG_66"
  python3 "$ROOT/tools/nomount_contract.py" validate "$NOMOUNT"
  [[ "$(sha256sum "$BUILD_510" | cut -d " " -f 1)" == "$EXPECTED_BUILD_SCRIPT_SHA256" ]] || fail "build script identity changed"
  require_literal 'SOURCE_MODE="pinned-live-lts-head"' "$BUILD_510"
  require_literal 'SELECTED_HEAD_COMMIT="d72835a035c6abebc8128a3850df7bac67eee580"' "$BUILD_510"
  require_literal 'RESOLVED_MANIFEST_SHA256="d2aecef180f37c88f7313ce1e2c4a8298bb6c00d577f3855dc1da6bf06f1d865"' "$BUILD_510"
  require_literal 'TARGET_CONFIG="$REPO_ROOT/.github/config/android15-6.6.json"' "$BUILD_66"
  require_literal 'CONFIG_MANIFEST_RELATIVE="${CONFIG_IDENTITY[2]}"' "$BUILD_66"
  require_literal 'PINNED_MANIFEST="$REPO_ROOT/$CONFIG_MANIFEST_RELATIVE"' "$BUILD_66"
  require_literal 'verify_selected_lts_head' "$BUILD_66"
  require_literal 'verify_component_freshness pre_build' "$BUILD_66"
}

validate_host_storage() {
  for file in "$BUILD_510" "$BUILD_66" \
              "$ROOT/tools/run-gki-5.10-sandbox.sh" "$ROOT/tools/run-gki-6.6-sandbox.sh"; do
    require_file "$file"
    require_literal 'HOME' "$file"
    require_literal 'XDG_CACHE_HOME' "$file"
  done
  require_literal 'GKI_KERNEL_CACHE_DIR' "$BUILD_510"
  require_literal 'GKI_TOOLCHAIN_CACHE_DIR' "$BUILD_510"
  require_literal 'GKI_BUILD_ROOT' "$BUILD_510"
  require_literal 'GKI_KERNEL_CACHE_DIR' "$ROOT/tools/resolve_android15_source_cache.py"
  require_literal 'verify_official_toolchain' "$BUILD_66"
  require_literal 'GKI_BAZEL_CACHE_DIR' "$BUILD_66"
  require_literal 'GKI_OUTPUT_DIR' "$BUILD_66"
  require_literal 'tmpfs|ramfs|devtmpfs' "$ROOT/tools/run-gki-5.10-sandbox.sh"
  require_literal 'case "$fs" in ext4|xfs)' "$ROOT/tools/run-gki-6.6-sandbox.sh"
  require_literal '--setenv HOME /home/gki' "$ROOT/tools/run-gki-5.10-sandbox.sh"
  require_literal '--setenv HOME /home/gki' "$ROOT/tools/run-gki-6.6-sandbox.sh"
  require_literal 'GKI_CCACHE_DIR' "$ROOT/tools/run-gki-5.10-sandbox.sh"
  require_literal 'GKI_CACHE_REFERENCE_SNAPSHOT' "$ROOT/tools/run-gki-5.10-sandbox.sh"
  require_literal 'GKI_CACHE_REFERENCE_SNAPSHOT' "$ROOT/tools/run-gki-6.6-sandbox.sh"
  require_literal 'GKI_BAZEL_CACHE_DIR' "$ROOT/tools/run-gki-6.6-sandbox.sh"
}

validate_substantive_build_contracts() {
  for file in "$BUILD_510" "$BUILD_66"; do
    require_literal 'KernelSU' "$file"
    require_literal 'SUSFS' "$file"
    require_literal 'NoMount' "$file"
    require_literal 'LTO_MODE' "$file"
    require_literal 'provenance' "$file"
    require_literal 'sha256sum' "$file"
  done
  require_literal 'EXPECTED_KERNELSU_VERSION="33342"' "$BUILD_510"
  require_literal 'readonly LTO_MODE="full"' "$BUILD_510"
  require_literal 'readonly TOOLCHAIN_NAME="zyc-clang-17.0.0-20230725"' "$BUILD_510"
  require_literal 'readonly TOOLCHAIN_ARCHIVE_SHA256="5ee4f40c6919e3e3fe0dfe8679876eb93c9748edf0b3c6e07cb3488f93efeada"' "$BUILD_510"
  require_literal 'readonly EXPECTED_NORMAL_IMAGE_SHA256="834bd7e797a5b5c314254758893559b54056035e5fbebc25365d6a17f58c2559"' "$BUILD_510"
  require_literal 'readonly EXPECTED_NORMALIZED_CONFIG_SHA256="0311702843413325557c783403a4eb9fa4a60f338969f463b38a3371b50c039b"' "$BUILD_510"
  require_literal 'CONFIG_LTO_CLANG_FULL=y' "$BUILD_510"
  require_literal '# CONFIG_LTO_CLANG_THIN is not set' "$BUILD_510"
  require_literal '"verification_status": "build-verified-not-boot-tested"' "$BUILD_510"
  require_literal '"runtime_validated": False' "$BUILD_66"
  require_literal 'verify_official_toolchain' "$BUILD_66"
  require_literal '"artifact_status": "official-toolchain-candidate"' "$BUILD_66"
  require_literal '"name": "clang-r510928"' "$CONFIG_66"
  require_literal '"expected_compiled_config_sha256": "08214e8432132756c90728182adea16c6d1720ef5532ea4952023c8ebd27b177"' "$CONFIG_66"
  require_literal '"observed_normal_image_sha256": "5d6a526e00371a4122c97239c7f85df3153c19dee2c7a36559699f37f2ca08dd"' "$CONFIG_66"
  require_literal '"image_payloads": [' "$CONFIG_66"
  require_literal '"Image"' "$CONFIG_66"
  require_literal '"ordinary_abi_compare_bypass": false' "$CONFIG_66"
  require_literal 'python3 "$REPO_ROOT/tools/selinux_hide_compat.py" --linkage' "$BUILD_66"
  require_literal 'setup_nomount' "$BUILD_66"
  require_literal 'zipfile.ZipFile' "$BUILD_66"
  require_literal 'package_inventory' "$BUILD_66"
  require_file "$ROOT/tools/refresh_android12_components.py"
  require_file "$ROOT/tools/refresh_android15_6_6_components.py"
  require_file "$ROOT/tools/kernel_patches_semantic_freshness.py"
  require_file "$ROOT/tools/kernelsu_semantic_freshness.py"
  for file in \
      "$ROOT/tools/baseband-guard-contract.py" \
      "$ROOT/tools/cache-correctness-audit.py" \
      "$ROOT/tools/ccache-clang-wrapper.sh" \
      "$ROOT/tools/pstore-audit.py" \
      "$ROOT/tools/runtime-kernelsu-susfs-validation.py"; do
    require_file "$file"
  done
  require_literal 'CONFIG_RCU_LAZY' "$ROOT/tools/compiled-config-inventory.py"
  require_literal 'CONFIG_ZRAM_MULTI_COMP' "$ROOT/tools/compiled-config-inventory.py"
  require_literal 'CONFIG_LRU_GEN_ENABLED' "$ROOT/tools/compiled-config-inventory.py"
  require_literal '"compiler_identity": compiled_config_inventory["compiler_identity"]' "$BUILD_510"
  require_literal '"compiler_identity": compiled_inventory["compiler_identity"]' "$BUILD_66"
  require_literal 'CACHE_CORRECTNESS_OUTPUT' "$BUILD_510"
  require_literal 'CACHE_CORRECTNESS_OUTPUT' "$BUILD_66"
}

validate_refresh_source_evidence() {
  python3 - "$CONFIG_510" \
    "$ROOT/reproducibility/latest-component-refresh.json" \
    "$ROOT/reproducibility/latest-component-refresh-approval.json" \
    "$BUILD_510" \
    "$ROOT/tools/refresh_android12_components.py" \
    "$ROOT/tests/validate-host-build.sh" "false" <<'PY'
import importlib.util
import inspect
import hashlib
import hmac
import json
import os
import pathlib
import sys

config_path, plan_path, approval_path = map(pathlib.Path, sys.argv[1:4])
plan_bytes = plan_path.read_bytes()
approval_bytes = approval_path.read_bytes()
_config = json.loads(config_path.read_bytes())
plan = json.loads(plan_bytes)
approval = json.loads(approval_bytes)
build_path = pathlib.Path(sys.argv[4])
build_text = build_path.read_text()
tool_path = pathlib.Path(sys.argv[5])
sys.path.insert(0, str(tool_path.parent.parent))
from tools import refresh_android12_components as tool
if tool.CURRENT_TOOLCHAIN_POLICY != (
    "immutable-experimental-zyc-clang-17.0.0-20230725-fulllto"
):
    raise SystemExit("FAIL: Android 12 refresh toolchain policy changed")
reviewed_path_text = os.environ.get("GKI_REFRESH_PLAN_FILE")
expected_sha256 = os.environ.get("GKI_REFRESH_PLAN_SHA256")
refresh_baseline_only = sys.argv[7] == "true"
if refresh_baseline_only and (reviewed_path_text is not None or expected_sha256 is not None):
    raise SystemExit("FAIL: refresh-only baseline cannot use candidate evidence")
baseline_migration = refresh_baseline_only and "host_contract" not in plan
bindings = tool.calibration_bindings(pathlib.Path(sys.argv[6]).read_text())
candidate_mode = False
if reviewed_path_text is None and expected_sha256 is None:
    pass
elif reviewed_path_text is None or expected_sha256 is None:
    raise SystemExit("FAIL: Android 12 candidate plan path/hash pair is incomplete")
else:
    if tool.HEX64.fullmatch(expected_sha256) is None:
        raise SystemExit("FAIL: Android 12 candidate plan hash is malformed")
    reviewed_path = pathlib.Path(reviewed_path_text)
    if (
        not reviewed_path.is_absolute()
        or reviewed_path.is_symlink()
        or not reviewed_path.is_file()
    ):
        raise SystemExit("FAIL: Android 12 candidate plan path is unsafe")
    reviewed_bytes = reviewed_path.read_bytes()
    reviewed_sha256 = hashlib.sha256(reviewed_bytes).hexdigest()
    if not hmac.compare_digest(reviewed_sha256, expected_sha256):
        raise SystemExit("FAIL: committed plan is not the exact generated plan")
    reviewed_plan = json.loads(reviewed_bytes)
    if reviewed_plan.get("selected_source") == plan.get("selected_source"):
        candidate_mode = True
        if reviewed_bytes != plan_bytes:
            raise SystemExit(
                "FAIL: Android 12 committed plan is not the exact candidate plan"
            )
    else:
        android15_path = plan_path.parent / "android15-6.6-component-refresh.json"
        android15_bytes = android15_path.read_bytes()
        android15_plan = json.loads(android15_bytes)
        if (
            reviewed_plan.get("selected_source")
            != android15_plan.get("selected_source")
            or reviewed_bytes != android15_bytes
        ):
            raise SystemExit("FAIL: candidate plan target is unknown or not committed exactly")

steady_state_live_mode = False
if candidate_mode:
    expected_toolchain_policy = tool.CURRENT_TOOLCHAIN_POLICY
else:
    historical_markers = (
        hashlib.sha256(plan_bytes).hexdigest() == tool.RUN_562_PLAN_SHA256,
        hashlib.sha256(approval_bytes).hexdigest() == tool.RUN_562_APPROVAL_SHA256,
        tool.one_assignment(build_text, "CONFIG_HASH_CALIBRATION_SOURCE")
        == tool.RUN_562_CLEAN_CCACHE_CALIBRATION_SOURCE,
        isinstance(plan, dict)
        and isinstance(plan.get("policy"), dict)
        and plan["policy"].get("toolchain")
        == tool.RUN_562_HISTORICAL_TOOLCHAIN_POLICY,
    )
    if all(historical_markers):
        expected_toolchain_policy = tool.RUN_562_HISTORICAL_TOOLCHAIN_POLICY
    elif any(historical_markers):
        raise SystemExit("FAIL: Android 12 refresh evidence mixes historical and live state")
    else:
        steady_state_live_mode = True
        expected_toolchain_policy = tool.CURRENT_TOOLCHAIN_POLICY
approval_validator_source = inspect.getsource(
    tool.validate_refresh_approval_evidence
)
for forbidden in (
    "repository_root",
    "subprocess",
    "git_text",
    "rev-list",
    "cat-file",
    '"git"',
    "'git'",
    '["git"',
    "run(",
):
    if forbidden in approval_validator_source:
        raise SystemExit(
            "FAIL: Android 12 approval validation performs or accepts "
            f"historical Git object lookup machinery: {forbidden}"
        )
source = tool.selected_source_identity(build_text)
resolved_manifest = tool.resolved_manifest_identity(build_text)
if source["selected_head_commit"] == source["patchlevel_baseline"]["peeled_commit"]:
    raise SystemExit("FAIL: selected source equals patchlevel baseline")
expected_plan_keys = {
    "schema_version", "base_repository_commit", "calibration_required",
    "changes_detected", "policy", "components", "kernelsu", "selected_source",
    "resolved_manifest",
}
if "host_contract" in plan:
    expected_plan_keys.add("host_contract")
if "source_transition" in plan:
    expected_plan_keys.add("source_transition")
if "nomount" in plan:
    expected_plan_keys.add("nomount")
if plan.get("schema_version") == 2:
    expected_plan_keys.add("nomount_transition")
if "susfs_patches" in plan:
    expected_plan_keys.add("susfs_patches")
if tool.official_freshness.FIELD in plan:
    expected_plan_keys.add(tool.official_freshness.FIELD)
if set(plan) != expected_plan_keys:
    raise SystemExit("FAIL: Android 12 refresh plan schema changed")
if plan["selected_source"] != source or plan["resolved_manifest"] != resolved_manifest:
    raise SystemExit("FAIL: Android 12 refresh plan source evidence mismatch")
if (
    tool.selected_source_identity(build_text) != source
    or tool.resolved_manifest_identity(build_text) != resolved_manifest
):
    raise SystemExit("FAIL: Android 12 build source/manifest evidence mismatch")
if (
    tool.one_assignment(build_text, "KMI_GENERATION") != "9"
    or tool.one_assignment(build_text, "TOOLCHAIN_NAME")
    != "zyc-clang-17.0.0-20230725"
):
    raise SystemExit("FAIL: Android 12 build KMI/toolchain identity changed")
approval_status = approval.get("status")
if approval_status == "component-refresh-awaiting-approved-calibration":
    if approval.get("base_repository_commit") != plan["base_repository_commit"]:
        raise SystemExit("FAIL: Android 12 pending evidence is not plan-bound")
elif approval_status == "calibration-carried-forward-unconsumed-kernel-patches":
    if approval.get("candidate_parent_commit") != plan["base_repository_commit"]:
        raise SystemExit("FAIL: Android 12 carried candidate parent evidence is not plan-bound")
else:
    if approval.get("candidate_parent_commit") != plan["base_repository_commit"]:
        raise SystemExit("FAIL: Android 12 candidate parent evidence is not plan-bound")
    if approval.get("candidate_repository_commit") == approval["candidate_parent_commit"]:
        raise SystemExit("FAIL: Android 12 candidate commit equals its recorded parent")
expected_source_policy = (
    "pinned-live-lts-head-bounded-forward-retarget"
    if "source_transition" in plan
    else "pinned-live-lts-head-fail-if-branch-advances"
)
if plan["policy"] != {
    "calibration": "selected-source-dependent-fail-closed",
    "component_updates": "review-moving-refs-without-changing-source",
    "rewrites": "fail-closed-for-human-review",
    "selected_source": expected_source_policy,
    "toolchain": expected_toolchain_policy,
}:
    raise SystemExit("FAIL: Android 12 refresh policy changed")
if approval_status == "calibration-carried-forward-unconsumed-kernel-patches":
    if plan["calibration_required"] is not False:
        raise SystemExit("FAIL: carried Android 12 calibration decision is inconsistent")
elif plan["calibration_required"] is not True:
    raise SystemExit("FAIL: source-retarget calibration requirement is not recorded")
if plan["changes_detected"] is not True:
    raise SystemExit("FAIL: source-retarget calibration is not marked pending")
try:
    if baseline_migration:
        tool.validate_refresh_baseline_migration(plan_bytes, approval_bytes, build_text,
            plan_path=plan_path, bindings=bindings)
    else:
        tool.validate_plan(plan, build_text, expected_component_pins="new")
except (OSError, ValueError, tool.RefreshError) as error:
    raise SystemExit(f"FAIL: tracked Android 12 refresh plan is unsafe: {error}") from error
pending_approval = tool.pending_refresh_approval(plan)
historical_pending = (
    approval == pending_approval
    and tool.calibration_is_stale(build_text)
    and tool.pending_calibration_matches_plan(build_text, plan)
)
if candidate_mode:
    try:
        calibration_pending = tool.calibration_is_pending(build_text, nomount_pair=tool.plan_nomount_identity(plan))
    except (ValueError, tool.RefreshError) as error:
        raise SystemExit(
            f"FAIL: Android 12 candidate calibration evidence is unsafe: {error}"
        ) from error
    if approval == pending_approval:
        if not (calibration_pending or historical_pending):
            raise SystemExit("FAIL: pending Android 12 candidate approval has frozen calibration")
    elif calibration_pending:
        raise SystemExit("FAIL: frozen Android 12 candidate approval has pending calibration")
elif steady_state_live_mode and not historical_pending:
    try:
        calibration_pending = tool.calibration_is_pending(build_text, nomount_pair=tool.plan_nomount_identity(plan))
    except (ValueError, tool.RefreshError) as error:
        raise SystemExit(
            f"FAIL: Android 12 steady-state calibration evidence is unsafe: {error}"
        ) from error
    if approval == pending_approval:
        raise SystemExit("FAIL: pending Android 12 approval is not valid in steady-state main")
    if calibration_pending:
        raise SystemExit("FAIL: frozen Android 12 steady-state approval has pending calibration")
    frozen_calibrations_by_evidence_sha256 = {
        "03a67b4e66a9235e81e49d91ea8f92384f6553be90372237250dc8279d91ca21": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "b6439f79f33b1fae4dc963ecb7aa878a018bb1a28c1038374bed508ca70cf21d",
            "EXPECTED_NORMAL_IMAGE_SHA256": "7075e286516219a1cf092d0061a20414c9af53f04546bc159fcdce2df4a5aa28",
            "candidate_repository_commit": "68a8d624324f931e080173927646ddfac2fbed79",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 641
        },
        "0755d13b7239d46390045d7d42a591e769a5ac5500f8b65842eadfd4367d70a8": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "03ad226c92be5a82ad08baa7635d02b7817411e5ca359e59765a030e157a49e8",
            "EXPECTED_NORMAL_IMAGE_SHA256": "7f0569ba0c16a95cb4a1c258b8700fd9af955add3773e471863f488768b5f758",
            "candidate_repository_commit": "d15c7efa702a38c82ce48e3a4c43ed02885dbce8",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 672,
            "nomount": {
                "commit": "7919faf2ab574110e388a4f444e5fef909c24e16",
                "kernel_source_tree": "1db28c52e79a3c6c0085b4c7a9599781631bc629",
                "module_artifact_name": "NoMount-v2.0.0-dev-7919faf-427",
                "module_asset_path": "resources/nomount/NoMount-v2.0.0-dev-7919faf-427.zip",
                "module_asset_sha256": "42fee738bb9b43b5c6214bf96ebfe0687e80524ff0e8e788f93ba91490062eed",
                "module_asset_size": 237789,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/34699605419/NoMount-v2.0.0-dev-7919faf-427.zip",
                "module_build": {
                    "artifact_digest": "sha256:42fee738bb9b43b5c6214bf96ebfe0687e80524ff0e8e788f93ba91490062eed",
                    "artifact_id": 10299527913,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "7919faf2ab574110e388a4f444e5fef909c24e16",
                    "run_id": 34699605419,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/34699605419",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.0.0 (427-7919faf-dev)",
                    "versionCode": "427"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            }
        },
        "1419952f907d85513383c9ffb10b72325ee016dd9872a0e1b42a927b6b1715c2": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "6591c1545703a3ce5a51df8f488614e45002ac7ac6792840b720f76bf057fb11",
            "EXPECTED_NORMAL_IMAGE_SHA256": "c5d213acfb6a96f4ae5bac5db62249dd06ca597e4522eedd22a0a1d3848c0113",
            "candidate_repository_commit": "bfdcb68d2852fd5158334692314684cd8f8c35ed",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 635
        },
        "283c15cdd363cf5b9b7c4128e31cd005232a109e3d06d380d188ad4736bb5508": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "03ad226c92be5a82ad08baa7635d02b7817411e5ca359e59765a030e157a49e8",
            "EXPECTED_NORMAL_IMAGE_SHA256": "8c6759d6b7da2a354f8508b5b3fe9265b9df8fd267c5f0f9fdb75decc0bd7dfd",
            "candidate_repository_commit": "4f3be706f0659107d45e4c5b881909f44e3e9ea4",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 666,
            "nomount": {
                "commit": "7919faf2ab574110e388a4f444e5fef909c24e16",
                "kernel_source_tree": "1db28c52e79a3c6c0085b4c7a9599781631bc629",
                "module_artifact_name": "NoMount-v2.0.0-dev-7919faf-427",
                "module_asset_path": "resources/nomount/NoMount-v2.0.0-dev-7919faf-427.zip",
                "module_asset_sha256": "42fee738bb9b43b5c6214bf96ebfe0687e80524ff0e8e788f93ba91490062eed",
                "module_asset_size": 237789,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/34699605419/NoMount-v2.0.0-dev-7919faf-427.zip",
                "module_build": {
                    "artifact_digest": "sha256:42fee738bb9b43b5c6214bf96ebfe0687e80524ff0e8e788f93ba91490062eed",
                    "artifact_id": 10299527913,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "7919faf2ab574110e388a4f444e5fef909c24e16",
                    "run_id": 34699605419,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/34699605419",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.0.0 (427-7919faf-dev)",
                    "versionCode": "427"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            }
        },
        "3e0dc0e3d18128c773e59b89b988b6f454c14e0688d23982d99f610b18a01960": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "03ad226c92be5a82ad08baa7635d02b7817411e5ca359e59765a030e157a49e8",
            "EXPECTED_NORMAL_IMAGE_SHA256": "ee4a4d2af7424fcb6fdd615b82baab33a5f2cefc859d9b685bf13617b335bf01",
            "candidate_repository_commit": "23182e73eeaec6325534228972e311645d4430da",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 704,
            "nomount": {
                "commit": "6b1be186322d4e0bdc465cf27f6fc0d3679087c6",
                "kernel_source_tree": "1b42611abb41058235f36b94454c6d2d8ce1b145",
                "module_artifact_name": "NoMount-v2.0.0-dev-6b1be18-460",
                "module_asset_path": "resources/nomount/NoMount-v2.0.0-dev-6b1be18-460.zip",
                "module_asset_sha256": "59ce7e0ae2866597eadaeb168e95d634716538a006072c09f91f81b8b55d8d2e",
                "module_asset_size": 231077,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/36272134250/NoMount-v2.0.0-dev-6b1be18-460.zip",
                "module_build": {
                    "artifact_digest": "sha256:59ce7e0ae2866597eadaeb168e95d634716538a006072c09f91f81b8b55d8d2e",
                    "artifact_id": 10915838282,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "6b1be186322d4e0bdc465cf27f6fc0d3679087c6",
                    "run_id": 36272134250,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/36272134250",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.0.0 (460-6b1be18-dev)",
                    "versionCode": "460"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            }
        },
        "4e5bba28e95d053b29db46c5907ec8da56894504b2c27dda1d85c1e3b2236273": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "03ad226c92be5a82ad08baa7635d02b7817411e5ca359e59765a030e157a49e8",
            "EXPECTED_NORMAL_IMAGE_SHA256": "fcde6b3691a0267a0129738f464b7cb95417e51d520a64f189661ca746596d76",
            "candidate_repository_commit": "a2d53b00f974dc5b9f0cfe355e8360dcd1259db7",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 644
        },
        "58d63626ec1d0de3ba3248ecb22ef4f3cece67ad82e82490a5d41c0a03a1070b": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "0311702843413325557c783403a4eb9fa4a60f338969f463b38a3371b50c039b",
            "EXPECTED_NORMAL_IMAGE_SHA256": "2ecf6d3bafb1c6365577a830c130b005395ea8548ee9f94a2f590a149299bfba",
            "candidate_repository_commit": "76176b42a6084298badbb272e76def76a1193ba6",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 769,
            "host_contract": {
                "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
                "host_clang_sha256": "ea47045f5972b743ec57a6757e80cf3ddc652ee38929947051d9598bb489ff24",
                "host_clang_version": "clang version 23.1.1",
                "host_clangxx_sha256": "fdc52142be6e833aceebde32e8bb40217ae1b499db695dc5571117ad589167f8",
                "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
                "host_lld_sha256": "c6f5310961879d0fca51441ea0ea9aab3c1bbf59110bbe260d857ca732863f3a",
                "host_lld_version": "LLD 23.1.1 (compatible with GNU linkers)"
            },
            "nomount": {
                "commit": "d5955a268ee75f6c9cd0823597b60c338d2e5a9d",
                "kernel_source_tree": "00fb14dcbf213bae5f967427ea451328d8a1cd91",
                "module_artifact_name": "NoMount-v2.1.0-dev-d5955a2-542",
                "module_asset_path": "resources/nomount/NoMount-v2.1.0-dev-d5955a2-542.zip",
                "module_asset_sha256": "9cce1678f27d03aabfd657934684a550e9c97d35eb1802bbdab57ae8a0af52e2",
                "module_asset_size": 264924,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/38205188037/NoMount-v2.1.0-dev-d5955a2-542.zip",
                "module_build": {
                    "artifact_digest": "sha256:9cce1678f27d03aabfd657934684a550e9c97d35eb1802bbdab57ae8a0af52e2",
                    "artifact_id": 11726807238,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "d5955a268ee75f6c9cd0823597b60c338d2e5a9d",
                    "run_id": 38205188037,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/38205188037",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.1.0 (542-d5955a2-dev)",
                    "versionCode": "542"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            }
        },
        "70c39805de7c5e86ee4ec591ddaf2783c387233fa18e35a1edff60d9d2df6181": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "0311702843413325557c783403a4eb9fa4a60f338969f463b38a3371b50c039b",
            "EXPECTED_NORMAL_IMAGE_SHA256": "834bd7e797a5b5c314254758893559b54056035e5fbebc25365d6a17f58c2559",
            "candidate_repository_commit": "bd810fb914f7bb7beb6210f66414d049df80b000",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 777,
            "host_contract": {
                "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
                "host_clang_sha256": "ea47045f5972b743ec57a6757e80cf3ddc652ee38929947051d9598bb489ff24",
                "host_clang_version": "clang version 23.1.1",
                "host_clangxx_sha256": "fdc52142be6e833aceebde32e8bb40217ae1b499db695dc5571117ad589167f8",
                "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
                "host_lld_sha256": "c6f5310961879d0fca51441ea0ea9aab3c1bbf59110bbe260d857ca732863f3a",
                "host_lld_version": "LLD 23.1.1 (compatible with GNU linkers)"
            },
            "nomount": {
                "commit": "baf22db687a91f442b28959db5cbd063b7e4a1ed",
                "kernel_source_tree": "85a3ffd3b0af244460941652f373b39e8a5f4a4b",
                "module_artifact_name": "NoMount-v2.1.0-dev-baf22db-544",
                "module_asset_path": "resources/nomount/NoMount-v2.1.0-dev-baf22db-544.zip",
                "module_asset_sha256": "2af8e941b65d0b80e3df889dd5b4c0b457b7ddc34c795346fec02b75687cfdfb",
                "module_asset_size": 262502,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/38221330039/NoMount-v2.1.0-dev-baf22db-544.zip",
                "module_build": {
                    "artifact_digest": "sha256:2af8e941b65d0b80e3df889dd5b4c0b457b7ddc34c795346fec02b75687cfdfb",
                    "artifact_id": 11734560740,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "baf22db687a91f442b28959db5cbd063b7e4a1ed",
                    "run_id": 38221330039,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/38221330039",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.1.0 (544-baf22db-dev)",
                    "versionCode": "544"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            }
        },
        "d490aa0753a8b62a7fd7214e475d2684c0f33e92969beab60e4c3012afb495b6": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "0311702843413325557c783403a4eb9fa4a60f338969f463b38a3371b50c039b",
            "EXPECTED_NORMAL_IMAGE_SHA256": "8770241846044612ca26003caf6c2189985944dfcbc3eda989da4d4d01760ede",
            "candidate_repository_commit": "853b8c1766ba3e3a324c0e5a2d6eaad78156a1f0",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 760,
            "host_contract": {
                "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
                "host_clang_sha256": "ea47045f5972b743ec57a6757e80cf3ddc652ee38929947051d9598bb489ff24",
                "host_clang_version": "clang version 23.1.1",
                "host_clangxx_sha256": "fdc52142be6e833aceebde32e8bb40217ae1b499db695dc5571117ad589167f8",
                "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
                "host_lld_sha256": "c6f5310961879d0fca51441ea0ea9aab3c1bbf59110bbe260d857ca732863f3a",
                "host_lld_version": "LLD 23.1.1 (compatible with GNU linkers)"
            },
            "nomount": {
                "commit": "fcaa6c4935d1eabcbb91e86521b61442bdff12e9",
                "kernel_source_tree": "f9f28abe328e31555aa68978f6c31286a7bd32d4",
                "module_artifact_name": "NoMount-v2.1.0-dev-fcaa6c4-536",
                "module_asset_path": "resources/nomount/NoMount-v2.1.0-dev-fcaa6c4-536.zip",
                "module_asset_sha256": "084670a6adbf72ef892b5ebc4886502b86c991279501584dc27f44ee9d30e30d",
                "module_asset_size": 261625,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/38161224251/NoMount-v2.1.0-dev-fcaa6c4-536.zip",
                "module_build": {
                    "artifact_digest": "sha256:084670a6adbf72ef892b5ebc4886502b86c991279501584dc27f44ee9d30e30d",
                    "artifact_id": 11710941490,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "fcaa6c4935d1eabcbb91e86521b61442bdff12e9",
                    "run_id": 38161224251,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/38161224251",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.1.0 (536-fcaa6c4-dev)",
                    "versionCode": "536"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            }
        }
    }
    try:
        if not baseline_migration:
            tool.validate_calibration_binding(approval, build_text, frozen_calibrations_by_evidence_sha256)
    except tool.RefreshError as error:
        raise SystemExit(f"FAIL: Android 12 steady-state calibration binding is unsafe: {error}") from error
if not baseline_migration:
    try:
        if plan.get("host_contract") != tool.current_host_contract(build_text):
            raise tool.RefreshError("production plan lacks current host contract")
        if approval != pending_approval:
            tool.validate_calibration_binding(approval, build_text, bindings)
    except tool.RefreshError as error:
        raise SystemExit(f"FAIL: Android 12 current host evidence is unsafe: {error}") from error
try:
    tool.validate_refresh_approval_evidence(
        approval,
        plan,
        plan_path=plan_path,
        build_text=build_text,
        pending_approval=pending_approval,
    )
except (OSError, tool.RefreshError) as error:
    raise SystemExit(f"FAIL: Android 12 refresh approval evidence is unsafe: {error}") from error
PY
  : # Source and calibration evidence validated.
}

validate_kernelsu_refresh_binding() {
  PYTHONPATH="$ROOT" python3 - "$ROOT" <<'PY'
import json
import hashlib
import hmac
import os
import pathlib
import sys

from tools import gki_6_6_contract as android15_contract
from tools import refresh_android12_components as android12_refresh

root = pathlib.Path(sys.argv[1])
if hasattr(android12_refresh, "retain_kernelsu_pins_if_semantically_current"):
    raise SystemExit("FAIL: Android12 still has tuple-specific KernelSU retention")
for required in ("paired_forward_kernelsu_relation", "verify_official_kernelsu_base", "load_bound_plan"):
    if not hasattr(android12_refresh, required):
        raise SystemExit(f"FAIL: Android12 refresh gate is missing {required}")
config_path = root / ".github/config/android15-6.6.json"
plan_path = root / "reproducibility/android15-6.6-component-refresh.json"
approval_path = root / "reproducibility/android15-6.6-component-refresh-approval.json"
config = json.loads(config_path.read_text())
plan_bytes = plan_path.read_bytes()
plan = json.loads(plan_bytes)
official_sync = config.get("kernelsu_official_sync", {})
if official_sync.get("commit") != config.get("dependencies", {}).get("kernelsu_base"):
    raise SystemExit("FAIL: official-sync tuple is incoherent")
android15_contract.validate_target(config, plan)
plan_sha256 = hashlib.sha256(plan_bytes).hexdigest()

reviewed_path_text = os.environ.get("GKI_REFRESH_PLAN_FILE", "")
expected_sha256 = os.environ.get("GKI_REFRESH_PLAN_SHA256", "")
if bool(reviewed_path_text) != bool(expected_sha256):
    raise SystemExit("FAIL: generated plan path/hash pair is incomplete")
active_plan_target = None
if reviewed_path_text:
    reviewed_path = pathlib.Path(reviewed_path_text)
    if reviewed_path.is_symlink() or not reviewed_path.is_file():
        raise SystemExit("FAIL: generated plan path is unsafe")
    reviewed_bytes = reviewed_path.read_bytes()
    reviewed_sha256 = hashlib.sha256(reviewed_bytes).hexdigest()
    if not hmac.compare_digest(reviewed_sha256, expected_sha256):
        raise SystemExit("FAIL: committed plan is not the exact generated plan")
    reviewed_plan = json.loads(reviewed_bytes)
    if reviewed_plan.get("selected_source") == plan.get("selected_source"):
        active_plan_target = "android15"
        if reviewed_bytes != plan_bytes:
            raise SystemExit("FAIL: Android15 committed plan is not the exact generated plan")
    else:
        android12_path = root / "reproducibility/latest-component-refresh.json"
        android12_bytes = android12_path.read_bytes()
        android12_plan = json.loads(android12_bytes)
        if (reviewed_plan.get("selected_source") != android12_plan.get("selected_source")
                or reviewed_bytes != android12_bytes):
            raise SystemExit("FAIL: generated plan target is unknown or not committed exactly")
        android12_refresh.validate_plan(
            reviewed_plan,
            (root / "build-gki-5.10.sh").read_text(),
            expected_component_pins="new",
        )
        active_plan_target = "android12"

calibration = config.get("candidate_calibration", {})
pending = (
    calibration.get("expected_compiled_config_sha256") == "0" * 64
    and calibration.get("observed_normal_image_sha256") == "0" * 64
    and calibration.get("source") == android15_contract.pending_calibration_source(config)
)
if pending:
    pending_approval = {
        "schema_version": 1,
        "status": "component-refresh-awaiting-approved-calibration",
        "base_repository_commit": plan.get("base_repository_commit"),
        "refresh_plan_sha256": plan_sha256,
        "selected_source": plan.get("selected_source"),
        "resolved_manifest": plan.get("resolved_manifest"),
    }
    approval = json.loads(approval_path.read_text())
    if active_plan_target != "android15" and approval != pending_approval:
        raise SystemExit("FAIL: pending Android15 candidate has no exact generated plan")
else:
    approval = json.loads(approval_path.read_text())
    if (approval.get("schema_version") != 1
            or approval.get("refresh_plan_sha256") != plan_sha256
            or approval.get("selected_source") != plan.get("selected_source")):
        raise SystemExit("FAIL: frozen Android15 candidate approval/plan identity diverged")
android15 = (root / "build-gki-6.6.sh").read_text()
required = "KernelSU refs moved; run the component refresh workflow"
for name in ("build-gki-5.10.sh", "build-gki-6.6.sh"):
    text = (root / name).read_text()
    if "tools/kernelsu_semantic_freshness.py" in text or required not in text:
        raise SystemExit(f"FAIL: {name} exact-pin refresh redirect is missing")
PY
  : # Coherent refresh and generated-plan binding validated.
}

validate_public_layout
validate_kernelsu_refresh_binding
validate_refresh_source_evidence
validate_pinned_sources
validate_host_storage
validate_substantive_build_contracts
printf 'Host build validation passed for generic GKI 5.10 and GKI 6.6.\n'
