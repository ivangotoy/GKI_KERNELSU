#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
readonly ROOT
readonly EXPECTED_BUILD_SCRIPT_SHA256="a6ad710d39e42f05782ddaaa97cdddfdaea35d6d5fd68d63255ba76919c1ec9b"
readonly BUILD_510="$ROOT/build-gki-5.10.sh"
readonly BUILD_66="$ROOT/build-gki-6.6.sh"
readonly CONFIG_66="$ROOT/.github/config/android15-6.6.json"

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
import gzip
import os
import pathlib
import re
import stat
import sys

root = pathlib.Path(sys.argv[1])
# Owner-specific identities stay out of this public file: an optional private
# list (one lowercase term per line, matched as a whole word) is named by
# GKI_PRIVACY_TERMS_FILE; it must be an absolute, owned regular file that only
# its owner can read or write. Generic shapes below are always checked.
terms_path = os.environ.get("GKI_PRIVACY_TERMS_FILE")
terms = ()
if terms_path is not None:
    try:
        if not os.path.isabs(terms_path):
            raise ValueError
        fd = os.open(terms_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ValueError
            terms = tuple(line.strip().lower() for line in stream.read().decode("utf-8").splitlines() if line.strip())
    except (OSError, ValueError, UnicodeDecodeError):
        raise SystemExit("GKI_PRIVACY_TERMS_FILE is not a private readable file") from None
term_pattern = re.compile("|".join(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])" for term in terms)) if terms else None
home_pattern = re.compile(r"/home/(?!gki(?![a-z0-9_-])|public-builder(?![a-z0-9_-]))[a-z_][a-z0-9_-]*")
ipv4_pattern = re.compile(r"(?<![\w.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\w.])")
documentation_ipv4 = ((192, 0, 2), (198, 51, 100), (203, 0, 113))


def private_shape(text):
    if home_pattern.search(text):
        return True
    for match in ipv4_pattern.finditer(text):
        octets = tuple(int(value) for value in match.groups())
        if max(octets) <= 255 and octets[:3] not in documentation_ipv4:
            return True
    return False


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
    if (term_pattern is not None and term_pattern.search(relative + "\n" + text)) or private_shape(relative + "\n" + text):
        violations.append(f"{relative}: forbidden private/device identity")
    if any(marker in relative or marker in text for marker in bypass_markers):
        violations.append(f"{relative}: forbidden alternate payload path")
if violations:
    raise SystemExit("\n".join(violations))
PY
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
  require_literal 'prepare_frozen_zyc_toolchain' "$BUILD_66"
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
  require_literal 'EXPECTED_KERNELSU_VERSION="35257"' "$BUILD_510"
  require_literal 'readonly LTO_MODE="full"' "$BUILD_510"
  require_literal 'readonly TOOLCHAIN_NAME="zyc-clang-17.0.0-20230725"' "$BUILD_510"
  require_literal 'readonly TOOLCHAIN_ARCHIVE_SHA256="5ee4f40c6919e3e3fe0dfe8679876eb93c9748edf0b3c6e07cb3488f93efeada"' "$BUILD_510"
  require_literal 'readonly EXPECTED_NORMAL_IMAGE_SHA256="0f3949eedbaf516d44010644c2486f1cdc4410f1f798bdd75d64f485e245fa81"' "$BUILD_510"
  require_literal 'readonly EXPECTED_NORMALIZED_CONFIG_SHA256="e76335cdc2cc4bd3c94c9cc7d96b101f54ccc59db99abb78738c7894f1c7eae5"' "$BUILD_510"
  require_literal 'CONFIG_LTO_CLANG_FULL=y' "$BUILD_510"
  require_literal '# CONFIG_LTO_CLANG_THIN is not set' "$BUILD_510"
  require_literal '"verification_status": "build-verified-not-boot-tested"' "$BUILD_510"
  require_literal '"runtime_validated": False' "$BUILD_66"
  require_literal 'prepare_frozen_zyc_toolchain' "$BUILD_66"
  require_literal '"artifact_status": "experimental-zyc-toolchain-candidate"' "$BUILD_66"
  require_literal '"name": "zyc-clang-18.0.0git-20240124"' "$CONFIG_66"
  require_literal '"expected_compiled_config_sha256": "4e7cf0031fac5ff56bae75dd21edb5bad7422cebf66a1aa2d34f95d81922650f"' "$CONFIG_66"
  require_literal '"observed_normal_image_sha256": "5976ef3d7c3354ac3fccb9ba8feb67e0574103590572aa6f2d75defa7c725545"' "$CONFIG_66"
  require_literal '"image_payloads": [' "$CONFIG_66"
  require_literal '"Image"' "$CONFIG_66"
  require_literal '"ordinary_abi_compare_bypass": false' "$CONFIG_66"
  require_literal 'python3 "$REPO_ROOT/tools/bakasu_source.py" --workspace' "$BUILD_66"
  require_literal 'setup_nomount' "$BUILD_66"
  require_literal 'zipfile.ZipFile' "$BUILD_66"
  require_literal 'package_inventory' "$BUILD_66"
  require_file "$ROOT/tools/refresh_android12_components.py"
  require_file "$ROOT/tools/refresh_android15_6_6_components.py"
  require_file "$ROOT/tools/kernel_patches_semantic_freshness.py"
  require_file "$ROOT/tools/bakasu_source.py"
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

validate_manifest_ownership() {
  (cd "$ROOT" && python3 - <<'PYMANIFEST'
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
expected = {pathlib.Path(".github/config/manifests/android12-5.10.272-lts-head.xml"),
            pathlib.Path(data["resolved_manifest"]["path"])}
actual = set(pathlib.Path(".github/config/manifests").iterdir())
if actual != expected or any(p.is_symlink() or not p.is_file() for p in actual):
    raise SystemExit("unexpected manifest file set")
print(data["resolved_manifest"]["path"])
PYMANIFEST
  )
}

validate_source_snapshot() {
  PYTHONPATH="$ROOT" python3 - "$ROOT" <<'PYCONTRACT'
import hashlib, json, pathlib, sys
from tools import refresh_android12_components as a12
from tools import refresh_android15_6_6_components as a15
from tools import gki_6_6_contract as gki
from tools import bakasu_baseline
root = pathlib.Path(sys.argv[1])
text = (root / 'build-gki-5.10.sh').read_text()
def validate_android12_calibration():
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
        "08209f2a3e9bf38510dae24e8eef8b326464f27e57ee681475f02b60f0cd42e3": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "aa88ddb08af2f8e0f0e1eadf72bdf6f3b75504ddb7409f6e3ccc578b5b3809c0",
            "EXPECTED_NORMAL_IMAGE_SHA256": "58f89d7832cda5ec13a63d1ebd9e28aaab47b887e38b3a5644989f79db0003ca",
            "bakasu_source": {
                "kernel/Kbuild": {
                    "after_sha256": "d7fcfcac1b75a9b4e31b11ba562560af7c67969a6999c96907bd36310d16d4c9",
                    "before_sha256": "b3a3f70fa96935fef441dfef12abf9808195b7806b88f911980226f65a095e60"
                },
                "kernel/tools/susfs_compat.mk": {
                    "after_sha256": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e",
                    "before_sha256": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e"
                },
                "upstream_source_modes": {
                    "kernel/Kbuild": "100644",
                    "kernel/Kconfig": "100644",
                    "kernel/compat/apatch_conflict.h": "100644",
                    "kernel/compat/kernel_compat.h": "100644",
                    "kernel/core/init.c": "100644",
                    "kernel/feature/adb_root.h": "100644",
                    "kernel/feature/dynamic_manager.h": "100644",
                    "kernel/feature/kernel_umount.h": "100644",
                    "kernel/feature/module_blacklist.h": "100644",
                    "kernel/feature/selinux_hide.c": "100644",
                    "kernel/feature/selinux_hide.h": "100644",
                    "kernel/feature/shell_su_adb_only.h": "100644",
                    "kernel/feature/sucompat.h": "100644",
                    "kernel/feature/sulog.h": "100644",
                    "kernel/hook/lsm_hook_magic.h": "100644",
                    "kernel/hook/lsm_hooks.h": "100644",
                    "kernel/hook/patch_memory.h": "100644",
                    "kernel/hook/setuid_hook.h": "100644",
                    "kernel/hook/syscall_event_bridge.h": "100644",
                    "kernel/hook/syscall_hook.h": "100644",
                    "kernel/hook/syscall_hook_manager.h": "100644",
                    "kernel/hook/tp_marker.h": "100644",
                    "kernel/include/arch.h": "100644",
                    "kernel/include/klog.h": "100644",
                    "kernel/include/ksu.h": "100644",
                    "kernel/include/uapi": "120000",
                    "kernel/infra/btf_parser.c": "100644",
                    "kernel/infra/btf_parser.h": "100644",
                    "kernel/infra/file_wrapper.c": "100644",
                    "kernel/infra/file_wrapper.h": "100644",
                    "kernel/infra/symbol_resolver.h": "100644",
                    "kernel/manager/apk_sign.h": "100644",
                    "kernel/manager/manager_identity.h": "100644",
                    "kernel/manager/manager_observer.h": "100644",
                    "kernel/manager/manager_sign.h": "100644",
                    "kernel/manager/throne_tracker.c": "100644",
                    "kernel/manager/throne_tracker.h": "100644",
                    "kernel/policy/allowlist.h": "100644",
                    "kernel/policy/app_profile.h": "100644",
                    "kernel/policy/feature.h": "100644",
                    "kernel/preinit/blob.S": "100644",
                    "kernel/preinit/preinit.c": "100644",
                    "kernel/preinit/preinit.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-arm.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-arm64.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-riscv.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-x86.h": "100644",
                    "kernel/preinit/runner/nolibc/arch.h": "100644",
                    "kernel/preinit/runner/nolibc/compiler.h": "100644",
                    "kernel/preinit/runner/nolibc/crt.h": "100644",
                    "kernel/preinit/runner/nolibc/ctype.h": "100644",
                    "kernel/preinit/runner/nolibc/dirent.h": "100644",
                    "kernel/preinit/runner/nolibc/elf.h": "100644",
                    "kernel/preinit/runner/nolibc/errno.h": "100644",
                    "kernel/preinit/runner/nolibc/fcntl.h": "100644",
                    "kernel/preinit/runner/nolibc/getopt.h": "100644",
                    "kernel/preinit/runner/nolibc/limits.h": "100644",
                    "kernel/preinit/runner/nolibc/math.h": "100644",
                    "kernel/preinit/runner/nolibc/nolibc.h": "100644",
                    "kernel/preinit/runner/nolibc/poll.h": "100644",
                    "kernel/preinit/runner/nolibc/sched.h": "100644",
                    "kernel/preinit/runner/nolibc/signal.h": "100644",
                    "kernel/preinit/runner/nolibc/stackprotector.h": "100644",
                    "kernel/preinit/runner/nolibc/std.h": "100644",
                    "kernel/preinit/runner/nolibc/stdarg.h": "100644",
                    "kernel/preinit/runner/nolibc/stdbool.h": "100644",
                    "kernel/preinit/runner/nolibc/stddef.h": "100644",
                    "kernel/preinit/runner/nolibc/stdint.h": "100644",
                    "kernel/preinit/runner/nolibc/stdio.h": "100644",
                    "kernel/preinit/runner/nolibc/stdlib.h": "100644",
                    "kernel/preinit/runner/nolibc/string.h": "100644",
                    "kernel/preinit/runner/nolibc/sys.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/auxv.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/ioctl.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/mman.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/mount.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/prctl.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/random.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/reboot.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/resource.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/stat.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/syscall.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/sysmacros.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/time.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/timerfd.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/types.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/utsname.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/wait.h": "100644",
                    "kernel/preinit/runner/nolibc/time.h": "100644",
                    "kernel/preinit/runner/nolibc/types.h": "100644",
                    "kernel/preinit/runner/nolibc/unistd.h": "100644",
                    "kernel/preinit/runner/runner.c": "100644",
                    "kernel/runtime/ksud.h": "100644",
                    "kernel/runtime/ksud_boot.h": "100644",
                    "kernel/runtime/ksud_integration.c": "100644",
                    "kernel/selinux/inode.c": "100644",
                    "kernel/selinux/rules.c": "100644",
                    "kernel/selinux/selinux.c": "100644",
                    "kernel/selinux/selinux.h": "100644",
                    "kernel/selinux/selinux_defs.h": "100644",
                    "kernel/selinux/sepolicy.h": "100644",
                    "kernel/sulog/event.h": "100644",
                    "kernel/sulog/fd.h": "100644",
                    "kernel/supercall/dispatch.c": "100644",
                    "kernel/supercall/internal.h": "100644",
                    "kernel/supercall/supercall.h": "100644",
                    "kernel/tools/code_generation/preinit_runner/preinit_runner.mk": "100644",
                    "kernel/tools/susfs_compat.mk": "100644",
                    "uapi/app_profile.h": "100644",
                    "uapi/feature.h": "100644",
                    "uapi/ksu.h": "100644",
                    "uapi/selinux.h": "100644",
                    "uapi/sulog.h": "100644",
                    "uapi/supercall.h": "100644"
                },
                "upstream_source_sha256": {
                    "kernel/Kbuild": "b3a3f70fa96935fef441dfef12abf9808195b7806b88f911980226f65a095e60",
                    "kernel/Kconfig": "2f10a71bc72dbb082fb9beaaaa59a292c5875b0c18f0f914d5489030a77f342d",
                    "kernel/compat/apatch_conflict.h": "9143625b9c820dca71114677b7ac20a92dd728cca12c844be53b7981931a5c2b",
                    "kernel/compat/kernel_compat.h": "2ac7d86964e5ae1471b515d5ed70211b6b6dc5c7102f8ba507a4c157da5e61de",
                    "kernel/core/init.c": "19b0202f82efcb66542e2e45897931521364382494380a4f78cee4b0c0529f88",
                    "kernel/feature/adb_root.h": "5f52b45eb53e6d554239291981e084d16fa2e80e2c656cd9456e76e4791f968e",
                    "kernel/feature/dynamic_manager.h": "d4380130fce7f201f1e831941d249ab93edafc22575904628c0f2417ed20df1b",
                    "kernel/feature/kernel_umount.h": "5ec6c536d1dadbd84be5e735425547bc792d9f0b0b43adc4b8eca1f5266b0993",
                    "kernel/feature/module_blacklist.h": "746dabd2ee63c5cf924defc0d5d86196f5e9d727480e6abecdc046dc207fed0e",
                    "kernel/feature/selinux_hide.c": "802cb44b9e2d59ca4de2517ceeb290fdcca050fec599b8e3f7eee52f193e50e7",
                    "kernel/feature/selinux_hide.h": "a2342ccd4a26f5d76608759461b7a9fc7b8e99c6abba4027a548fc044bc3fb33",
                    "kernel/feature/shell_su_adb_only.h": "5fef4f8cc23d6338991ab30e442136c3b8eb0ad07fc479faecfff8b28f4e4652",
                    "kernel/feature/sucompat.h": "e18cda16748775dc9a3d53710fe2601a20c3a81c207114f127ad84eb61539473",
                    "kernel/feature/sulog.h": "753991b56d0b4c431cfc33a8deea683fa57b6f05ee13c8d66028a921e69eb046",
                    "kernel/hook/lsm_hook_magic.h": "693dec72aaaa81400693f69f5ada53c01542166835188f2609eab9a8a2278ef4",
                    "kernel/hook/lsm_hooks.h": "907da32b82f30a0af30665aa7dd06e3dcdec9cab43249384a61ce4ba792acf75",
                    "kernel/hook/patch_memory.h": "a50dfa8768c89d1f31f0b1133f44b4386c4765e75b64fc96d390fd9eeef947fc",
                    "kernel/hook/setuid_hook.h": "12b482823dc03e1fe3deba94f409078c8ec40ef23cb1a8e7e1eb208072663f5c",
                    "kernel/hook/syscall_event_bridge.h": "252afbb7af93659d4494732d88be5ff59d0d9f4aa5fd6c2f4b3ad99d9906d3fe",
                    "kernel/hook/syscall_hook.h": "6d279f14d2a14a82f252a30d0d6701bffa22642ee371c4a1a6714d259b293e14",
                    "kernel/hook/syscall_hook_manager.h": "1278d2aa40e3640682560a2a9502782462d6cc0b5f4908fe090fbbfa231a2c91",
                    "kernel/hook/tp_marker.h": "af7de3d73905ce31bb3ccbc7d354496991ff98af8e643a03ff21f6df122fcceb",
                    "kernel/include/arch.h": "84cd3804faab495620913616236e20c2ffc8f7ad4ca591fd0383d835cf7194b9",
                    "kernel/include/klog.h": "880615619bc43207bf5f6227a8317ce2b6925f298a4e4816f1889596e3c98cdb",
                    "kernel/include/ksu.h": "94a3745ba0d155400666035c54e587e3dfb49cf8956695a6600ec390db745bea",
                    "kernel/include/uapi": "3056129f5da5ffe0db7ca7a0fab29c199575727e55bb5bafc884f510af398de4",
                    "kernel/infra/btf_parser.c": "cc81049786568bd9adad4b8428d4f13165433e277a555863e4c837efaff5cac2",
                    "kernel/infra/btf_parser.h": "56efa2dce3f33d650745ec172927f6b2275a5b0085283a80227d9e66be10d3b5",
                    "kernel/infra/file_wrapper.c": "81dfdf4ff567d3ba6127846ab2519f7d65cbaa0f1ea2fac8ddd70d99e9759426",
                    "kernel/infra/file_wrapper.h": "58b15b29daba43699a82fc2f42fcdf927f9cdcd01cf079f7f3f9ce67b2dd89c9",
                    "kernel/infra/symbol_resolver.h": "8e25a7c0f42e7d4d52302327fb33a458816b0e000b319610bc36be366f10d6f3",
                    "kernel/manager/apk_sign.h": "52ae73d04abc842e2277c3d7360cb325220569c1f888d09837ea5427ff34771f",
                    "kernel/manager/manager_identity.h": "371fef1e9a91bb269090a28f4dcc4c182c9eb2f696ce9c1380c61210ab1af358",
                    "kernel/manager/manager_observer.h": "511ed234c8336dc33a23aa59cbebacaacfcffbb6ef1e005167e95df0801b6714",
                    "kernel/manager/manager_sign.h": "f387367c04f8c2bfcb7bd7bb46316dd1e802e92c87e20b5d2590256f564397ea",
                    "kernel/manager/throne_tracker.c": "ccb8e63b10e145d894d83bfcae937bde5b605717991d58c61ac59329776a0dbb",
                    "kernel/manager/throne_tracker.h": "9ada871b770067b94753712a69c65123954ac23f83a583c85713d518b4ec40b0",
                    "kernel/policy/allowlist.h": "3d7ec32595e7116bbfbf357588053152ab0af657329cf77db73428c55968c1e7",
                    "kernel/policy/app_profile.h": "7474eb42ba4b42578630df3409a569f5cd6c687bc507a7c49af5913e37545a71",
                    "kernel/policy/feature.h": "2f004ac54aca75e79d3a58c247e5115e31eb3cfb48b07cb38f73135fbee73a5e",
                    "kernel/preinit/blob.S": "5d6728571f07ebbc60f6ab82f54d59a6c0833229fe21e7f827f7fbfca0dea23c",
                    "kernel/preinit/preinit.c": "cbc553aeb19bf59307c1130dae66d70546974eba4f01e85fec8e4cc21a2c230b",
                    "kernel/preinit/preinit.h": "2bbf8086b664038278ef4e1d2ee1c352792e602935e38879eda204133bbd4c5d",
                    "kernel/preinit/runner/nolibc/arch-arm.h": "88f7ad3eac3718af1a4474d6a9b715f8d7c04387065a030bef624f3d6e0ebbee",
                    "kernel/preinit/runner/nolibc/arch-arm64.h": "3da03594c317ca8424f404b07dfe79846b2ef176b51609f3adc7c02b805541cc",
                    "kernel/preinit/runner/nolibc/arch-riscv.h": "5771580f06a2824e0ba1bd0339e3edcfaf123b1099d99b498308e450c2619321",
                    "kernel/preinit/runner/nolibc/arch-x86.h": "dff3728a7975b40f07ed1ce581b7e80156a20ab4ecd1ce23eb74f838481319f7",
                    "kernel/preinit/runner/nolibc/arch.h": "75506ea664a78d978b23a236bd30422b3a1292b4bd849b368846050152db1613",
                    "kernel/preinit/runner/nolibc/compiler.h": "6d5815e9d5e1cac17a1701546b2971dca14f44277d53995202e61fe78c8fd108",
                    "kernel/preinit/runner/nolibc/crt.h": "d55e7a6c9ddb17ab23420757187d271660b7a998b90cc451c8cd6f44d8e30481",
                    "kernel/preinit/runner/nolibc/ctype.h": "d47103ed42d636e71b6a29bf130388132c96630986b8bd85c0b6de3b17ac3391",
                    "kernel/preinit/runner/nolibc/dirent.h": "0819a5d125c3cd57a96427ca663c90e973df92f5843fba8a9575c153ae59575a",
                    "kernel/preinit/runner/nolibc/elf.h": "ed833317ab3ee4fd2edb81c25cc1f8ef38772c5822825dee8c89cef3aee8dc8f",
                    "kernel/preinit/runner/nolibc/errno.h": "e387b6e62a10aa0f359e6c1c2bb70f3ae0182503eb206898260dc8375de2b2e1",
                    "kernel/preinit/runner/nolibc/fcntl.h": "731377ef6d2b75a1f7d0c55099c1b9ddb06ebd9190596b826c2c480fa8187b7a",
                    "kernel/preinit/runner/nolibc/getopt.h": "1ef7dc359661f53a7e06d0fd18ad8b50ffd9f3fc2e27e9de5e8fc4250562dfea",
                    "kernel/preinit/runner/nolibc/limits.h": "308322624750392087665072d6d5734050a5214607d1fd5ec277d072dab644e0",
                    "kernel/preinit/runner/nolibc/math.h": "490220ce12a3d007fc4d4cdeff6e6174d0a1b05d44a3171622e79ee3886102ea",
                    "kernel/preinit/runner/nolibc/nolibc.h": "68dedfb840d091f96723c0a54478583f824fe001520fbb13180960c7b27e5331",
                    "kernel/preinit/runner/nolibc/poll.h": "5867eb76989a3de36d56b4bbe1e77e381cfd274eb363bba60c6908825bdce513",
                    "kernel/preinit/runner/nolibc/sched.h": "01df6ea7b19c7529bfdd55acce307434ad995baf3ef0fe2d593dfd0a122da62b",
                    "kernel/preinit/runner/nolibc/signal.h": "f7a111dc2a702a30ed508bb2ccac9c484a1f4c158c0b44a8d553e2e238aed7bb",
                    "kernel/preinit/runner/nolibc/stackprotector.h": "c7d502aa7f26630eba4227c0912097ac836f6bf46140b20964a706ae8001c7ee",
                    "kernel/preinit/runner/nolibc/std.h": "00307a39dca70ece7af198bd8f2a41bf240f3b2594212bdc3ee54707487aa210",
                    "kernel/preinit/runner/nolibc/stdarg.h": "167fab316f4257f8cdb9c797d7977bc4bc1480592c68517f4652c1076fa9ee71",
                    "kernel/preinit/runner/nolibc/stdbool.h": "9dcc141af1ac2a188152b9cddae1eea14ab96e848a813f30796499ec4827de4e",
                    "kernel/preinit/runner/nolibc/stddef.h": "053c7bcdb56d3b3866e0ed6c3e2eea4fb05e0e7050def2904346334b7c3d0b05",
                    "kernel/preinit/runner/nolibc/stdint.h": "2e18fd41bfd2126a5f4dbe512506ce14b542b592296b4790943c18cf39040329",
                    "kernel/preinit/runner/nolibc/stdio.h": "0d4f8d229dc9014a5118be6a5f15e6180c1b94a76f24629f21e6056a2d0dc3ec",
                    "kernel/preinit/runner/nolibc/stdlib.h": "2f43d0db65fd43686fea1a48fa63ed97645743adcbde69bd9e1b870bf08fe08c",
                    "kernel/preinit/runner/nolibc/string.h": "e3daf381c271a7875027c009f95d4737e811c1c74e273a9d1379713819e972c0",
                    "kernel/preinit/runner/nolibc/sys.h": "2ac45fbd61d1b27220e3732eb9ee4cfd4f8e7c6b8bdf67d7f6586a607902cd58",
                    "kernel/preinit/runner/nolibc/sys/auxv.h": "8e6c6d1dd383a9aadbba4ce747792e05e937f68aa15b6c22819cc8a0f9dd77fa",
                    "kernel/preinit/runner/nolibc/sys/ioctl.h": "166431fc2842cdff763bd16c72baed0a81a202d3dcc51b9173d5db2f5814c7b8",
                    "kernel/preinit/runner/nolibc/sys/mman.h": "be683db378e869b2ff0609151d1a5ec92be1833d5ba4cdc2f753d239335d67ec",
                    "kernel/preinit/runner/nolibc/sys/mount.h": "b93f9c67be159c9f3fd7456d2bd2fc91d229a015bf63d3c0b6bdd53c457a8199",
                    "kernel/preinit/runner/nolibc/sys/prctl.h": "5c511c60e2ebc72d3696e5b0cc83539d048d5d6c1469f5e06c061d75ab822e20",
                    "kernel/preinit/runner/nolibc/sys/random.h": "2599d786afd0f2b29784077d3c2715a35f6bb62791908c2a203a15f9c1cf091e",
                    "kernel/preinit/runner/nolibc/sys/reboot.h": "7fd274c8497f7f42666d6079f7328bca93e779bb535e7507a1309339d28a3fae",
                    "kernel/preinit/runner/nolibc/sys/resource.h": "6441d470b47441dedb27964aaff78f20fe8eb74a47a0fa06a100bf858752b70d",
                    "kernel/preinit/runner/nolibc/sys/stat.h": "d7c686243542f457c7c14703edb2e55785a67289f38324414118d1728db56311",
                    "kernel/preinit/runner/nolibc/sys/syscall.h": "1bb90b0187f7b95e266c30fce0472499bfdb0e25ec6ea6fae008d9e6cbd79267",
                    "kernel/preinit/runner/nolibc/sys/sysmacros.h": "b207102879cb8b161e26fb17c2bfe8582006348c1048e6fa399944819997a988",
                    "kernel/preinit/runner/nolibc/sys/time.h": "a329331bdc6eea631f2d2a61a8cf9a0a54ae3305d4aca2928cf3a20eee3a118d",
                    "kernel/preinit/runner/nolibc/sys/timerfd.h": "ac74ddd0508dfb334e1994276d9bbafbde1867e76929c6d6bc29e71e6116cbfe",
                    "kernel/preinit/runner/nolibc/sys/types.h": "b5d3eab52cb05c996f1b6c662c1bee9dfa2830ed144dba3c8df0e8284d259321",
                    "kernel/preinit/runner/nolibc/sys/utsname.h": "b9d43c3ca23c7c128a9be89b9b57748522cd8e50e6e00a118c61b9f233d9ebc0",
                    "kernel/preinit/runner/nolibc/sys/wait.h": "4f95e72f2755b5b15951428889c4cf18e8950797205b543e3e5ef2e9a8980907",
                    "kernel/preinit/runner/nolibc/time.h": "74e4a912fc5d79aaa830f3768f1ee0c48659678911b85722b89c516234d7df2e",
                    "kernel/preinit/runner/nolibc/types.h": "d4a9d93276195aae51c65da1ee6ddf403ecfe0828bdf5fdbfe8dc1c1d996671f",
                    "kernel/preinit/runner/nolibc/unistd.h": "d36553a8c3e0016c3eb0ed24c09942948c39ff521aa26a3247ff39d3420e69c5",
                    "kernel/preinit/runner/runner.c": "55559b209b6ba840b735d5f7a7dad341c8d0b6d888ab15777311de090a4592ce",
                    "kernel/runtime/ksud.h": "c9991da7e3c482d564254fc246a0f7cb8cc60536e91793b364cf885535764427",
                    "kernel/runtime/ksud_boot.h": "fcca35b39def78c0f386320cd3c05ae297c5bb7303a3cd523d780abdf3536e39",
                    "kernel/runtime/ksud_integration.c": "db4cb4beff6b0dc3b10d5d08760e45eecee32e88ff459d85df531c4cf0591ef6",
                    "kernel/selinux/inode.c": "aef8e935b89222f7d2ebb71b830c56d658a08f423c06a1e0a11b37b6163e890f",
                    "kernel/selinux/rules.c": "d599f97877dcff4a59201ca32dd9f765f734823d043b9569504f6eb66397b2e5",
                    "kernel/selinux/selinux.c": "7bc8b69fa235f1a199c0940bbf18761c30b7ff388d23ae6a1c4db0ed32957678",
                    "kernel/selinux/selinux.h": "1aff9acf8e3cda760a086ea2f054e963825652403abf97c0711997385d3bbca2",
                    "kernel/selinux/selinux_defs.h": "4d167aa3f2d8f8f78e3ffe9f0f21b536685403c998a286239e8204914136cb66",
                    "kernel/selinux/sepolicy.h": "b3ce9d15a8e79804f294e0c1104325b28bf33c732f331b47fdcd5485a3570472",
                    "kernel/sulog/event.h": "afe01c64e6c9785d264002a1e27e14e8bdb788a6dc951ab7839eb962a1526993",
                    "kernel/sulog/fd.h": "27e263a9a4369f41b10af69e6854d1f633cc68c24abd3d47b7c772d7e6edd7f1",
                    "kernel/supercall/dispatch.c": "184d407c951fe8465816343a943f0990d15217fd54eac1c92f0306df80e2ac82",
                    "kernel/supercall/internal.h": "6c7f9a9576bc25facacb4fa44a81fc142fcc0c47c3845265b03526fea14f2718",
                    "kernel/supercall/supercall.h": "27ee3497a8fdbf117fe05aa56a764d84bcdea7bfc6a7dc68a3f4c8191f6ad9fa",
                    "kernel/tools/code_generation/preinit_runner/preinit_runner.mk": "3461eaa72bd7ca96933fae3797b7f6e828c127ea042118dbc43d902361dd5c65",
                    "kernel/tools/susfs_compat.mk": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e",
                    "uapi/app_profile.h": "dffad173122bb7bb183a61b5c24269e3cb36e3d4f22598cd34c0130945bed615",
                    "uapi/feature.h": "173db5f7255ea4d4718499c47136909211db18fffaf5a59ede2d8329c25dd109",
                    "uapi/ksu.h": "0fd450a02d80ffd0ee0ae0294e6e6a12135ae0b67e67778ff994df7b83eddc77",
                    "uapi/selinux.h": "4a881bdd7d849fc53ba93b50a5491930dc24dcb461e7b8ee7d15e540217b9e77",
                    "uapi/sulog.h": "a84726fb3e103f134b0900a0c41ece3d6ce72f89ba97ad2fc4365729f7c64a9c",
                    "uapi/supercall.h": "ca9b0db60a58ad8252d268f75b4283676e2fb95c5274d5b8f482ac74607e7d9d"
                }
            },
            "candidate_repository_commit": "bd08111c63e930455582f82823a980fc7eab6571",
            "family": "android12-5.10",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 843,
            "host_contract": {
                "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
                "host_clang_sha256": "b53890006355553d68159ddeafd47586f74d9bf8febee4132763fa0ec84e3b44",
                "host_clang_version": "clang version 23.1.4",
                "host_clangxx_sha256": "b53890006355553d68159ddeafd47586f74d9bf8febee4132763fa0ec84e3b44",
                "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
                "host_lld_sha256": "7f5f9486c8974579a464deaa8b805b1363ad1208d41fe26361f7e32981cdc568",
                "host_lld_version": "LLD 23.1.4 (compatible with GNU linkers)"
            },
            "kernelsu": {
                "commit": "516d3e87fbc986ccefdde2c2765f1700612441a9",
                "commit_count": 4557,
                "full_version": "v4.2.0-rc3-516d3e87",
                "implementation": "BakaSU",
                "manager": "BakaSU Manager",
                "repository": "https://github.com/Baka-SU/BakaSU.git",
                "tag": "v4.2.0-rc3",
                "tag_commit": "239e1e8871b8fcd51a6e5b3002e0ba522fdd99fb",
                "version": 35257,
                "version_offset": 30700,
                "wild_root_setup_commit": "eec08a4e4256b5eb7c5c4079018d83861011ed4f"
            },
            "nomount": {
                "commit": "04af0552bb29c7cee1b78c3eea69d7ed98b80bf2",
                "kernel_source_tree": "14fa5fe537ef9b4649b791e1c044d5cead16a13f",
                "module_artifact_name": "NoMount-v2.2.0-dev-04af055-635",
                "module_asset_path": "resources/nomount/NoMount-v2.2.0-dev-04af055-635.zip",
                "module_asset_sha256": "cfa5cdb1a401d8f4a723dbf5307af58804bc7f1b30529986dbc5cb296a62be8c",
                "module_asset_size": 488996,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/41366527394/NoMount-v2.2.0-dev-04af055-635.zip",
                "module_build": {
                    "artifact_digest": "sha256:cfa5cdb1a401d8f4a723dbf5307af58804bc7f1b30529986dbc5cb296a62be8c",
                    "artifact_id": 13107174584,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "04af0552bb29c7cee1b78c3eea69d7ed98b80bf2",
                    "run_id": 41366527394,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/41366527394",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.2.0 (635-04af055-dev)",
                    "versionCode": "635"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            },
            "root_implementation": "bakasu"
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
        "4e2d495abefe1392c278c061a1a9ade4f317b61456032f5e6ca26276e5c4e315": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "e76335cdc2cc4bd3c94c9cc7d96b101f54ccc59db99abb78738c7894f1c7eae5",
            "EXPECTED_NORMAL_IMAGE_SHA256": "0f3949eedbaf516d44010644c2486f1cdc4410f1f798bdd75d64f485e245fa81",
            "bakasu_source": {
                "kernel/Kbuild": {
                    "after_sha256": "d7fcfcac1b75a9b4e31b11ba562560af7c67969a6999c96907bd36310d16d4c9",
                    "before_sha256": "b3a3f70fa96935fef441dfef12abf9808195b7806b88f911980226f65a095e60"
                },
                "kernel/tools/susfs_compat.mk": {
                    "after_sha256": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e",
                    "before_sha256": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e"
                },
                "upstream_source_modes": {
                    "kernel/Kbuild": "100644",
                    "kernel/Kconfig": "100644",
                    "kernel/compat/apatch_conflict.h": "100644",
                    "kernel/compat/kernel_compat.h": "100644",
                    "kernel/core/init.c": "100644",
                    "kernel/feature/adb_root.h": "100644",
                    "kernel/feature/dynamic_manager.h": "100644",
                    "kernel/feature/kernel_umount.h": "100644",
                    "kernel/feature/module_blacklist.h": "100644",
                    "kernel/feature/selinux_hide.c": "100644",
                    "kernel/feature/selinux_hide.h": "100644",
                    "kernel/feature/shell_su_adb_only.h": "100644",
                    "kernel/feature/sucompat.h": "100644",
                    "kernel/feature/sulog.h": "100644",
                    "kernel/hook/lsm_hook_magic.h": "100644",
                    "kernel/hook/lsm_hooks.h": "100644",
                    "kernel/hook/patch_memory.h": "100644",
                    "kernel/hook/setuid_hook.h": "100644",
                    "kernel/hook/syscall_event_bridge.h": "100644",
                    "kernel/hook/syscall_hook.h": "100644",
                    "kernel/hook/syscall_hook_manager.h": "100644",
                    "kernel/hook/tp_marker.h": "100644",
                    "kernel/include/arch.h": "100644",
                    "kernel/include/klog.h": "100644",
                    "kernel/include/ksu.h": "100644",
                    "kernel/include/uapi": "120000",
                    "kernel/infra/btf_parser.c": "100644",
                    "kernel/infra/btf_parser.h": "100644",
                    "kernel/infra/file_wrapper.c": "100644",
                    "kernel/infra/file_wrapper.h": "100644",
                    "kernel/infra/symbol_resolver.h": "100644",
                    "kernel/manager/apk_sign.h": "100644",
                    "kernel/manager/manager_identity.h": "100644",
                    "kernel/manager/manager_observer.h": "100644",
                    "kernel/manager/manager_sign.h": "100644",
                    "kernel/manager/throne_tracker.c": "100644",
                    "kernel/manager/throne_tracker.h": "100644",
                    "kernel/policy/allowlist.h": "100644",
                    "kernel/policy/app_profile.h": "100644",
                    "kernel/policy/feature.h": "100644",
                    "kernel/preinit/blob.S": "100644",
                    "kernel/preinit/preinit.c": "100644",
                    "kernel/preinit/preinit.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-arm.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-arm64.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-riscv.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-x86.h": "100644",
                    "kernel/preinit/runner/nolibc/arch.h": "100644",
                    "kernel/preinit/runner/nolibc/compiler.h": "100644",
                    "kernel/preinit/runner/nolibc/crt.h": "100644",
                    "kernel/preinit/runner/nolibc/ctype.h": "100644",
                    "kernel/preinit/runner/nolibc/dirent.h": "100644",
                    "kernel/preinit/runner/nolibc/elf.h": "100644",
                    "kernel/preinit/runner/nolibc/errno.h": "100644",
                    "kernel/preinit/runner/nolibc/fcntl.h": "100644",
                    "kernel/preinit/runner/nolibc/getopt.h": "100644",
                    "kernel/preinit/runner/nolibc/limits.h": "100644",
                    "kernel/preinit/runner/nolibc/math.h": "100644",
                    "kernel/preinit/runner/nolibc/nolibc.h": "100644",
                    "kernel/preinit/runner/nolibc/poll.h": "100644",
                    "kernel/preinit/runner/nolibc/sched.h": "100644",
                    "kernel/preinit/runner/nolibc/signal.h": "100644",
                    "kernel/preinit/runner/nolibc/stackprotector.h": "100644",
                    "kernel/preinit/runner/nolibc/std.h": "100644",
                    "kernel/preinit/runner/nolibc/stdarg.h": "100644",
                    "kernel/preinit/runner/nolibc/stdbool.h": "100644",
                    "kernel/preinit/runner/nolibc/stddef.h": "100644",
                    "kernel/preinit/runner/nolibc/stdint.h": "100644",
                    "kernel/preinit/runner/nolibc/stdio.h": "100644",
                    "kernel/preinit/runner/nolibc/stdlib.h": "100644",
                    "kernel/preinit/runner/nolibc/string.h": "100644",
                    "kernel/preinit/runner/nolibc/sys.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/auxv.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/ioctl.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/mman.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/mount.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/prctl.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/random.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/reboot.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/resource.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/stat.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/syscall.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/sysmacros.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/time.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/timerfd.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/types.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/utsname.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/wait.h": "100644",
                    "kernel/preinit/runner/nolibc/time.h": "100644",
                    "kernel/preinit/runner/nolibc/types.h": "100644",
                    "kernel/preinit/runner/nolibc/unistd.h": "100644",
                    "kernel/preinit/runner/runner.c": "100644",
                    "kernel/runtime/ksud.h": "100644",
                    "kernel/runtime/ksud_boot.h": "100644",
                    "kernel/runtime/ksud_integration.c": "100644",
                    "kernel/selinux/inode.c": "100644",
                    "kernel/selinux/rules.c": "100644",
                    "kernel/selinux/selinux.c": "100644",
                    "kernel/selinux/selinux.h": "100644",
                    "kernel/selinux/selinux_defs.h": "100644",
                    "kernel/selinux/sepolicy.h": "100644",
                    "kernel/sulog/event.h": "100644",
                    "kernel/sulog/fd.h": "100644",
                    "kernel/supercall/dispatch.c": "100644",
                    "kernel/supercall/internal.h": "100644",
                    "kernel/supercall/supercall.h": "100644",
                    "kernel/tools/code_generation/preinit_runner/preinit_runner.mk": "100644",
                    "kernel/tools/susfs_compat.mk": "100644",
                    "uapi/app_profile.h": "100644",
                    "uapi/feature.h": "100644",
                    "uapi/ksu.h": "100644",
                    "uapi/selinux.h": "100644",
                    "uapi/sulog.h": "100644",
                    "uapi/supercall.h": "100644"
                },
                "upstream_source_sha256": {
                    "kernel/Kbuild": "b3a3f70fa96935fef441dfef12abf9808195b7806b88f911980226f65a095e60",
                    "kernel/Kconfig": "2f10a71bc72dbb082fb9beaaaa59a292c5875b0c18f0f914d5489030a77f342d",
                    "kernel/compat/apatch_conflict.h": "9143625b9c820dca71114677b7ac20a92dd728cca12c844be53b7981931a5c2b",
                    "kernel/compat/kernel_compat.h": "2ac7d86964e5ae1471b515d5ed70211b6b6dc5c7102f8ba507a4c157da5e61de",
                    "kernel/core/init.c": "19b0202f82efcb66542e2e45897931521364382494380a4f78cee4b0c0529f88",
                    "kernel/feature/adb_root.h": "5f52b45eb53e6d554239291981e084d16fa2e80e2c656cd9456e76e4791f968e",
                    "kernel/feature/dynamic_manager.h": "d4380130fce7f201f1e831941d249ab93edafc22575904628c0f2417ed20df1b",
                    "kernel/feature/kernel_umount.h": "5ec6c536d1dadbd84be5e735425547bc792d9f0b0b43adc4b8eca1f5266b0993",
                    "kernel/feature/module_blacklist.h": "746dabd2ee63c5cf924defc0d5d86196f5e9d727480e6abecdc046dc207fed0e",
                    "kernel/feature/selinux_hide.c": "802cb44b9e2d59ca4de2517ceeb290fdcca050fec599b8e3f7eee52f193e50e7",
                    "kernel/feature/selinux_hide.h": "a2342ccd4a26f5d76608759461b7a9fc7b8e99c6abba4027a548fc044bc3fb33",
                    "kernel/feature/shell_su_adb_only.h": "5fef4f8cc23d6338991ab30e442136c3b8eb0ad07fc479faecfff8b28f4e4652",
                    "kernel/feature/sucompat.h": "e18cda16748775dc9a3d53710fe2601a20c3a81c207114f127ad84eb61539473",
                    "kernel/feature/sulog.h": "753991b56d0b4c431cfc33a8deea683fa57b6f05ee13c8d66028a921e69eb046",
                    "kernel/hook/lsm_hook_magic.h": "693dec72aaaa81400693f69f5ada53c01542166835188f2609eab9a8a2278ef4",
                    "kernel/hook/lsm_hooks.h": "907da32b82f30a0af30665aa7dd06e3dcdec9cab43249384a61ce4ba792acf75",
                    "kernel/hook/patch_memory.h": "a50dfa8768c89d1f31f0b1133f44b4386c4765e75b64fc96d390fd9eeef947fc",
                    "kernel/hook/setuid_hook.h": "12b482823dc03e1fe3deba94f409078c8ec40ef23cb1a8e7e1eb208072663f5c",
                    "kernel/hook/syscall_event_bridge.h": "252afbb7af93659d4494732d88be5ff59d0d9f4aa5fd6c2f4b3ad99d9906d3fe",
                    "kernel/hook/syscall_hook.h": "6d279f14d2a14a82f252a30d0d6701bffa22642ee371c4a1a6714d259b293e14",
                    "kernel/hook/syscall_hook_manager.h": "1278d2aa40e3640682560a2a9502782462d6cc0b5f4908fe090fbbfa231a2c91",
                    "kernel/hook/tp_marker.h": "af7de3d73905ce31bb3ccbc7d354496991ff98af8e643a03ff21f6df122fcceb",
                    "kernel/include/arch.h": "84cd3804faab495620913616236e20c2ffc8f7ad4ca591fd0383d835cf7194b9",
                    "kernel/include/klog.h": "880615619bc43207bf5f6227a8317ce2b6925f298a4e4816f1889596e3c98cdb",
                    "kernel/include/ksu.h": "94a3745ba0d155400666035c54e587e3dfb49cf8956695a6600ec390db745bea",
                    "kernel/include/uapi": "3056129f5da5ffe0db7ca7a0fab29c199575727e55bb5bafc884f510af398de4",
                    "kernel/infra/btf_parser.c": "cc81049786568bd9adad4b8428d4f13165433e277a555863e4c837efaff5cac2",
                    "kernel/infra/btf_parser.h": "56efa2dce3f33d650745ec172927f6b2275a5b0085283a80227d9e66be10d3b5",
                    "kernel/infra/file_wrapper.c": "81dfdf4ff567d3ba6127846ab2519f7d65cbaa0f1ea2fac8ddd70d99e9759426",
                    "kernel/infra/file_wrapper.h": "58b15b29daba43699a82fc2f42fcdf927f9cdcd01cf079f7f3f9ce67b2dd89c9",
                    "kernel/infra/symbol_resolver.h": "8e25a7c0f42e7d4d52302327fb33a458816b0e000b319610bc36be366f10d6f3",
                    "kernel/manager/apk_sign.h": "52ae73d04abc842e2277c3d7360cb325220569c1f888d09837ea5427ff34771f",
                    "kernel/manager/manager_identity.h": "371fef1e9a91bb269090a28f4dcc4c182c9eb2f696ce9c1380c61210ab1af358",
                    "kernel/manager/manager_observer.h": "511ed234c8336dc33a23aa59cbebacaacfcffbb6ef1e005167e95df0801b6714",
                    "kernel/manager/manager_sign.h": "f387367c04f8c2bfcb7bd7bb46316dd1e802e92c87e20b5d2590256f564397ea",
                    "kernel/manager/throne_tracker.c": "ccb8e63b10e145d894d83bfcae937bde5b605717991d58c61ac59329776a0dbb",
                    "kernel/manager/throne_tracker.h": "9ada871b770067b94753712a69c65123954ac23f83a583c85713d518b4ec40b0",
                    "kernel/policy/allowlist.h": "3d7ec32595e7116bbfbf357588053152ab0af657329cf77db73428c55968c1e7",
                    "kernel/policy/app_profile.h": "7474eb42ba4b42578630df3409a569f5cd6c687bc507a7c49af5913e37545a71",
                    "kernel/policy/feature.h": "2f004ac54aca75e79d3a58c247e5115e31eb3cfb48b07cb38f73135fbee73a5e",
                    "kernel/preinit/blob.S": "5d6728571f07ebbc60f6ab82f54d59a6c0833229fe21e7f827f7fbfca0dea23c",
                    "kernel/preinit/preinit.c": "cbc553aeb19bf59307c1130dae66d70546974eba4f01e85fec8e4cc21a2c230b",
                    "kernel/preinit/preinit.h": "2bbf8086b664038278ef4e1d2ee1c352792e602935e38879eda204133bbd4c5d",
                    "kernel/preinit/runner/nolibc/arch-arm.h": "88f7ad3eac3718af1a4474d6a9b715f8d7c04387065a030bef624f3d6e0ebbee",
                    "kernel/preinit/runner/nolibc/arch-arm64.h": "3da03594c317ca8424f404b07dfe79846b2ef176b51609f3adc7c02b805541cc",
                    "kernel/preinit/runner/nolibc/arch-riscv.h": "5771580f06a2824e0ba1bd0339e3edcfaf123b1099d99b498308e450c2619321",
                    "kernel/preinit/runner/nolibc/arch-x86.h": "dff3728a7975b40f07ed1ce581b7e80156a20ab4ecd1ce23eb74f838481319f7",
                    "kernel/preinit/runner/nolibc/arch.h": "75506ea664a78d978b23a236bd30422b3a1292b4bd849b368846050152db1613",
                    "kernel/preinit/runner/nolibc/compiler.h": "6d5815e9d5e1cac17a1701546b2971dca14f44277d53995202e61fe78c8fd108",
                    "kernel/preinit/runner/nolibc/crt.h": "d55e7a6c9ddb17ab23420757187d271660b7a998b90cc451c8cd6f44d8e30481",
                    "kernel/preinit/runner/nolibc/ctype.h": "d47103ed42d636e71b6a29bf130388132c96630986b8bd85c0b6de3b17ac3391",
                    "kernel/preinit/runner/nolibc/dirent.h": "0819a5d125c3cd57a96427ca663c90e973df92f5843fba8a9575c153ae59575a",
                    "kernel/preinit/runner/nolibc/elf.h": "ed833317ab3ee4fd2edb81c25cc1f8ef38772c5822825dee8c89cef3aee8dc8f",
                    "kernel/preinit/runner/nolibc/errno.h": "e387b6e62a10aa0f359e6c1c2bb70f3ae0182503eb206898260dc8375de2b2e1",
                    "kernel/preinit/runner/nolibc/fcntl.h": "731377ef6d2b75a1f7d0c55099c1b9ddb06ebd9190596b826c2c480fa8187b7a",
                    "kernel/preinit/runner/nolibc/getopt.h": "1ef7dc359661f53a7e06d0fd18ad8b50ffd9f3fc2e27e9de5e8fc4250562dfea",
                    "kernel/preinit/runner/nolibc/limits.h": "308322624750392087665072d6d5734050a5214607d1fd5ec277d072dab644e0",
                    "kernel/preinit/runner/nolibc/math.h": "490220ce12a3d007fc4d4cdeff6e6174d0a1b05d44a3171622e79ee3886102ea",
                    "kernel/preinit/runner/nolibc/nolibc.h": "68dedfb840d091f96723c0a54478583f824fe001520fbb13180960c7b27e5331",
                    "kernel/preinit/runner/nolibc/poll.h": "5867eb76989a3de36d56b4bbe1e77e381cfd274eb363bba60c6908825bdce513",
                    "kernel/preinit/runner/nolibc/sched.h": "01df6ea7b19c7529bfdd55acce307434ad995baf3ef0fe2d593dfd0a122da62b",
                    "kernel/preinit/runner/nolibc/signal.h": "f7a111dc2a702a30ed508bb2ccac9c484a1f4c158c0b44a8d553e2e238aed7bb",
                    "kernel/preinit/runner/nolibc/stackprotector.h": "c7d502aa7f26630eba4227c0912097ac836f6bf46140b20964a706ae8001c7ee",
                    "kernel/preinit/runner/nolibc/std.h": "00307a39dca70ece7af198bd8f2a41bf240f3b2594212bdc3ee54707487aa210",
                    "kernel/preinit/runner/nolibc/stdarg.h": "167fab316f4257f8cdb9c797d7977bc4bc1480592c68517f4652c1076fa9ee71",
                    "kernel/preinit/runner/nolibc/stdbool.h": "9dcc141af1ac2a188152b9cddae1eea14ab96e848a813f30796499ec4827de4e",
                    "kernel/preinit/runner/nolibc/stddef.h": "053c7bcdb56d3b3866e0ed6c3e2eea4fb05e0e7050def2904346334b7c3d0b05",
                    "kernel/preinit/runner/nolibc/stdint.h": "2e18fd41bfd2126a5f4dbe512506ce14b542b592296b4790943c18cf39040329",
                    "kernel/preinit/runner/nolibc/stdio.h": "0d4f8d229dc9014a5118be6a5f15e6180c1b94a76f24629f21e6056a2d0dc3ec",
                    "kernel/preinit/runner/nolibc/stdlib.h": "2f43d0db65fd43686fea1a48fa63ed97645743adcbde69bd9e1b870bf08fe08c",
                    "kernel/preinit/runner/nolibc/string.h": "e3daf381c271a7875027c009f95d4737e811c1c74e273a9d1379713819e972c0",
                    "kernel/preinit/runner/nolibc/sys.h": "2ac45fbd61d1b27220e3732eb9ee4cfd4f8e7c6b8bdf67d7f6586a607902cd58",
                    "kernel/preinit/runner/nolibc/sys/auxv.h": "8e6c6d1dd383a9aadbba4ce747792e05e937f68aa15b6c22819cc8a0f9dd77fa",
                    "kernel/preinit/runner/nolibc/sys/ioctl.h": "166431fc2842cdff763bd16c72baed0a81a202d3dcc51b9173d5db2f5814c7b8",
                    "kernel/preinit/runner/nolibc/sys/mman.h": "be683db378e869b2ff0609151d1a5ec92be1833d5ba4cdc2f753d239335d67ec",
                    "kernel/preinit/runner/nolibc/sys/mount.h": "b93f9c67be159c9f3fd7456d2bd2fc91d229a015bf63d3c0b6bdd53c457a8199",
                    "kernel/preinit/runner/nolibc/sys/prctl.h": "5c511c60e2ebc72d3696e5b0cc83539d048d5d6c1469f5e06c061d75ab822e20",
                    "kernel/preinit/runner/nolibc/sys/random.h": "2599d786afd0f2b29784077d3c2715a35f6bb62791908c2a203a15f9c1cf091e",
                    "kernel/preinit/runner/nolibc/sys/reboot.h": "7fd274c8497f7f42666d6079f7328bca93e779bb535e7507a1309339d28a3fae",
                    "kernel/preinit/runner/nolibc/sys/resource.h": "6441d470b47441dedb27964aaff78f20fe8eb74a47a0fa06a100bf858752b70d",
                    "kernel/preinit/runner/nolibc/sys/stat.h": "d7c686243542f457c7c14703edb2e55785a67289f38324414118d1728db56311",
                    "kernel/preinit/runner/nolibc/sys/syscall.h": "1bb90b0187f7b95e266c30fce0472499bfdb0e25ec6ea6fae008d9e6cbd79267",
                    "kernel/preinit/runner/nolibc/sys/sysmacros.h": "b207102879cb8b161e26fb17c2bfe8582006348c1048e6fa399944819997a988",
                    "kernel/preinit/runner/nolibc/sys/time.h": "a329331bdc6eea631f2d2a61a8cf9a0a54ae3305d4aca2928cf3a20eee3a118d",
                    "kernel/preinit/runner/nolibc/sys/timerfd.h": "ac74ddd0508dfb334e1994276d9bbafbde1867e76929c6d6bc29e71e6116cbfe",
                    "kernel/preinit/runner/nolibc/sys/types.h": "b5d3eab52cb05c996f1b6c662c1bee9dfa2830ed144dba3c8df0e8284d259321",
                    "kernel/preinit/runner/nolibc/sys/utsname.h": "b9d43c3ca23c7c128a9be89b9b57748522cd8e50e6e00a118c61b9f233d9ebc0",
                    "kernel/preinit/runner/nolibc/sys/wait.h": "4f95e72f2755b5b15951428889c4cf18e8950797205b543e3e5ef2e9a8980907",
                    "kernel/preinit/runner/nolibc/time.h": "74e4a912fc5d79aaa830f3768f1ee0c48659678911b85722b89c516234d7df2e",
                    "kernel/preinit/runner/nolibc/types.h": "d4a9d93276195aae51c65da1ee6ddf403ecfe0828bdf5fdbfe8dc1c1d996671f",
                    "kernel/preinit/runner/nolibc/unistd.h": "d36553a8c3e0016c3eb0ed24c09942948c39ff521aa26a3247ff39d3420e69c5",
                    "kernel/preinit/runner/runner.c": "55559b209b6ba840b735d5f7a7dad341c8d0b6d888ab15777311de090a4592ce",
                    "kernel/runtime/ksud.h": "c9991da7e3c482d564254fc246a0f7cb8cc60536e91793b364cf885535764427",
                    "kernel/runtime/ksud_boot.h": "fcca35b39def78c0f386320cd3c05ae297c5bb7303a3cd523d780abdf3536e39",
                    "kernel/runtime/ksud_integration.c": "db4cb4beff6b0dc3b10d5d08760e45eecee32e88ff459d85df531c4cf0591ef6",
                    "kernel/selinux/inode.c": "aef8e935b89222f7d2ebb71b830c56d658a08f423c06a1e0a11b37b6163e890f",
                    "kernel/selinux/rules.c": "d599f97877dcff4a59201ca32dd9f765f734823d043b9569504f6eb66397b2e5",
                    "kernel/selinux/selinux.c": "7bc8b69fa235f1a199c0940bbf18761c30b7ff388d23ae6a1c4db0ed32957678",
                    "kernel/selinux/selinux.h": "1aff9acf8e3cda760a086ea2f054e963825652403abf97c0711997385d3bbca2",
                    "kernel/selinux/selinux_defs.h": "4d167aa3f2d8f8f78e3ffe9f0f21b536685403c998a286239e8204914136cb66",
                    "kernel/selinux/sepolicy.h": "b3ce9d15a8e79804f294e0c1104325b28bf33c732f331b47fdcd5485a3570472",
                    "kernel/sulog/event.h": "afe01c64e6c9785d264002a1e27e14e8bdb788a6dc951ab7839eb962a1526993",
                    "kernel/sulog/fd.h": "27e263a9a4369f41b10af69e6854d1f633cc68c24abd3d47b7c772d7e6edd7f1",
                    "kernel/supercall/dispatch.c": "184d407c951fe8465816343a943f0990d15217fd54eac1c92f0306df80e2ac82",
                    "kernel/supercall/internal.h": "6c7f9a9576bc25facacb4fa44a81fc142fcc0c47c3845265b03526fea14f2718",
                    "kernel/supercall/supercall.h": "27ee3497a8fdbf117fe05aa56a764d84bcdea7bfc6a7dc68a3f4c8191f6ad9fa",
                    "kernel/tools/code_generation/preinit_runner/preinit_runner.mk": "3461eaa72bd7ca96933fae3797b7f6e828c127ea042118dbc43d902361dd5c65",
                    "kernel/tools/susfs_compat.mk": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e",
                    "uapi/app_profile.h": "dffad173122bb7bb183a61b5c24269e3cb36e3d4f22598cd34c0130945bed615",
                    "uapi/feature.h": "173db5f7255ea4d4718499c47136909211db18fffaf5a59ede2d8329c25dd109",
                    "uapi/ksu.h": "0fd450a02d80ffd0ee0ae0294e6e6a12135ae0b67e67778ff994df7b83eddc77",
                    "uapi/selinux.h": "4a881bdd7d849fc53ba93b50a5491930dc24dcb461e7b8ee7d15e540217b9e77",
                    "uapi/sulog.h": "a84726fb3e103f134b0900a0c41ece3d6ce72f89ba97ad2fc4365729f7c64a9c",
                    "uapi/supercall.h": "ca9b0db60a58ad8252d268f75b4283676e2fb95c5274d5b8f482ac74607e7d9d"
                }
            },
            "candidate_repository_commit": "3ad3ca508561ab0c7bdf87a4525ccb1c9adc5e96",
            "family": "android12-5.10",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 849,
            "host_contract": {
                "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
                "host_clang_sha256": "b53890006355553d68159ddeafd47586f74d9bf8febee4132763fa0ec84e3b44",
                "host_clang_version": "clang version 23.1.4",
                "host_clangxx_sha256": "b53890006355553d68159ddeafd47586f74d9bf8febee4132763fa0ec84e3b44",
                "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
                "host_lld_sha256": "7f5f9486c8974579a464deaa8b805b1363ad1208d41fe26361f7e32981cdc568",
                "host_lld_version": "LLD 23.1.4 (compatible with GNU linkers)"
            },
            "kernelsu": {
                "commit": "516d3e87fbc986ccefdde2c2765f1700612441a9",
                "commit_count": 4557,
                "full_version": "v4.2.0-rc3-516d3e87",
                "implementation": "BakaSU",
                "manager": "BakaSU Manager",
                "repository": "https://github.com/Baka-SU/BakaSU.git",
                "tag": "v4.2.0-rc3",
                "tag_commit": "239e1e8871b8fcd51a6e5b3002e0ba522fdd99fb",
                "version": 35257,
                "version_offset": 30700,
                "wild_root_setup_commit": "eec08a4e4256b5eb7c5c4079018d83861011ed4f"
            },
            "nomount": {
                "commit": "ab8c05775122e1363e6cd7809f9ac8375da5092c",
                "kernel_source_tree": "49d57aa94105e74102686892b1c27950c2d0a2ca",
                "module_artifact_name": "NoMount-v2.2.0-dev-ab8c057-640",
                "module_asset_path": "resources/nomount/NoMount-v2.2.0-dev-ab8c057-640.zip",
                "module_asset_sha256": "4f45b9dafc3fdd53741aa1c0b04428225153c92c0fad75bb184c79171d708c71",
                "module_asset_size": 491972,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/41786594965/NoMount-v2.2.0-dev-ab8c057-640.zip",
                "module_build": {
                    "artifact_digest": "sha256:4f45b9dafc3fdd53741aa1c0b04428225153c92c0fad75bb184c79171d708c71",
                    "artifact_id": 13300824828,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "ab8c05775122e1363e6cd7809f9ac8375da5092c",
                    "run_id": 41786594965,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/41786594965",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.2.0 (640-ab8c057-dev)",
                    "versionCode": "640"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            },
            "root_implementation": "bakasu"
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
        "6fb08839f7b8104e7c12bcad5fca840c3f74052d5c9d4a8bb41d4a766880af88": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "72f33241c9794ff73e37f9d6064c8b0dc9585b46fcf135eef0bf9a48d3a610f3",
            "EXPECTED_NORMAL_IMAGE_SHA256": "e5b13cd64ed9773a5c23632681a051710530363ef7de25129d11697075d12f6e",
            "bakasu_source": {
                "kernel/Kbuild": {
                    "after_sha256": "b03b96ea191e6dbaa63e08bc8459387a4c48a321a3b37cddefd677562b995638",
                    "before_sha256": "0e6c7668100c2b9976f9e8624771383acbb6d4246b10dea630dd80a5ddd087d9"
                },
                "kernel/tools/susfs_compat.mk": {
                    "after_sha256": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e",
                    "before_sha256": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e"
                }
            },
            "candidate_repository_commit": "f9ab72ee12b58eba83af0d5d2213607d5d902a25",
            "family": "android12-5.10",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 840,
            "host_contract": {
                "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
                "host_clang_sha256": "b53890006355553d68159ddeafd47586f74d9bf8febee4132763fa0ec84e3b44",
                "host_clang_version": "clang version 23.1.4",
                "host_clangxx_sha256": "b53890006355553d68159ddeafd47586f74d9bf8febee4132763fa0ec84e3b44",
                "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
                "host_lld_sha256": "7f5f9486c8974579a464deaa8b805b1363ad1208d41fe26361f7e32981cdc568",
                "host_lld_version": "LLD 23.1.4 (compatible with GNU linkers)"
            },
            "kernelsu": {
                "commit": "516d3e87fbc986ccefdde2c2765f1700612441a9",
                "commit_count": 4552,
                "full_version": "v4.2.0-rc3-d5e9e025",
                "implementation": "BakaSU",
                "manager": "BakaSU Manager",
                "repository": "https://github.com/Baka-SU/BakaSU.git",
                "tag": "v4.2.0-rc3",
                "tag_commit": "239e1e8871b8fcd51a6e5b3002e0ba522fdd99fb",
                "version": 35252,
                "version_offset": 30700,
                "wild_root_setup_commit": "eec08a4e4256b5eb7c5c4079018d83861011ed4f"
            },
            "nomount": {
                "commit": "9c69668eefdc524c6155f7925cc7649200c6d737",
                "kernel_source_tree": "96989daf93f506d20c7fc750dc34f22e56744a8d",
                "module_artifact_name": "NoMount-v2.2.0-dev-9c69668-611",
                "module_asset_path": "resources/nomount/NoMount-v2.2.0-dev-9c69668-611.zip",
                "module_asset_sha256": "0593991586a55933e6f8648b6d324cc627fd316bde53d089fd63729cece72be2",
                "module_asset_size": 468105,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/40633198461/NoMount-v2.2.0-dev-9c69668-611.zip",
                "module_build": {
                    "artifact_digest": "sha256:0593991586a55933e6f8648b6d324cc627fd316bde53d089fd63729cece72be2",
                    "artifact_id": 12791763947,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "9c69668eefdc524c6155f7925cc7649200c6d737",
                    "run_id": 40633198461,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/40633198461",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.2.0 (611-9c69668-dev)",
                    "versionCode": "611"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            },
            "root_implementation": "bakasu"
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
        "7ca95776b3597de6842ed237ebfdb6695cc593b1f3a2f677fda10dd9ee684c09": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "e1b2fb6382ab2ef7fdf21eaa342c66e40815c14c27479cf33da950e74eedc4a9",
            "EXPECTED_NORMAL_IMAGE_SHA256": "eb8595fca45c128e02799a5e73bc3d0f7785f732e7669e441b37d4ca720310a4",
            "bakasu_source": {
                "kernel/Kbuild": {
                    "after_sha256": "536af399e22eafac2ba788a798eeacce4fb26ed7cdca01bc2951144e91f24c23",
                    "before_sha256": "fd8b74ba56e63b9295f85794c254495b2cd99873a614c8542b27db94f0826b79"
                },
                "kernel/tools/susfs_compat.mk": {
                    "after_sha256": "bd6dcc6cae597e893457d02fe85e868dec88a8d4f3dd573cff1e5c168b3d90b0",
                    "before_sha256": "25eb93fe03d155f5cb19f1de8a4e291d88f0016ff0f7e53b558f63fae1a9e2a7"
                }
            },
            "candidate_repository_commit": "9092fcb26e305daf5635baf31972eaf1262333c9",
            "family": "android12-5.10",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 824,
            "host_contract": {
                "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
                "host_clang_sha256": "b9eda0461a8f6516702a52ff84e866aa4a5e8ddf4dd87ddb3591fd65d9a98882",
                "host_clang_version": "clang version 23.1.3",
                "host_clangxx_sha256": "b9eda0461a8f6516702a52ff84e866aa4a5e8ddf4dd87ddb3591fd65d9a98882",
                "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
                "host_lld_sha256": "dc2832e840e8f419c9b977c933d098e96ac69cb176865569601a2cf89a04600e",
                "host_lld_version": "LLD 23.1.3 (compatible with GNU linkers)"
            },
            "kernelsu": {
                "commit": "516d3e87fbc986ccefdde2c2765f1700612441a9",
                "commit_count": 4535,
                "full_version": "v4.2.0-rc3-7c383cfe",
                "implementation": "BakaSU",
                "manager": "BakaSU Manager",
                "repository": "https://github.com/Baka-SU/BakaSU.git",
                "tag": "v4.2.0-rc3",
                "tag_commit": "239e1e8871b8fcd51a6e5b3002e0ba522fdd99fb",
                "version": 35235,
                "version_offset": 30700,
                "wild_root_setup_commit": "eec08a4e4256b5eb7c5c4079018d83861011ed4f"
            },
            "nomount": {
                "commit": "e5fe8a7f7de1ab209ad5164c2917be0a0bd3b549",
                "kernel_source_tree": "1b007e35cc3e0d1edb3387272c6a8d7e0cd24607",
                "module_artifact_name": "NoMount-v2.1.1-dev-e5fe8a7-583",
                "module_asset_path": "resources/nomount/NoMount-v2.1.1-dev-e5fe8a7-583.zip",
                "module_asset_sha256": "cead3ffb0342375e85ac5f15e7fe81876805d6cb94f35a4484763afcf1afdf3e",
                "module_asset_size": 446065,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/39281923443/NoMount-v2.1.1-dev-e5fe8a7-583.zip",
                "module_build": {
                    "artifact_digest": "sha256:cead3ffb0342375e85ac5f15e7fe81876805d6cb94f35a4484763afcf1afdf3e",
                    "artifact_id": 12199839733,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "e5fe8a7f7de1ab209ad5164c2917be0a0bd3b549",
                    "run_id": 39281923443,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/39281923443",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.1.1 (583-e5fe8a7-dev)",
                    "versionCode": "583"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            },
            "root_implementation": "bakasu"
        },
        "9c12df1a9443729292231f3575e2e83d9d8f89b80bbf490fb2407f4c659b0410": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "e1b2fb6382ab2ef7fdf21eaa342c66e40815c14c27479cf33da950e74eedc4a9",
            "EXPECTED_NORMAL_IMAGE_SHA256": "619de262c36e6dce0beb3107caa540eb67eb5128bab2ee2f0b4bfe2880e7dfed",
            "bakasu_source": {
                "kernel/Kbuild": {
                    "after_sha256": "479d2bf17dcd7f802a00e79d051a9a60c8a13aecde33448019a67ce8cf3fc5c9",
                    "before_sha256": "6822b3a77638f4be62a76dc9a7b29f5996d51150738faf8991889cdf4149c7f5"
                },
                "kernel/tools/susfs_compat.mk": {
                    "after_sha256": "bd6dcc6cae597e893457d02fe85e868dec88a8d4f3dd573cff1e5c168b3d90b0",
                    "before_sha256": "25eb93fe03d155f5cb19f1de8a4e291d88f0016ff0f7e53b558f63fae1a9e2a7"
                }
            },
            "candidate_repository_commit": "7ee0314544c7516db788cfbc7798d27967323add",
            "family": "android12-5.10",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 807,
            "host_contract": {
                "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
                "host_clang_sha256": "b9eda0461a8f6516702a52ff84e866aa4a5e8ddf4dd87ddb3591fd65d9a98882",
                "host_clang_version": "clang version 23.1.3",
                "host_clangxx_sha256": "b9eda0461a8f6516702a52ff84e866aa4a5e8ddf4dd87ddb3591fd65d9a98882",
                "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
                "host_lld_sha256": "dc2832e840e8f419c9b977c933d098e96ac69cb176865569601a2cf89a04600e",
                "host_lld_version": "LLD 23.1.3 (compatible with GNU linkers)"
            },
            "kernelsu": {
                "commit": "516d3e87fbc986ccefdde2c2765f1700612441a9",
                "commit_count": 4524,
                "full_version": "v4.2.0-rc3-9097b1a1",
                "implementation": "BakaSU",
                "manager": "BakaSU Manager",
                "repository": "https://github.com/Baka-SU/BakaSU.git",
                "tag": "v4.2.0-rc3",
                "tag_commit": "239e1e8871b8fcd51a6e5b3002e0ba522fdd99fb",
                "version": 35224,
                "version_offset": 30700,
                "wild_root_setup_commit": "eec08a4e4256b5eb7c5c4079018d83861011ed4f"
            },
            "nomount": {
                "commit": "0b1c56456571ea9a2a7ca2a0d34ec0ca72fdefe3",
                "kernel_source_tree": "54035786536a251799a707eee92ee6ba7774b8ee",
                "module_artifact_name": "NoMount-v2.1.1-dev-0b1c564-582",
                "module_asset_path": "resources/nomount/NoMount-v2.1.1-dev-0b1c564-582.zip",
                "module_asset_sha256": "1eee0d52d815865b16a7c579a8ea003679110dd638499c2cfc8b00f01aba5950",
                "module_asset_size": 312592,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/39196683112/NoMount-v2.1.1-dev-0b1c564-582.zip",
                "module_build": {
                    "artifact_digest": "sha256:1eee0d52d815865b16a7c579a8ea003679110dd638499c2cfc8b00f01aba5950",
                    "artifact_id": 12162306949,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "0b1c56456571ea9a2a7ca2a0d34ec0ca72fdefe3",
                    "run_id": 39196683112,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/39196683112",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.1.1 (582-0b1c564-dev)",
                    "versionCode": "582"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            },
            "root_implementation": "bakasu"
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
        },
        "d54785b8328deafe0d55de017a0e30322f7705131dd36f4307a3a5c9db3e6740": {
            "EXPECTED_NORMALIZED_CONFIG_SHA256": "e76335cdc2cc4bd3c94c9cc7d96b101f54ccc59db99abb78738c7894f1c7eae5",
            "EXPECTED_NORMAL_IMAGE_SHA256": "4ca67d8af146fb457e236298a396eb05c66447424beca6c4f99fedd8e56cd044",
            "bakasu_source": {
                "kernel/Kbuild": {
                    "after_sha256": "d7fcfcac1b75a9b4e31b11ba562560af7c67969a6999c96907bd36310d16d4c9",
                    "before_sha256": "b3a3f70fa96935fef441dfef12abf9808195b7806b88f911980226f65a095e60"
                },
                "kernel/tools/susfs_compat.mk": {
                    "after_sha256": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e",
                    "before_sha256": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e"
                },
                "upstream_source_modes": {
                    "kernel/Kbuild": "100644",
                    "kernel/Kconfig": "100644",
                    "kernel/compat/apatch_conflict.h": "100644",
                    "kernel/compat/kernel_compat.h": "100644",
                    "kernel/core/init.c": "100644",
                    "kernel/feature/adb_root.h": "100644",
                    "kernel/feature/dynamic_manager.h": "100644",
                    "kernel/feature/kernel_umount.h": "100644",
                    "kernel/feature/module_blacklist.h": "100644",
                    "kernel/feature/selinux_hide.c": "100644",
                    "kernel/feature/selinux_hide.h": "100644",
                    "kernel/feature/shell_su_adb_only.h": "100644",
                    "kernel/feature/sucompat.h": "100644",
                    "kernel/feature/sulog.h": "100644",
                    "kernel/hook/lsm_hook_magic.h": "100644",
                    "kernel/hook/lsm_hooks.h": "100644",
                    "kernel/hook/patch_memory.h": "100644",
                    "kernel/hook/setuid_hook.h": "100644",
                    "kernel/hook/syscall_event_bridge.h": "100644",
                    "kernel/hook/syscall_hook.h": "100644",
                    "kernel/hook/syscall_hook_manager.h": "100644",
                    "kernel/hook/tp_marker.h": "100644",
                    "kernel/include/arch.h": "100644",
                    "kernel/include/klog.h": "100644",
                    "kernel/include/ksu.h": "100644",
                    "kernel/include/uapi": "120000",
                    "kernel/infra/btf_parser.c": "100644",
                    "kernel/infra/btf_parser.h": "100644",
                    "kernel/infra/file_wrapper.c": "100644",
                    "kernel/infra/file_wrapper.h": "100644",
                    "kernel/infra/symbol_resolver.h": "100644",
                    "kernel/manager/apk_sign.h": "100644",
                    "kernel/manager/manager_identity.h": "100644",
                    "kernel/manager/manager_observer.h": "100644",
                    "kernel/manager/manager_sign.h": "100644",
                    "kernel/manager/throne_tracker.c": "100644",
                    "kernel/manager/throne_tracker.h": "100644",
                    "kernel/policy/allowlist.h": "100644",
                    "kernel/policy/app_profile.h": "100644",
                    "kernel/policy/feature.h": "100644",
                    "kernel/preinit/blob.S": "100644",
                    "kernel/preinit/preinit.c": "100644",
                    "kernel/preinit/preinit.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-arm.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-arm64.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-riscv.h": "100644",
                    "kernel/preinit/runner/nolibc/arch-x86.h": "100644",
                    "kernel/preinit/runner/nolibc/arch.h": "100644",
                    "kernel/preinit/runner/nolibc/compiler.h": "100644",
                    "kernel/preinit/runner/nolibc/crt.h": "100644",
                    "kernel/preinit/runner/nolibc/ctype.h": "100644",
                    "kernel/preinit/runner/nolibc/dirent.h": "100644",
                    "kernel/preinit/runner/nolibc/elf.h": "100644",
                    "kernel/preinit/runner/nolibc/errno.h": "100644",
                    "kernel/preinit/runner/nolibc/fcntl.h": "100644",
                    "kernel/preinit/runner/nolibc/getopt.h": "100644",
                    "kernel/preinit/runner/nolibc/limits.h": "100644",
                    "kernel/preinit/runner/nolibc/math.h": "100644",
                    "kernel/preinit/runner/nolibc/nolibc.h": "100644",
                    "kernel/preinit/runner/nolibc/poll.h": "100644",
                    "kernel/preinit/runner/nolibc/sched.h": "100644",
                    "kernel/preinit/runner/nolibc/signal.h": "100644",
                    "kernel/preinit/runner/nolibc/stackprotector.h": "100644",
                    "kernel/preinit/runner/nolibc/std.h": "100644",
                    "kernel/preinit/runner/nolibc/stdarg.h": "100644",
                    "kernel/preinit/runner/nolibc/stdbool.h": "100644",
                    "kernel/preinit/runner/nolibc/stddef.h": "100644",
                    "kernel/preinit/runner/nolibc/stdint.h": "100644",
                    "kernel/preinit/runner/nolibc/stdio.h": "100644",
                    "kernel/preinit/runner/nolibc/stdlib.h": "100644",
                    "kernel/preinit/runner/nolibc/string.h": "100644",
                    "kernel/preinit/runner/nolibc/sys.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/auxv.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/ioctl.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/mman.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/mount.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/prctl.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/random.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/reboot.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/resource.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/stat.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/syscall.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/sysmacros.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/time.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/timerfd.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/types.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/utsname.h": "100644",
                    "kernel/preinit/runner/nolibc/sys/wait.h": "100644",
                    "kernel/preinit/runner/nolibc/time.h": "100644",
                    "kernel/preinit/runner/nolibc/types.h": "100644",
                    "kernel/preinit/runner/nolibc/unistd.h": "100644",
                    "kernel/preinit/runner/runner.c": "100644",
                    "kernel/runtime/ksud.h": "100644",
                    "kernel/runtime/ksud_boot.h": "100644",
                    "kernel/runtime/ksud_integration.c": "100644",
                    "kernel/selinux/inode.c": "100644",
                    "kernel/selinux/rules.c": "100644",
                    "kernel/selinux/selinux.c": "100644",
                    "kernel/selinux/selinux.h": "100644",
                    "kernel/selinux/selinux_defs.h": "100644",
                    "kernel/selinux/sepolicy.h": "100644",
                    "kernel/sulog/event.h": "100644",
                    "kernel/sulog/fd.h": "100644",
                    "kernel/supercall/dispatch.c": "100644",
                    "kernel/supercall/internal.h": "100644",
                    "kernel/supercall/supercall.h": "100644",
                    "kernel/tools/code_generation/preinit_runner/preinit_runner.mk": "100644",
                    "kernel/tools/susfs_compat.mk": "100644",
                    "uapi/app_profile.h": "100644",
                    "uapi/feature.h": "100644",
                    "uapi/ksu.h": "100644",
                    "uapi/selinux.h": "100644",
                    "uapi/sulog.h": "100644",
                    "uapi/supercall.h": "100644"
                },
                "upstream_source_sha256": {
                    "kernel/Kbuild": "b3a3f70fa96935fef441dfef12abf9808195b7806b88f911980226f65a095e60",
                    "kernel/Kconfig": "2f10a71bc72dbb082fb9beaaaa59a292c5875b0c18f0f914d5489030a77f342d",
                    "kernel/compat/apatch_conflict.h": "9143625b9c820dca71114677b7ac20a92dd728cca12c844be53b7981931a5c2b",
                    "kernel/compat/kernel_compat.h": "2ac7d86964e5ae1471b515d5ed70211b6b6dc5c7102f8ba507a4c157da5e61de",
                    "kernel/core/init.c": "19b0202f82efcb66542e2e45897931521364382494380a4f78cee4b0c0529f88",
                    "kernel/feature/adb_root.h": "5f52b45eb53e6d554239291981e084d16fa2e80e2c656cd9456e76e4791f968e",
                    "kernel/feature/dynamic_manager.h": "d4380130fce7f201f1e831941d249ab93edafc22575904628c0f2417ed20df1b",
                    "kernel/feature/kernel_umount.h": "5ec6c536d1dadbd84be5e735425547bc792d9f0b0b43adc4b8eca1f5266b0993",
                    "kernel/feature/module_blacklist.h": "746dabd2ee63c5cf924defc0d5d86196f5e9d727480e6abecdc046dc207fed0e",
                    "kernel/feature/selinux_hide.c": "802cb44b9e2d59ca4de2517ceeb290fdcca050fec599b8e3f7eee52f193e50e7",
                    "kernel/feature/selinux_hide.h": "a2342ccd4a26f5d76608759461b7a9fc7b8e99c6abba4027a548fc044bc3fb33",
                    "kernel/feature/shell_su_adb_only.h": "5fef4f8cc23d6338991ab30e442136c3b8eb0ad07fc479faecfff8b28f4e4652",
                    "kernel/feature/sucompat.h": "e18cda16748775dc9a3d53710fe2601a20c3a81c207114f127ad84eb61539473",
                    "kernel/feature/sulog.h": "753991b56d0b4c431cfc33a8deea683fa57b6f05ee13c8d66028a921e69eb046",
                    "kernel/hook/lsm_hook_magic.h": "693dec72aaaa81400693f69f5ada53c01542166835188f2609eab9a8a2278ef4",
                    "kernel/hook/lsm_hooks.h": "907da32b82f30a0af30665aa7dd06e3dcdec9cab43249384a61ce4ba792acf75",
                    "kernel/hook/patch_memory.h": "a50dfa8768c89d1f31f0b1133f44b4386c4765e75b64fc96d390fd9eeef947fc",
                    "kernel/hook/setuid_hook.h": "12b482823dc03e1fe3deba94f409078c8ec40ef23cb1a8e7e1eb208072663f5c",
                    "kernel/hook/syscall_event_bridge.h": "252afbb7af93659d4494732d88be5ff59d0d9f4aa5fd6c2f4b3ad99d9906d3fe",
                    "kernel/hook/syscall_hook.h": "6d279f14d2a14a82f252a30d0d6701bffa22642ee371c4a1a6714d259b293e14",
                    "kernel/hook/syscall_hook_manager.h": "1278d2aa40e3640682560a2a9502782462d6cc0b5f4908fe090fbbfa231a2c91",
                    "kernel/hook/tp_marker.h": "af7de3d73905ce31bb3ccbc7d354496991ff98af8e643a03ff21f6df122fcceb",
                    "kernel/include/arch.h": "84cd3804faab495620913616236e20c2ffc8f7ad4ca591fd0383d835cf7194b9",
                    "kernel/include/klog.h": "880615619bc43207bf5f6227a8317ce2b6925f298a4e4816f1889596e3c98cdb",
                    "kernel/include/ksu.h": "94a3745ba0d155400666035c54e587e3dfb49cf8956695a6600ec390db745bea",
                    "kernel/include/uapi": "3056129f5da5ffe0db7ca7a0fab29c199575727e55bb5bafc884f510af398de4",
                    "kernel/infra/btf_parser.c": "cc81049786568bd9adad4b8428d4f13165433e277a555863e4c837efaff5cac2",
                    "kernel/infra/btf_parser.h": "56efa2dce3f33d650745ec172927f6b2275a5b0085283a80227d9e66be10d3b5",
                    "kernel/infra/file_wrapper.c": "81dfdf4ff567d3ba6127846ab2519f7d65cbaa0f1ea2fac8ddd70d99e9759426",
                    "kernel/infra/file_wrapper.h": "58b15b29daba43699a82fc2f42fcdf927f9cdcd01cf079f7f3f9ce67b2dd89c9",
                    "kernel/infra/symbol_resolver.h": "8e25a7c0f42e7d4d52302327fb33a458816b0e000b319610bc36be366f10d6f3",
                    "kernel/manager/apk_sign.h": "52ae73d04abc842e2277c3d7360cb325220569c1f888d09837ea5427ff34771f",
                    "kernel/manager/manager_identity.h": "371fef1e9a91bb269090a28f4dcc4c182c9eb2f696ce9c1380c61210ab1af358",
                    "kernel/manager/manager_observer.h": "511ed234c8336dc33a23aa59cbebacaacfcffbb6ef1e005167e95df0801b6714",
                    "kernel/manager/manager_sign.h": "f387367c04f8c2bfcb7bd7bb46316dd1e802e92c87e20b5d2590256f564397ea",
                    "kernel/manager/throne_tracker.c": "ccb8e63b10e145d894d83bfcae937bde5b605717991d58c61ac59329776a0dbb",
                    "kernel/manager/throne_tracker.h": "9ada871b770067b94753712a69c65123954ac23f83a583c85713d518b4ec40b0",
                    "kernel/policy/allowlist.h": "3d7ec32595e7116bbfbf357588053152ab0af657329cf77db73428c55968c1e7",
                    "kernel/policy/app_profile.h": "7474eb42ba4b42578630df3409a569f5cd6c687bc507a7c49af5913e37545a71",
                    "kernel/policy/feature.h": "2f004ac54aca75e79d3a58c247e5115e31eb3cfb48b07cb38f73135fbee73a5e",
                    "kernel/preinit/blob.S": "5d6728571f07ebbc60f6ab82f54d59a6c0833229fe21e7f827f7fbfca0dea23c",
                    "kernel/preinit/preinit.c": "cbc553aeb19bf59307c1130dae66d70546974eba4f01e85fec8e4cc21a2c230b",
                    "kernel/preinit/preinit.h": "2bbf8086b664038278ef4e1d2ee1c352792e602935e38879eda204133bbd4c5d",
                    "kernel/preinit/runner/nolibc/arch-arm.h": "88f7ad3eac3718af1a4474d6a9b715f8d7c04387065a030bef624f3d6e0ebbee",
                    "kernel/preinit/runner/nolibc/arch-arm64.h": "3da03594c317ca8424f404b07dfe79846b2ef176b51609f3adc7c02b805541cc",
                    "kernel/preinit/runner/nolibc/arch-riscv.h": "5771580f06a2824e0ba1bd0339e3edcfaf123b1099d99b498308e450c2619321",
                    "kernel/preinit/runner/nolibc/arch-x86.h": "dff3728a7975b40f07ed1ce581b7e80156a20ab4ecd1ce23eb74f838481319f7",
                    "kernel/preinit/runner/nolibc/arch.h": "75506ea664a78d978b23a236bd30422b3a1292b4bd849b368846050152db1613",
                    "kernel/preinit/runner/nolibc/compiler.h": "6d5815e9d5e1cac17a1701546b2971dca14f44277d53995202e61fe78c8fd108",
                    "kernel/preinit/runner/nolibc/crt.h": "d55e7a6c9ddb17ab23420757187d271660b7a998b90cc451c8cd6f44d8e30481",
                    "kernel/preinit/runner/nolibc/ctype.h": "d47103ed42d636e71b6a29bf130388132c96630986b8bd85c0b6de3b17ac3391",
                    "kernel/preinit/runner/nolibc/dirent.h": "0819a5d125c3cd57a96427ca663c90e973df92f5843fba8a9575c153ae59575a",
                    "kernel/preinit/runner/nolibc/elf.h": "ed833317ab3ee4fd2edb81c25cc1f8ef38772c5822825dee8c89cef3aee8dc8f",
                    "kernel/preinit/runner/nolibc/errno.h": "e387b6e62a10aa0f359e6c1c2bb70f3ae0182503eb206898260dc8375de2b2e1",
                    "kernel/preinit/runner/nolibc/fcntl.h": "731377ef6d2b75a1f7d0c55099c1b9ddb06ebd9190596b826c2c480fa8187b7a",
                    "kernel/preinit/runner/nolibc/getopt.h": "1ef7dc359661f53a7e06d0fd18ad8b50ffd9f3fc2e27e9de5e8fc4250562dfea",
                    "kernel/preinit/runner/nolibc/limits.h": "308322624750392087665072d6d5734050a5214607d1fd5ec277d072dab644e0",
                    "kernel/preinit/runner/nolibc/math.h": "490220ce12a3d007fc4d4cdeff6e6174d0a1b05d44a3171622e79ee3886102ea",
                    "kernel/preinit/runner/nolibc/nolibc.h": "68dedfb840d091f96723c0a54478583f824fe001520fbb13180960c7b27e5331",
                    "kernel/preinit/runner/nolibc/poll.h": "5867eb76989a3de36d56b4bbe1e77e381cfd274eb363bba60c6908825bdce513",
                    "kernel/preinit/runner/nolibc/sched.h": "01df6ea7b19c7529bfdd55acce307434ad995baf3ef0fe2d593dfd0a122da62b",
                    "kernel/preinit/runner/nolibc/signal.h": "f7a111dc2a702a30ed508bb2ccac9c484a1f4c158c0b44a8d553e2e238aed7bb",
                    "kernel/preinit/runner/nolibc/stackprotector.h": "c7d502aa7f26630eba4227c0912097ac836f6bf46140b20964a706ae8001c7ee",
                    "kernel/preinit/runner/nolibc/std.h": "00307a39dca70ece7af198bd8f2a41bf240f3b2594212bdc3ee54707487aa210",
                    "kernel/preinit/runner/nolibc/stdarg.h": "167fab316f4257f8cdb9c797d7977bc4bc1480592c68517f4652c1076fa9ee71",
                    "kernel/preinit/runner/nolibc/stdbool.h": "9dcc141af1ac2a188152b9cddae1eea14ab96e848a813f30796499ec4827de4e",
                    "kernel/preinit/runner/nolibc/stddef.h": "053c7bcdb56d3b3866e0ed6c3e2eea4fb05e0e7050def2904346334b7c3d0b05",
                    "kernel/preinit/runner/nolibc/stdint.h": "2e18fd41bfd2126a5f4dbe512506ce14b542b592296b4790943c18cf39040329",
                    "kernel/preinit/runner/nolibc/stdio.h": "0d4f8d229dc9014a5118be6a5f15e6180c1b94a76f24629f21e6056a2d0dc3ec",
                    "kernel/preinit/runner/nolibc/stdlib.h": "2f43d0db65fd43686fea1a48fa63ed97645743adcbde69bd9e1b870bf08fe08c",
                    "kernel/preinit/runner/nolibc/string.h": "e3daf381c271a7875027c009f95d4737e811c1c74e273a9d1379713819e972c0",
                    "kernel/preinit/runner/nolibc/sys.h": "2ac45fbd61d1b27220e3732eb9ee4cfd4f8e7c6b8bdf67d7f6586a607902cd58",
                    "kernel/preinit/runner/nolibc/sys/auxv.h": "8e6c6d1dd383a9aadbba4ce747792e05e937f68aa15b6c22819cc8a0f9dd77fa",
                    "kernel/preinit/runner/nolibc/sys/ioctl.h": "166431fc2842cdff763bd16c72baed0a81a202d3dcc51b9173d5db2f5814c7b8",
                    "kernel/preinit/runner/nolibc/sys/mman.h": "be683db378e869b2ff0609151d1a5ec92be1833d5ba4cdc2f753d239335d67ec",
                    "kernel/preinit/runner/nolibc/sys/mount.h": "b93f9c67be159c9f3fd7456d2bd2fc91d229a015bf63d3c0b6bdd53c457a8199",
                    "kernel/preinit/runner/nolibc/sys/prctl.h": "5c511c60e2ebc72d3696e5b0cc83539d048d5d6c1469f5e06c061d75ab822e20",
                    "kernel/preinit/runner/nolibc/sys/random.h": "2599d786afd0f2b29784077d3c2715a35f6bb62791908c2a203a15f9c1cf091e",
                    "kernel/preinit/runner/nolibc/sys/reboot.h": "7fd274c8497f7f42666d6079f7328bca93e779bb535e7507a1309339d28a3fae",
                    "kernel/preinit/runner/nolibc/sys/resource.h": "6441d470b47441dedb27964aaff78f20fe8eb74a47a0fa06a100bf858752b70d",
                    "kernel/preinit/runner/nolibc/sys/stat.h": "d7c686243542f457c7c14703edb2e55785a67289f38324414118d1728db56311",
                    "kernel/preinit/runner/nolibc/sys/syscall.h": "1bb90b0187f7b95e266c30fce0472499bfdb0e25ec6ea6fae008d9e6cbd79267",
                    "kernel/preinit/runner/nolibc/sys/sysmacros.h": "b207102879cb8b161e26fb17c2bfe8582006348c1048e6fa399944819997a988",
                    "kernel/preinit/runner/nolibc/sys/time.h": "a329331bdc6eea631f2d2a61a8cf9a0a54ae3305d4aca2928cf3a20eee3a118d",
                    "kernel/preinit/runner/nolibc/sys/timerfd.h": "ac74ddd0508dfb334e1994276d9bbafbde1867e76929c6d6bc29e71e6116cbfe",
                    "kernel/preinit/runner/nolibc/sys/types.h": "b5d3eab52cb05c996f1b6c662c1bee9dfa2830ed144dba3c8df0e8284d259321",
                    "kernel/preinit/runner/nolibc/sys/utsname.h": "b9d43c3ca23c7c128a9be89b9b57748522cd8e50e6e00a118c61b9f233d9ebc0",
                    "kernel/preinit/runner/nolibc/sys/wait.h": "4f95e72f2755b5b15951428889c4cf18e8950797205b543e3e5ef2e9a8980907",
                    "kernel/preinit/runner/nolibc/time.h": "74e4a912fc5d79aaa830f3768f1ee0c48659678911b85722b89c516234d7df2e",
                    "kernel/preinit/runner/nolibc/types.h": "d4a9d93276195aae51c65da1ee6ddf403ecfe0828bdf5fdbfe8dc1c1d996671f",
                    "kernel/preinit/runner/nolibc/unistd.h": "d36553a8c3e0016c3eb0ed24c09942948c39ff521aa26a3247ff39d3420e69c5",
                    "kernel/preinit/runner/runner.c": "55559b209b6ba840b735d5f7a7dad341c8d0b6d888ab15777311de090a4592ce",
                    "kernel/runtime/ksud.h": "c9991da7e3c482d564254fc246a0f7cb8cc60536e91793b364cf885535764427",
                    "kernel/runtime/ksud_boot.h": "fcca35b39def78c0f386320cd3c05ae297c5bb7303a3cd523d780abdf3536e39",
                    "kernel/runtime/ksud_integration.c": "db4cb4beff6b0dc3b10d5d08760e45eecee32e88ff459d85df531c4cf0591ef6",
                    "kernel/selinux/inode.c": "aef8e935b89222f7d2ebb71b830c56d658a08f423c06a1e0a11b37b6163e890f",
                    "kernel/selinux/rules.c": "d599f97877dcff4a59201ca32dd9f765f734823d043b9569504f6eb66397b2e5",
                    "kernel/selinux/selinux.c": "7bc8b69fa235f1a199c0940bbf18761c30b7ff388d23ae6a1c4db0ed32957678",
                    "kernel/selinux/selinux.h": "1aff9acf8e3cda760a086ea2f054e963825652403abf97c0711997385d3bbca2",
                    "kernel/selinux/selinux_defs.h": "4d167aa3f2d8f8f78e3ffe9f0f21b536685403c998a286239e8204914136cb66",
                    "kernel/selinux/sepolicy.h": "b3ce9d15a8e79804f294e0c1104325b28bf33c732f331b47fdcd5485a3570472",
                    "kernel/sulog/event.h": "afe01c64e6c9785d264002a1e27e14e8bdb788a6dc951ab7839eb962a1526993",
                    "kernel/sulog/fd.h": "27e263a9a4369f41b10af69e6854d1f633cc68c24abd3d47b7c772d7e6edd7f1",
                    "kernel/supercall/dispatch.c": "184d407c951fe8465816343a943f0990d15217fd54eac1c92f0306df80e2ac82",
                    "kernel/supercall/internal.h": "6c7f9a9576bc25facacb4fa44a81fc142fcc0c47c3845265b03526fea14f2718",
                    "kernel/supercall/supercall.h": "27ee3497a8fdbf117fe05aa56a764d84bcdea7bfc6a7dc68a3f4c8191f6ad9fa",
                    "kernel/tools/code_generation/preinit_runner/preinit_runner.mk": "3461eaa72bd7ca96933fae3797b7f6e828c127ea042118dbc43d902361dd5c65",
                    "kernel/tools/susfs_compat.mk": "fed05d93c03f11e252ff3fc411e0f2591059579ec0be8c32ab6b83bbd6a1d91e",
                    "uapi/app_profile.h": "dffad173122bb7bb183a61b5c24269e3cb36e3d4f22598cd34c0130945bed615",
                    "uapi/feature.h": "173db5f7255ea4d4718499c47136909211db18fffaf5a59ede2d8329c25dd109",
                    "uapi/ksu.h": "0fd450a02d80ffd0ee0ae0294e6e6a12135ae0b67e67778ff994df7b83eddc77",
                    "uapi/selinux.h": "4a881bdd7d849fc53ba93b50a5491930dc24dcb461e7b8ee7d15e540217b9e77",
                    "uapi/sulog.h": "a84726fb3e103f134b0900a0c41ece3d6ce72f89ba97ad2fc4365729f7c64a9c",
                    "uapi/supercall.h": "ca9b0db60a58ad8252d268f75b4283676e2fb95c5274d5b8f482ac74607e7d9d"
                }
            },
            "candidate_repository_commit": "9e19db73c2da25d85ff4e8449a51c680985fcab8",
            "family": "android12-5.10",
            "forgejo_run_attempt": 1,
            "forgejo_run_id": 847,
            "host_contract": {
                "host_cc_command": "env PATH=/usr/bin:/bin /usr/bin/clang",
                "host_clang_sha256": "b53890006355553d68159ddeafd47586f74d9bf8febee4132763fa0ec84e3b44",
                "host_clang_version": "clang version 23.1.4",
                "host_clangxx_sha256": "b53890006355553d68159ddeafd47586f74d9bf8febee4132763fa0ec84e3b44",
                "host_cxx_command": "env PATH=/usr/bin:/bin /usr/bin/clang++",
                "host_lld_sha256": "7f5f9486c8974579a464deaa8b805b1363ad1208d41fe26361f7e32981cdc568",
                "host_lld_version": "LLD 23.1.4 (compatible with GNU linkers)"
            },
            "kernelsu": {
                "commit": "516d3e87fbc986ccefdde2c2765f1700612441a9",
                "commit_count": 4557,
                "full_version": "v4.2.0-rc3-516d3e87",
                "implementation": "BakaSU",
                "manager": "BakaSU Manager",
                "repository": "https://github.com/Baka-SU/BakaSU.git",
                "tag": "v4.2.0-rc3",
                "tag_commit": "239e1e8871b8fcd51a6e5b3002e0ba522fdd99fb",
                "version": 35257,
                "version_offset": 30700,
                "wild_root_setup_commit": "eec08a4e4256b5eb7c5c4079018d83861011ed4f"
            },
            "nomount": {
                "commit": "e07896de51a39edd4b993c496a1457092751df5e",
                "kernel_source_tree": "b5dbcf6791b93e28572f2bd9fcdbf81379830041",
                "module_artifact_name": "NoMount-v2.2.0-dev-e07896d-637",
                "module_asset_path": "resources/nomount/NoMount-v2.2.0-dev-e07896d-637.zip",
                "module_asset_sha256": "dfc7a91d48716e2470b15424220dbd16d42727337e008456c042d44a6a63e282",
                "module_asset_size": 489959,
                "module_asset_url": "https://nightly.link/maxsteeel/nomount/actions/runs/41581824695/NoMount-v2.2.0-dev-e07896d-637.zip",
                "module_build": {
                    "artifact_digest": "sha256:dfc7a91d48716e2470b15424220dbd16d42727337e008456c042d44a6a63e282",
                    "artifact_id": 13205737796,
                    "conclusion": "success",
                    "head_branch": "dev",
                    "head_sha": "e07896de51a39edd4b993c496a1457092751df5e",
                    "run_id": 41581824695,
                    "run_url": "https://github.com/maxsteeel/nomount/actions/runs/41581824695",
                    "workflow_name": "build module",
                    "workflow_path": ".github/workflows/build.yml"
                },
                "module_properties": {
                    "id": "nomount",
                    "metamodule": "true",
                    "version": "v2.2.0 (637-e07896d-dev)",
                    "versionCode": "637"
                },
                "repository": "https://github.com/maxsteeel/nomount.git",
                "schema_version": 3,
                "source_ref": "refs/heads/dev"
            },
            "root_implementation": "bakasu"
        }
    }
    approval = json.loads((root / 'reproducibility/latest-component-refresh-approval.json').read_text())
    a12.validate_calibration_binding(approval, text, frozen_calibrations_by_evidence_sha256, workspace=root)
validate_android12_calibration()
profile = json.loads((root / '.github/config/android15-6.6.json').read_text())
a12.validate_root(text, a12.bakasu_contract.active_selection(root, "android12"))
a15.validate_config(profile)
gki.validate_target(profile)
for family in ('android12-5.10', 'android15-6.6'):
    bakasu_baseline.validate_record(root, family, allow_pending=False)
for script in ('build-gki-5.10.sh', 'build-gki-6.6.sh'):
    source = (root / script).read_text()
    if 'release_freeze' in source or 'GKI_RELEASE_' in source:
        raise SystemExit('private release authority in direct source entry')
    if 'tools/resource_guard.py' not in source:
        raise SystemExit('build resource guard missing')
print('Pinned source, manifest, component, calibration and public boundary contracts passed.')
PYCONTRACT
}

validate_public_layout
validate_manifest_ownership
validate_host_storage
validate_substantive_build_contracts
validate_source_snapshot
printf 'Host source validation passed for generic GKI 5.10 and GKI 6.6.\n'
