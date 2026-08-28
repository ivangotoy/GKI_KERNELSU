#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
readonly ROOT
readonly BUILD_510="$ROOT/build-gki-5.10.sh"
readonly BUILD_66="$ROOT/build-gki-6.6.sh"
readonly CONFIG_510="$ROOT/.github/config/android12-5.10.json"
readonly CONFIG_66="$ROOT/.github/config/android15-6.6.json"
readonly MANIFEST_510="$ROOT/.github/config/manifests/android12-5.10.268-lts-head.xml"
readonly MANIFEST_66="$ROOT/.github/config/manifests/android15-6.6.142-lts-head.xml"
readonly NOMOUNT="$ROOT/.github/config/nomount-v2.0.0.json"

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
    try:
        text = path.read_text(encoding="utf-8").lower()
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
  for file in "$BUILD_510" "$BUILD_66" "$CONFIG_510" "$CONFIG_66" \
              "$MANIFEST_510" "$MANIFEST_66" "$NOMOUNT"; do
    require_file "$file"
  done
  python3 "$ROOT/tools/gki_6_6_contract.py" validate "$CONFIG_66"
  python3 "$ROOT/tools/nomount_contract.py" validate "$NOMOUNT"
  require_literal 'SOURCE_MODE="pinned-live-lts-head"' "$BUILD_510"
  require_literal 'SELECTED_HEAD_COMMIT="0f5ad2fa63ab5634b4f66a9b501ced6b7e501f92"' "$BUILD_510"
  require_literal 'RESOLVED_MANIFEST_SHA256="0fffbf6a95b019a9aad44ef81e6840802ea1e420170db5acf5706149472083a1"' "$BUILD_510"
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
  require_literal 'GKI_KERNEL_CACHE_DIR' "$BUILD_66"
  require_literal 'GKI_TOOLCHAIN_CACHE_DIR' "$BUILD_66"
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
  require_literal 'readonly LTO_MODE="full"' "$BUILD_510"
  require_literal 'readonly TOOLCHAIN_NAME="zyc-clang-17.0.0-20230725"' "$BUILD_510"
  require_literal 'readonly TOOLCHAIN_ARCHIVE_SHA256="5ee4f40c6919e3e3fe0dfe8679876eb93c9748edf0b3c6e07cb3488f93efeada"' "$BUILD_510"
  require_literal 'readonly EXPECTED_NORMAL_IMAGE_SHA256="c5d213acfb6a96f4ae5bac5db62249dd06ca597e4522eedd22a0a1d3848c0113"' "$BUILD_510"
  require_literal 'readonly EXPECTED_NORMALIZED_CONFIG_SHA256="6591c1545703a3ce5a51df8f488614e45002ac7ac6792840b720f76bf057fb11"' "$BUILD_510"
  require_literal 'CONFIG_LTO_CLANG_FULL=y' "$BUILD_510"
  require_literal '# CONFIG_LTO_CLANG_THIN is not set' "$BUILD_510"
  require_literal '"verification_status": "build-verified-not-boot-tested"' "$BUILD_510"
  require_literal '"runtime_validated": False' "$BUILD_66"
  require_literal 'prepare_frozen_zyc_toolchain' "$BUILD_66"
  require_literal '"artifact_status": "zyc-toolchain-build-verified"' "$BUILD_66"
  require_literal '"name": "zyc-clang-18.0.0git-20240124"' "$CONFIG_66"
  require_literal '"expected_compiled_config_sha256": "5b92cfaf547d1b0a8c3ff73483a078ba2871f9d6ba88f632711814801a2928c0"' "$CONFIG_66"
  require_literal '"observed_normal_image_sha256": "f463aef645588943bf7364c66dec990b0dc485b7b6f6d1a73730d069ecc39e7d"' "$CONFIG_66"
  require_literal '"image_payloads": [' "$CONFIG_66"
  require_literal '"Image"' "$CONFIG_66"
  require_literal '"ordinary_abi_compare_bypass": false' "$CONFIG_66"
  require_literal 'apply_patch_exact "$KERNEL_DIR/KernelSU-Next"' "$BUILD_66"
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

validate_public_layout
validate_pinned_sources
validate_host_storage
validate_substantive_build_contracts
printf 'Host build validation passed for generic GKI 5.10 and GKI 6.6.\n'
