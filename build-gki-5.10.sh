#!/usr/bin/env bash
# WildKernels current changes reviewed through e0ecd61219baaa0c3eae821246e31136302fd0dc (2026-10-01).
# Preserve compiler/Full-LTO, device, cache and single-Image exceptions; build/runtime evidence remains pending.
set -Eeuo pipefail
umask 022
export LC_ALL=C
export TZ=UTC

readonly HOST_HOME="${HOME:?HOME must be set}"
readonly HOST_CACHE_ROOT="${XDG_CACHE_HOME:-${HOST_HOME}/.cache}"

readonly TARGET_VERSION="android12-5.10"
readonly ANDROID_VERSION="android12"
readonly KERNEL_VERSION="5.10"
readonly SUBLEVEL="269"
readonly OS_PATCH_LEVEL="lts-head"
readonly FEATURE_SET="FULL"
readonly WILDKERNELS_FEATURE_REVIEW_COMMIT="785114abfa66dd8a86aa01a3f61a5942f238f3d7"
readonly WILDKERNELS_UPDATES_THROUGH_COMMIT="e0ecd61219baaa0c3eae821246e31136302fd0dc"
readonly LTO_MODE="full"
readonly KMI_GENERATION="9"
readonly SOURCE_MODE="pinned-live-lts-head"
readonly SOURCE_BRANCH_REF="refs/heads/android12-5.10-lts"
readonly SELECTED_HEAD_COMMIT="d72835a035c6abebc8128a3850df7bac67eee580"
readonly SELECTED_KERNEL_VERSION="5.10.269"
readonly PATCHLEVEL_BASELINE_TAG="android12-5.10-2026-07_r1"
readonly PATCHLEVEL_BASELINE_TAG_REF="refs/tags/android12-5.10-2026-07_r1"
readonly PATCHLEVEL_BASELINE_TAG_OBJECT="4a15a046faa686fdb28a2f85de422e670f8f85ff"
readonly PATCHLEVEL_BASELINE_PEELED_COMMIT="b14525331e0d5d335b037d6ed17d40424ed47b0a"
readonly MANIFEST_BRANCH="common-android12-5.10-lts"
readonly MANIFEST_HEAD="f35a23f32bd0f831b07036b5d5e9ac11e715868e"
readonly RESOLVED_MANIFEST_RELATIVE_PATH=".github/config/manifests/android12-5.10.269-lts-head.xml"
readonly RESOLVED_MANIFEST_SHA256="d2aecef180f37c88f7313ce1e2c4a8298bb6c00d577f3855dc1da6bf06f1d865"
readonly RESOLVED_MANIFEST_PROJECT_COUNT="11"
readonly KERNELSU_COMMIT="6929c16375c0bf71974bef3d79e48485a8d0d54a"
readonly KERNELSU_BASE_COMMIT="0a77550cce8118d64528a2e7313e4b855914a452"
readonly EXPECTED_KERNELSU_VERSION="33342"
readonly KERNELSU_TAG="v3.4.1"
readonly KERNELSU_TAG_OBJECT="8f902aeb16033024143ae36cf711df902cf02fae"
readonly KERNELSU_TAG_COMMIT="8f902aeb16033024143ae36cf711df902cf02fae"
readonly KERNELSU_OFFICIAL_REPOSITORY="https://github.com/KernelSU-Next/KernelSU-Next.git"
readonly KERNELSU_OFFICIAL_BRANCH="dev"
readonly KERNELSU_MANAGER_SOURCE_COMMIT="234f6e040fcbca18b16d2398e1aa225712ec99ad"
readonly KERNELSU_MANAGER_WORKFLOW="build-manager-ci.yml"
readonly KERNELSU_MANAGER_RUN_ID="31454435629"
readonly KERNELSU_MANAGER_URL="https://github.com/KernelSU-Next/KernelSU-Next/actions/runs/31454435629"
readonly KERNELSU_SETUP_SHA256="bc4f9618deedded6b663d79b5eb72b85fd1e0a125b101201353d7bdbf581aae7"
readonly SUSFS_COMMIT="82f08351fadb8b19dd6591bd14634d02ad832145"
readonly KERNEL_PATCHES_COMMIT="e837952feeff6a9241211d6363ef0ceee4c51b93"
readonly ANYKERNEL_COMMIT="e1e9dce98430c5c6f231f7094a8c7f4ecaf50948"
readonly BASEBAND_GUARD_COMMIT="a54e0dc6cf0aff4dd87fec49644a02d2eb612905"
readonly BASEBAND_GUARD_SETUP_SHA256="73d0474bb46b7e413da8f247af09b139e0d49dd8006d2b64fa9ef04676d630b7"
readonly DROIDSPACES_COMMIT="b48a01de6b7d5f346f7c5028ac7959ddb3561237"
readonly FUSE_BPF_BACKPORT_SOURCE_COMMIT="f5f4199c102aa676998b42abff60d071385c1c0c"
readonly FUSE_BPF_BACKPORT_5_10_BASE_COMMIT="88b7179fcdb59ade839972bb6042e2b986e7cd57"
readonly FUSE_BPF_BACKPORT_5_10_TIP_COMMIT="0e2836ce690b97127589efde0178ebc0d6a918e4"
readonly FUSE_BPF_ANDROID12_ORACLE_REPOSITORY="https://github.com/Anything-at-25-00/android_kernel_common_android12-5.10.git"
readonly FUSE_BPF_ANDROID12_ORACLE_COMMIT="f99abc7db9cb13b0519475b328f55ebdad6c4d34"
readonly FUSE_BPF_ANDROID12_PREPARATION_COMMIT="9d701c7f06e63e586813b4ee447b4737525adaf1"
readonly FUSE_BPF_ANDROID12_V1_COMMIT="eb5dd451b205d5c45477954130fc8489f79c69b8"
readonly FUSE_BPF_ANDROID12_FIX_TIP_COMMIT="0b29091202e9fca489a0b0239ea5335134d4b363"
readonly FUSE_BPF_ANDROID12_ABI_FIX_COMMIT="b88257a5ada7f58f3816c7cce89a4325f59a1ca5"
readonly FUSE_BPF_ANDROID12_READDIR_SHA256="cdebcb8c9e78bfa8b266ad028e14176d187fd235b79c0e50498393190ac4e655"
readonly FUSE_BPF_BACKPORT_SHA256="2c87152ad3e9af5c9067a5bc167a0eeb29e41fa3f895aaef17dd5bbbdbf88a79"
readonly PAHOLE_REPOSITORY="https://github.com/acmel/dwarves.git"
readonly PAHOLE_TAG="v1.31"
readonly PAHOLE_TAG_REF="refs/tags/v1.31"
readonly PAHOLE_TAG_OBJECT="4d202bc8faa53ada367b7ac5f10db9efc62ec898"
readonly PAHOLE_COMMIT="1f2805b6eef104df3125143c949b391f6122e5b9"
readonly FIXED_BUILD_DATE="2026-10-06 20:12:34 UTC"
readonly FIXED_SOURCE_DATE_EPOCH="1791317554"
readonly CACHE_DIR="${GKI_KERNEL_CACHE_DIR:-${HOST_CACHE_ROOT}/gki/kernel-5.10}"
readonly TOOLCHAIN_NAME="zyc-clang-17.0.0-20230725"
readonly TOOLCHAIN_REPOSITORY_COMMIT="5015c4dc17e5c46277781a21807c0c1a28f7d363"
readonly TOOLCHAIN_TREE_SHA256="e66fd7ded36750d7ecef55d7efee922e1b1c344fd8c9712a3dcfd3bd332f30fd"
readonly TOOLCHAIN_ARCHIVE_SHA256="5ee4f40c6919e3e3fe0dfe8679876eb93c9748edf0b3c6e07cb3488f93efeada"
readonly TOOLCHAIN_CLANG_SHA256="32d94bde42b9e477f2f52eccd02926ce7666fc8938ee3a595a7173b16cbc958a"
readonly TOOLCHAIN_LLD_SHA256="e77be47e4b578fdf5c325c9368342840cc139bd444aa2f60aca96112ab29f660"
readonly TOOLCHAIN_CLANG_VERSION="ZyC clang version 17.0.0 (https://github.com/llvm/llvm-project c669541c969c70190933b4a16384c60de80242c0)"
readonly TOOLCHAIN_LLD_VERSION="LLD 17.0.0 (compatible with GNU linkers)"
readonly TOOLCHAIN_CACHE_DIR="${GKI_TOOLCHAIN_CACHE_DIR:-${HOST_CACHE_ROOT}/gki/toolchain/zyc17}"
readonly TOOLCHAIN_ARCHIVE_NAME="Clang-17.0.0-20230725.tar.gz"
readonly TOOLCHAIN_ARCHIVE_URL="https://github.com/ZyCromerZ/Clang/releases/download/17.0.0-20230725-release/Clang-17.0.0-20230725.tar.gz"
readonly OUTPUT_NAME="gki-a12-5.10.269.zip"
readonly PROVENANCE_NAME="${OUTPUT_NAME%.zip}.provenance.json"
readonly EXPECTED_KERNEL_RELEASE="5.10.269-android12-Wild"
readonly CONFIG_HASH_CALIBRATION_SOURCE="forgejo-refresh-run-777-commit-bd810fb914f7bb7beb6210f66414d049df80b000"
readonly CALIBRATION_SHA256="0000000000000000000000000000000000000000000000000000000000000000"
readonly EXPECTED_NORMAL_IMAGE_SHA256="834bd7e797a5b5c314254758893559b54056035e5fbebc25365d6a17f58c2559"
readonly EXPECTED_NORMALIZED_CONFIG_SHA256="0311702843413325557c783403a4eb9fa4a60f338969f463b38a3371b50c039b"
readonly CLEAN_FLAGS_COMMIT_SUBJECT="Wild: Clean Dirty Flag"
readonly MAX_NETWORK_ATTEMPTS="5"
readonly NETWORK_RETRY_DELAY="5"
readonly MAX_SYNC_ATTEMPTS="5"
readonly INIT_TIMEOUT="5m"
readonly SYNC_TIMEOUT="15m"
readonly SYNC_RETRY_DELAY="5"
readonly HOST_CLANG_SHA256="ea47045f5972b743ec57a6757e80cf3ddc652ee38929947051d9598bb489ff24"
readonly HOST_CLANGXX_SHA256="fdc52142be6e833aceebde32e8bb40217ae1b499db695dc5571117ad589167f8"
readonly HOST_LLD_SHA256="c6f5310961879d0fca51441ea0ea9aab3c1bbf59110bbe260d857ca732863f3a"
readonly HOST_CLANG_VERSION="clang version 23.1.1"
readonly HOST_LLD_VERSION="LLD 23.1.1 (compatible with GNU linkers)"
readonly HOST_CC_COMMAND="env PATH=/usr/bin:/bin /usr/bin/clang"
readonly HOST_CXX_COMMAND="env PATH=/usr/bin:/bin /usr/bin/clang++"

WORKSPACE="${GITHUB_WORKSPACE:-$(pwd -P)}"
readonly WORKSPACE
readonly REFRESH_APPROVAL_EVIDENCE="${WORKSPACE}/reproducibility/latest-component-refresh-approval.json"
readonly PINNED_MANIFEST="${WORKSPACE}/${RESOLVED_MANIFEST_RELATIVE_PATH}"
readonly CONFIG_INVENTORY_TOOL="${WORKSPACE}/tools/compiled-config-inventory.py"
readonly CACHE_CORRECTNESS_TOOL="${WORKSPACE}/tools/cache-correctness-audit.py"
readonly RUNTIME_VALIDATION_TOOL="${WORKSPACE}/tools/runtime-kernelsu-susfs-validation.py"
readonly PSTORE_AUDIT_TOOL="${WORKSPACE}/tools/pstore-audit.py"
readonly BBG_CONTRACT_TOOL="${WORKSPACE}/tools/baseband-guard-contract.py"
readonly NOMOUNT_CONTRACT="${WORKSPACE}/.github/config/nomount.json"
readonly NOMOUNT_CONTRACT_TOOL="${WORKSPACE}/tools/nomount_contract.py"
readonly KERNEL_PATCHES_FRESHNESS_TOOL="${WORKSPACE}/tools/kernel_patches_semantic_freshness.py"
BUILD_DIR="${GKI_BUILD_ROOT:-${HOST_CACHE_ROOT}/gki/gki-build-5.10.269-lts-head-d72835a-zyc-clang17-fulllto}"
if [[ "${1:-}" == --source-only ]]; then
  [[ "$#" == 2 ]] || { echo 'ERROR: --source-only requires a new disk directory' >&2; exit 1; }
  BUILD_DIR="$2"
fi
readonly SOURCE_ONLY="$([[ "${1:-}" == --source-only ]] && echo 1 || echo 0)"
readonly BUILD_DIR
readonly CLEANUP_BUILD_DIR_ALLOWLIST="$BUILD_DIR"
if [[ "$SOURCE_ONLY" == 0 ]]; then
case "$BUILD_DIR" in
  /*/gki-build-5.10.269-lts-head-d72835a-zyc-clang17-fulllto) ;;
  *)
    printf 'ERROR: GKI_BUILD_ROOT must be absolute and retain the canonical build basename\n' >&2
    exit 1
    ;;
esac
fi
BUILD_LOCK="${BUILD_DIR}.lock"
readonly BUILD_LOCK
BUILD_DIR_OWNED="0"

cleanup_build_dir() {
  local rc=$?
  local cleanup_target="${BUILD_DIR:-}"
  local reject_count

  if [[ "$rc" -ne 0 && "$BUILD_DIR_OWNED" == "1" \
        && -n "${GKI_PATCH_REJECTS_DIR:-}" && -d "$BUILD_DIR" ]]; then
    if reject_count="$(bash "$WORKSPACE/.github/actions/scan-patch-rejects/scan.sh" \
        "$BUILD_DIR" "$GKI_PATCH_REJECTS_DIR")"; then
      printf 'Preserved %s reject file(s) before build cleanup\n' "$reject_count" >&2
    else
      printf 'ERROR: failed to preserve reject files before build cleanup\n' >&2
    fi
  fi

  [[ "$BUILD_DIR_OWNED" == "1" ]] || return "$rc"
  case "$cleanup_target" in
    "$CLEANUP_BUILD_DIR_ALLOWLIST")
      if [[ -d "$cleanup_target" ]]; then
        rm -rf -- "$cleanup_target"
      fi
      ;;
    *)
      printf 'ERROR: refusing unsafe build cleanup target: %s\n' \
        "$cleanup_target" >&2
      [[ "$rc" -ne 0 ]] && return "$rc"
      return 1
      ;;
  esac
  return "$rc"
}

prepare_build_dir() {
  exec 9>"$BUILD_LOCK"
  flock -n 9 || die "accepted build workspace is already locked: $BUILD_LOCK"
  [[ ! -e "$BUILD_DIR" ]] ||
    die "accepted build workspace already exists; refusing stale reuse: $BUILD_DIR"
  mkdir --mode=0700 -- "$BUILD_DIR"
  BUILD_DIR_OWNED="1"
}

trap cleanup_build_dir EXIT

readonly KERNEL_DIR="${BUILD_DIR}/kernel"
readonly COMMON_DIR="${KERNEL_DIR}/common"
readonly KERNEL_PATCHES_DIR="${BUILD_DIR}/kernel_patches"
readonly ANYKERNEL_DIR="${BUILD_DIR}/AnyKernel3"
readonly DROIDSPACES_DIR="${BUILD_DIR}/Droidspaces-OSS"
readonly SUSFS_DIR="${BUILD_DIR}/susfs4ksu"
readonly NOMOUNT_DIR="${BUILD_DIR}/NoMount"
readonly PAHOLE_SRC_DIR="${BUILD_DIR}/dwarves"
readonly PAHOLE_BUILD_DIR="${PAHOLE_SRC_DIR}/build"
readonly REPO_DIR="${BUILD_DIR}/git-repo"
readonly REPO_BIN="${REPO_DIR}/repo"
readonly BUILD_OUT_DIR="${BUILD_DIR}/out"
readonly DIST_DIR="${BUILD_OUT_DIR}/dist"
readonly FINAL_CONFIG="${BUILD_OUT_DIR}/common/.config"
readonly HERMETIC_PAHOLE="${KERNEL_DIR}/build/build-tools/path/linux-x86/pahole"
readonly KERNELSU_SETUP_SCRIPT="${BUILD_DIR}/kernelsu-setup.sh"
readonly BASEBAND_GUARD_SETUP_SCRIPT="${BUILD_DIR}/baseband-guard-setup.sh"
readonly NORMAL_IMAGE="${BUILD_DIR}/Image"
readonly NORMAL_CONFIG="${BUILD_DIR}/normal.config"
readonly NORMALIZED_CONFIG="${BUILD_DIR}/normalized.config"
readonly NORMAL_BUILD_LOG="${BUILD_DIR}/normal-build.log"
readonly OUTPUT_ZIP="${WORKSPACE}/${OUTPUT_NAME}"
readonly OUTPUT_PROVENANCE="${WORKSPACE}/${PROVENANCE_NAME}"
readonly CACHE_CORRECTNESS_OUTPUT="${WORKSPACE}/${OUTPUT_NAME%.zip}.cache-correctness.json"
readonly CCACHE_EVIDENCE_OUTPUT="${WORKSPACE}/${OUTPUT_NAME%.zip}.ccache.json"
readonly RUNTIME_VALIDATION_TEMPLATE="${WORKSPACE}/${OUTPUT_NAME%.zip}.runtime-validation-template.json"
readonly PSTORE_AUDIT_TEMPLATE="${WORKSPACE}/${OUTPUT_NAME%.zip}.pstore-audit-template.json"
readonly BBG_SOURCE_CONTRACT="${WORKSPACE}/${OUTPUT_NAME%.zip}.bbg-source-contract.json"
readonly BBG_SOURCE_CONTRACT_STAGED="${BUILD_DIR}/${OUTPUT_NAME%.zip}.bbg-source-contract.json"
readonly BBG_RUNTIME_TEMPLATE="${WORKSPACE}/${OUTPUT_NAME%.zip}.bbg-runtime-template.json"
readonly BTF_PATCH_DIR="${WORKSPACE}/.github/actions/btf/patches"
readonly BTF_KABI_PATCH="${BTF_PATCH_DIR}/0001-ANDROID-GKI-rework-the-ANDROID_KABI_USE-macro-to-not.patch"
readonly BTF_LIBBPF_PATCH="${BTF_PATCH_DIR}/0001-libbpf-remove-feature-detection-BTF.patch"
readonly BTF_RESOLVER_PATCH="${BTF_PATCH_DIR}/0002-resolve_btfids-inherit-host-linker-flags.patch"
readonly BTF_XDP_PATCH="${BTF_PATCH_DIR}/0003-btf-emit-xdp-buff.patch"
readonly BTF_ELF_WORD_PATCH="${BTF_PATCH_DIR}/0004-resolve_btfids-elf-word.patch"
readonly BTF_HOST_COMPAT_PATCH="${WORKSPACE}/.github/patches/android12-5.10-resolve-btfids-host-cflags.patch"
readonly FUSE_BPF_BACKPORT_PATCH="${WORKSPACE}/.github/patches/android12-5.10-fuse-bpf-v1.1-backport.patch"
readonly MANIFEST_URL="https://android.googlesource.com/kernel/manifest"
readonly COMMON_URL="https://android.googlesource.com/kernel/common"
readonly RELEASE_RESOLVER="${WORKSPACE}/tools/android12_release_resolver.py"

COMMON_PINNED_SOURCE_HEAD=""
COMMON_DERIVED_BUILD_HEAD=""
KERNELSU_VERSION=""
SUSFS_VERSION=""
BBG_VERSION=""
PAHOLE_VERSION=""
TOOLCHAIN_ARCHIVE_TRANSPORT_SHA256=""
BUILD_CC="clang"
BUILD_CXX="clang++"
CCACHE_INITIAL_STATE="disabled"
NOMOUNT_REPOSITORY=""
NOMOUNT_SOURCE_REF=""
NOMOUNT_COMMIT=""
NOMOUNT_KERNEL_SOURCE_TREE=""
NOMOUNT_MODULE_ASSET_URL=""
NOMOUNT_MODULE_ASSET_SHA256=""

export GIT_TERMINAL_PROMPT=0
export GCM_INTERACTIVE=never
export GIT_ASKPASS=/bin/false

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

stage() {
  printf '\n==> %s\n' "$*"
}

require_file() {
  [[ -f "$1" ]] || die "required file is missing: $1"
}

publish_file_no_clobber() {
  local source="$1"
  local destination="$2"
  python3 - "$source" "$destination" <<'PY'
import hashlib
import os
import pathlib
import stat
import sys

source = pathlib.Path(sys.argv[1])
destination = pathlib.Path(sys.argv[2])
if not source.is_absolute() or not destination.is_absolute():
    raise SystemExit("ERROR: publication paths must be absolute")
try:
    source_path_stat = source.lstat()
    parent_path_stat = destination.parent.lstat()
except OSError as error:
    raise SystemExit(f"ERROR: publication path validation failed: {error}") from error
if not stat.S_ISREG(source_path_stat.st_mode) or source.is_symlink():
    raise SystemExit("ERROR: publication source is not a non-symlink regular file")
if not stat.S_ISDIR(parent_path_stat.st_mode) or destination.parent.is_symlink():
    raise SystemExit("ERROR: publication destination parent is unsafe")

source_fd = None
destination_fd = None
destination_stat = None
created = False
try:
    source_fd = os.open(source, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    opened_source_stat = os.fstat(source_fd)
    if (
        not stat.S_ISREG(opened_source_stat.st_mode)
        or (opened_source_stat.st_dev, opened_source_stat.st_ino)
        != (source_path_stat.st_dev, source_path_stat.st_ino)
    ):
        raise RuntimeError("publication source changed during validation")
    destination_fd = os.open(
        destination,
        os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
    )
    created = True
    destination_stat = os.fstat(destination_fd)
    source_digest = hashlib.sha256()
    copied = 0
    while True:
        block = os.read(source_fd, 1024 * 1024)
        if not block:
            break
        source_digest.update(block)
        view = memoryview(block)
        while view:
            written = os.write(destination_fd, view)
            if written <= 0:
                raise RuntimeError("short publication write")
            copied += written
            view = view[written:]
    if copied != opened_source_stat.st_size:
        raise RuntimeError("publication source size changed during copy")
    os.fchmod(destination_fd, 0o600)
    os.fsync(destination_fd)
    os.lseek(destination_fd, 0, os.SEEK_SET)
    destination_digest = hashlib.sha256()
    while True:
        block = os.read(destination_fd, 1024 * 1024)
        if not block:
            break
        destination_digest.update(block)
    if destination_digest.digest() != source_digest.digest():
        raise RuntimeError("published evidence differs from staged evidence")
    published_path_stat = destination.lstat()
    if (
        (published_path_stat.st_dev, published_path_stat.st_ino)
        != (destination_stat.st_dev, destination_stat.st_ino)
        or not stat.S_ISREG(published_path_stat.st_mode)
        or destination.is_symlink()
    ):
        raise RuntimeError("published evidence path changed during publication")
except (OSError, RuntimeError) as error:
    if created and destination_stat is not None:
        try:
            current = destination.lstat()
            if (current.st_dev, current.st_ino) == (
                destination_stat.st_dev,
                destination_stat.st_ino,
            ):
                destination.unlink()
        except OSError:
            pass
    raise SystemExit(f"ERROR: exclusive evidence publication failed: {error}") from error
finally:
    if destination_fd is not None:
        os.close(destination_fd)
    if source_fd is not None:
        os.close(source_fd)
PY
}

require_dir() {
  [[ -d "$1" ]] || die "required directory is missing: $1"
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "required command is missing: $1"
}

preflight_host_compilers() (
  local probe_dir="" backing_fs

  cleanup_host_compiler_probe() {
    [[ -n "$probe_dir" ]] || return 0
    case "$probe_dir" in
      "${BUILD_DIR}.host-tool-probe."????????)
        rm -rf -- "$probe_dir"
        ;;
      *)
        printf 'ERROR: refusing unsafe host-tool probe cleanup target: %s\n' \
          "$probe_dir" >&2
        return 1
        ;;
    esac
  }
  trap cleanup_host_compiler_probe EXIT

  [[ -x /usr/bin/clang ]] ||
    die "required host compiler is missing or not executable: /usr/bin/clang"
  [[ -x /usr/bin/clang++ ]] ||
    die "required host compiler is missing or not executable: /usr/bin/clang++"
  [[ -x /usr/bin/ld.lld ]] ||
    die "required host linker is missing or not executable: /usr/bin/ld.lld"
  printf '%s  %s\n' "$HOST_CLANG_SHA256" /usr/bin/clang |
    sha256sum --check --status || die "host clang identity mismatch"
  printf '%s  %s\n' "$HOST_CLANGXX_SHA256" /usr/bin/clang++ |
    sha256sum --check --status || die "host clang++ identity mismatch"
  printf '%s  %s\n' "$HOST_LLD_SHA256" /usr/bin/ld.lld |
    sha256sum --check --status || die "host ld.lld identity mismatch"
  [[ "$(/usr/bin/clang --version | sed -n '1p')" == "$HOST_CLANG_VERSION" ]] ||
    die "host clang version mismatch"
  [[ "$(/usr/bin/clang++ --version | sed -n '1p')" == "$HOST_CLANG_VERSION" ]] ||
    die "host clang++ version mismatch"
  [[ "$(/usr/bin/ld.lld --version | sed -n '1p')" == "$HOST_LLD_VERSION" ]] ||
    die "host ld.lld version mismatch"

  probe_dir="$(mktemp -d "${BUILD_DIR}.host-tool-probe.XXXXXXXX")" ||
    die "failed to create disk-backed host-tool probe directory"
  backing_fs="$(findmnt -n -o FSTYPE --target "$probe_dir")" ||
    die "failed to identify host-tool probe backing filesystem"
  case "$backing_fs" in
    ext4|xfs) ;;
    *) die "host-tool probe requires ext4 or xfs backing, found: $backing_fs" ;;
  esac

  printf '%s\n' 'int main(void) { return 0; }' > "$probe_dir/probe.c"
  env PATH=/usr/bin:/bin /usr/bin/clang -fuse-ld=lld --rtlib=compiler-rt \
    "$probe_dir/probe.c" -lelf -o "$probe_dir/probe-c" ||
    die "native host C compile/link probe failed"
  "$probe_dir/probe-c" || die "native host C execute probe failed"

  printf '%s\n' 'int main() { return 0; }' > "$probe_dir/probe.cc"
  env PATH=/usr/bin:/bin /usr/bin/clang++ -fuse-ld=lld --rtlib=compiler-rt \
    "$probe_dir/probe.cc" -o "$probe_dir/probe-cxx" ||
    die "native host C++ compile/link probe failed"
  "$probe_dir/probe-cxx" || die "native host C++ execute probe failed"
)

load_nomount_contract() {
  require_file "$NOMOUNT_CONTRACT"
  require_file "$NOMOUNT_CONTRACT_TOOL"
  python3 "$NOMOUNT_CONTRACT_TOOL" validate "$NOMOUNT_CONTRACT"
  if [[ "$SOURCE_ONLY" == 0 ]]; then
  python3 - "$WORKSPACE" <<'PYTHON'
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(sys.argv[1]) / "tools"))
import refresh_android12_components as refresh
if refresh.calibration_is_stale((pathlib.Path(sys.argv[1]) / "build-gki-5.10.sh").read_text()):
    raise SystemExit("ERROR: build-contract calibration is stale; run the Android12 refresh workflow")
PYTHON
  fi
  local values
  mapfile -t values < <(python3 - "$NOMOUNT_CONTRACT" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
for key in ("repository", "source_ref", "commit", "kernel_source_tree",
            "module_asset_url", "module_asset_sha256"):
    print(data[key])
PY
  )
  [[ "${#values[@]}" == 6 ]] || die "NoMount identity contract is incomplete"
  NOMOUNT_REPOSITORY="${values[0]}"
  NOMOUNT_SOURCE_REF="${values[1]}"
  NOMOUNT_COMMIT="${values[2]}"
  NOMOUNT_KERNEL_SOURCE_TREE="${values[3]}"
  NOMOUNT_MODULE_ASSET_URL="${values[4]}"
  NOMOUNT_MODULE_ASSET_SHA256="${values[5]}"
}

verify_file_sha256() {
  local file="$1"
  local expected="$2"

  require_file "$file"
  printf '%s  %s\n' "$expected" "$file" |
    sha256sum --check --status || die "file SHA-256 mismatch: $file"
}

retry_network() {
  local label="$1"
  shift
  local attempt rc="1"

  for ((attempt = 1; attempt <= MAX_NETWORK_ATTEMPTS; attempt++)); do
    if "$@"; then
      return 0
    else
      rc=$?
    fi
    if (( attempt < MAX_NETWORK_ATTEMPTS )); then
      printf '%s attempt %d/%d failed with status %d; retrying in %ss\n' \
        "$label" "$attempt" "$MAX_NETWORK_ATTEMPTS" "$rc" \
        "$NETWORK_RETRY_DELAY" >&2
      sleep "$NETWORK_RETRY_DELAY"
    else
      printf '%s failed after %d attempts with status %d\n' \
        "$label" "$MAX_NETWORK_ATTEMPTS" "$rc" >&2
    fi
  done
  return "$rc"
}

retry_network_capture() {
  local label="$1"
  shift
  local attempt output rc="1"

  for ((attempt = 1; attempt <= MAX_NETWORK_ATTEMPTS; attempt++)); do
    if output="$("$@")"; then
      printf '%s' "$output"
      return 0
    else
      rc=$?
    fi
    if (( attempt < MAX_NETWORK_ATTEMPTS )); then
      printf '%s attempt %d/%d failed with status %d; retrying in %ss\n' \
        "$label" "$attempt" "$MAX_NETWORK_ATTEMPTS" "$rc" \
        "$NETWORK_RETRY_DELAY" >&2
      sleep "$NETWORK_RETRY_DELAY"
    else
      printf '%s failed after %d attempts with status %d\n' \
        "$label" "$MAX_NETWORK_ATTEMPTS" "$rc" >&2
    fi
  done
  return "$rc"
}

git_clone_once() {
  local target="$1"
  shift

  safe_remove_tree "$target"
  git clone "$@" "$target"
}

clone_repository() {
  local label="$1"
  local target="$2"
  shift 2

  retry_network "$label clone" git_clone_once "$target" "$@"
}

assert_symlink_target() {
  local link="$1"
  local expected_target="$2"
  local label="$3"
  local actual expected

  [[ -L "$link" ]] || die "$label integration is not a symlink: $link"
  actual="$(realpath -e "$link")"
  expected="$(realpath -e "$expected_target")"
  [[ "$actual" == "$expected" ]] ||
    die "$label integration resolves to $actual, expected $expected"
}

assert_git_head() {
  local repository="$1"
  local expected="$2"
  local label="$3"
  local actual

  require_dir "$repository/.git"
  actual="$(git -C "$repository" rev-parse HEAD)"
  [[ "$actual" == "$expected" ]] ||
    die "$label HEAD is $actual, expected $expected"
}

fetch_checkout_assert() {
  local repository="$1"
  local remote="$2"
  local commit="$3"
  local label="$4"

  retry_network "$label fetch" timeout "$INIT_TIMEOUT" \
    git -C "$repository" fetch --force --no-tags "$remote" "$commit"
  git -C "$repository" checkout --detach --force "$commit"
  assert_git_head "$repository" "$commit" "$label"
}

clone_exact_repository() {
  local label="$1"
  local target="$2"
  local repository="$3"
  local commit="$4"

  safe_remove_tree "$target"
  git init -q "$target"
  git -C "$target" remote add origin "$repository"
  fetch_checkout_assert "$target" origin "$commit" "$label"
}

assert_remote_ref_head() {
  local label="$1"
  local repository="$2"
  local ref="$3"
  local expected="$4"
  local response actual resolved_ref extra

  response="$(retry_network_capture "$label live ref lookup" timeout "$INIT_TIMEOUT" \
    git ls-remote --refs "$repository" "$ref" < /dev/null)" ||
    die "$label live ref lookup failed: $ref"
  [[ -n "$response" && "$response" != *$'\n'* ]] ||
    die "$label live ref lookup was absent or ambiguous: $ref"
  read -r actual resolved_ref extra <<<"$response"
  [[ -z "${extra:-}" && "$resolved_ref" == "$ref" &&
      "$actual" =~ ^[0-9a-f]{40}$ ]] ||
    die "$label live ref response was malformed: $ref"
  [[ "$actual" == "$expected" ]] ||
    die "$label pin is stale: $expected; live $ref is $actual"
}

assert_kernel_patches_freshness() {
  local repository="https://github.com/WildKernels/kernel_patches.git"
  local ref="refs/heads/main"
  local response actual resolved_ref extra

  response="$(retry_network_capture "kernel_patches live ref lookup" timeout "$INIT_TIMEOUT" \
    git ls-remote --refs "$repository" "$ref" < /dev/null)" ||
    die "kernel_patches live ref lookup failed: $ref"
  [[ -n "$response" && "$response" != *$'\n'* ]] ||
    die "kernel_patches live ref lookup was absent or ambiguous: $ref"
  read -r actual resolved_ref extra <<<"$response"
  [[ -z "${extra:-}" && "$resolved_ref" == "$ref" &&
      "$actual" =~ ^[0-9a-f]{40}$ ]] ||
    die "kernel_patches live ref response was malformed: $ref"
  if [[ "$actual" != "$KERNEL_PATCHES_COMMIT" ]]; then
    python3 "$KERNEL_PATCHES_FRESHNESS_TOOL" \
      --repository "$repository" --live "$actual" --workspace "$WORKSPACE" --target android12-5.10 ||
      die "kernel_patches semantic freshness failed: retained $KERNEL_PATCHES_COMMIT; live $actual"
  fi
}

assert_kernelsu_freshness() {
  local repository="https://github.com/pershoot/KernelSU-Next.git"
  local integration_ref="refs/heads/dev-susfs"
  local base_ref="refs/heads/dev"
  local integration_response base_response live_integration live_base resolved_ref extra

  integration_response="$(retry_network_capture "KernelSU-Next live ref lookup" \
    timeout "$INIT_TIMEOUT" git ls-remote --refs "$repository" "$integration_ref" < /dev/null)" ||
    die "KernelSU-Next live ref lookup failed: $integration_ref"
  [[ -n "$integration_response" && "$integration_response" != *$'\n'* ]] ||
    die "KernelSU-Next live ref lookup was absent or ambiguous: $integration_ref"
  read -r live_integration resolved_ref extra <<<"$integration_response"
  [[ -z "${extra:-}" && "$resolved_ref" == "$integration_ref" &&
      "$live_integration" =~ ^[0-9a-f]{40}$ ]] ||
    die "KernelSU-Next live ref response was malformed: $integration_ref"

  base_response="$(retry_network_capture "KernelSU-Next-base live ref lookup" \
    timeout "$INIT_TIMEOUT" git ls-remote --refs "$repository" "$base_ref" < /dev/null)" ||
    die "KernelSU-Next-base live ref lookup failed: $base_ref"
  [[ -n "$base_response" && "$base_response" != *$'\n'* ]] ||
    die "KernelSU-Next-base live ref lookup was absent or ambiguous: $base_ref"
  read -r live_base resolved_ref extra <<<"$base_response"
  [[ -z "${extra:-}" && "$resolved_ref" == "$base_ref" &&
      "$live_base" =~ ^[0-9a-f]{40}$ ]] ||
    die "KernelSU-Next-base live ref response was malformed: $base_ref"

  if [[ "$live_integration" != "$KERNELSU_COMMIT" ||
        "$live_base" != "$KERNELSU_BASE_COMMIT" ]]; then
    die "KernelSU refs moved; run the component refresh workflow"
  fi
}

assert_remote_tag_identity() {
  local label="$1"
  local repository="$2"
  local tag_ref="$3"
  local expected_object="$4"
  local expected_commit="$5"
  local response actual resolved_ref extra object="" peeled="" count="0"

  response="$(retry_network_capture "$label tag lookup" timeout "$INIT_TIMEOUT" \
    git ls-remote "$repository" "$tag_ref" "${tag_ref}^{}" < /dev/null)" ||
    die "$label tag lookup failed: $tag_ref"
  while read -r actual resolved_ref extra; do
    [[ -n "$actual" ]] || continue
    count="$((count + 1))"
    [[ -z "${extra:-}" && "$actual" =~ ^[0-9a-f]{40}$ ]] ||
      die "$label tag response was malformed: $tag_ref"
    case "$resolved_ref" in
      "$tag_ref") object="$actual" ;;
      "${tag_ref}^{}") peeled="$actual" ;;
      *) die "$label tag response was malformed: $resolved_ref" ;;
    esac
  done <<<"$response"
  [[ "$count" == "1" || "$count" == "2" ]] ||
    die "$label tag response was malformed: $tag_ref"
  [[ -n "$object" ]] || die "$label tag object is absent: $tag_ref"
  [[ -n "$peeled" ]] || peeled="$object"
  [[ "$object" == "$expected_object" ]] ||
    die "$label tag object moved: $object, expected $expected_object"
  [[ "$peeled" == "$expected_commit" ]] ||
    die "$label tag commit moved: $peeled, expected $expected_commit"
}

assert_selected_lts_head() {
  local response
  require_file "$RELEASE_RESOLVER"
  response="$(retry_network_capture \
    "selected Android 12/5.10 live LTS head lookup" \
    timeout "$INIT_TIMEOUT" git ls-remote --refs \
      "$COMMON_URL" "$SOURCE_BRANCH_REF" < /dev/null)" ||
    die "selected Android 12/5.10 live LTS head lookup failed"
  printf '%s\n' "$response" |
    python3 "$RELEASE_RESOLVER" \
      --expected-branch-ref "$SOURCE_BRANCH_REF" \
      --expected-head "$SELECTED_HEAD_COMMIT" ||
    die "selected Android 12/5.10 live LTS head freshness failed"
}

assert_source_contract() {
  [[ "$SOURCE_MODE" == "pinned-live-lts-head" &&
      "$SOURCE_BRANCH_REF" == "refs/heads/android12-5.10-lts" &&
      "$SELECTED_HEAD_COMMIT" == "d72835a035c6abebc8128a3850df7bac67eee580" &&
      "$SELECTED_KERNEL_VERSION" == "5.10.269" &&
      "$KMI_GENERATION" == "9" ]] ||
    die "selected Android 12/5.10 live LTS source identity changed"
  [[ "$MANIFEST_BRANCH" == "common-android12-5.10-lts" &&
      "$MANIFEST_HEAD" == "f35a23f32bd0f831b07036b5d5e9ac11e715868e" &&
      "$RESOLVED_MANIFEST_SHA256" == "d2aecef180f37c88f7313ce1e2c4a8298bb6c00d577f3855dc1da6bf06f1d865" &&
      "$RESOLVED_MANIFEST_PROJECT_COUNT" == "11" ]] ||
    die "selected Android 12/5.10 resolved manifest identity changed"
  [[ "$PATCHLEVEL_BASELINE_TAG" == "android12-5.10-2026-07_r1" &&
      "$PATCHLEVEL_BASELINE_TAG_REF" == "refs/tags/android12-5.10-2026-07_r1" &&
      "$PATCHLEVEL_BASELINE_TAG_OBJECT" == "4a15a046faa686fdb28a2f85de422e670f8f85ff" &&
      "$PATCHLEVEL_BASELINE_PEELED_COMMIT" == "b14525331e0d5d335b037d6ed17d40424ed47b0a" ]] ||
    die "Android 12/5.10 patchlevel baseline identity changed"
  [[ "$SELECTED_HEAD_COMMIT" != "$PATCHLEVEL_BASELINE_PEELED_COMMIT" ]] ||
    die "selected live LTS head must differ from the patchlevel baseline"
}

assert_latest_component_refs() {
  local phase="$1"
  case "$phase" in
    pre_build|post_compile|pre_package) ;;
    *) die "invalid freshness phase: $phase" ;;
  esac
  stage "fail-closed live component freshness: $phase"
  assert_selected_lts_head
  if [[ "$phase" == "pre_build" ]]; then
    assert_remote_tag_identity patchlevel-baseline "$COMMON_URL" \
      "$PATCHLEVEL_BASELINE_TAG_REF" "$PATCHLEVEL_BASELINE_TAG_OBJECT" \
      "$PATCHLEVEL_BASELINE_PEELED_COMMIT"
    assert_remote_tag_identity pahole "$PAHOLE_REPOSITORY" \
      "$PAHOLE_TAG_REF" "$PAHOLE_TAG_OBJECT" "$PAHOLE_COMMIT"
  fi
  python3 "$WORKSPACE/tools/nomount_refresh.py" --contract "$NOMOUNT_CONTRACT" ||
    die "NoMount consumed-pair freshness failed at $phase"
  assert_kernelsu_freshness
  assert_remote_tag_identity KernelSU-Next-tag https://github.com/pershoot/KernelSU-Next.git \
    "refs/tags/${KERNELSU_TAG}" "$KERNELSU_TAG_OBJECT" "$KERNELSU_TAG_COMMIT"
  python3 "$WORKSPACE/tools/kernelsu_official_freshness.py" \
    --workspace "$WORKSPACE" --family android12 --phase "$phase" \
    --output "$BUILD_DIR/kernelsu-official-freshness.json" ||
    die "KernelSU official consumed-input freshness failed at $phase"
  assert_remote_tag_identity KernelSU-Next-official-tag "$KERNELSU_OFFICIAL_REPOSITORY" \
    "refs/tags/${KERNELSU_TAG}" "$KERNELSU_TAG_OBJECT" "$KERNELSU_TAG_COMMIT"
  python3 "$WORKSPACE/tools/susfs_patch_contract.py" freshness "$WORKSPACE" >/dev/null
  assert_remote_ref_head SUSFS https://gitlab.com/simonpunk/susfs4ksu.git refs/heads/gki-android12-5.10 "$SUSFS_COMMIT"
  assert_kernel_patches_freshness
  assert_remote_ref_head AnyKernel3 https://github.com/WildKernels/AnyKernel3.git refs/heads/gki-2.0 "$ANYKERNEL_COMMIT"
  assert_remote_ref_head Baseband-guard https://github.com/vc-teahouse/Baseband-guard.git refs/heads/main "$BASEBAND_GUARD_COMMIT"
  assert_remote_ref_head Droidspaces-OSS https://github.com/ravindu644/Droidspaces-OSS.git refs/heads/main "$DROIDSPACES_COMMIT"
}

extract_quoted_define() {
  local source_file="$1"
  local define_name="$2"

  require_file "$source_file"
  awk -v wanted="$define_name" '
    $1 == "#define" && $2 == wanted {
      value = $3
      gsub(/^"|"$/, "", value)
      found++
    }
    END {
      if (found != 1 || value == "") {
        exit 1
      }
      print value
    }
  ' "$source_file" || die "unable to derive $define_name from $source_file"
}

safe_remove_tree() {
  local target="$1"
  case "$target" in
    "${BUILD_DIR}"/*)
      rm -rf -- "$target"
      ;;
    *)
      die "refusing to remove path outside build directory: $target"
      ;;
  esac
}

set_config() {
  local key="$1"
  local value="$2"
  local defconfig="${COMMON_DIR}/arch/arm64/configs/gki_defconfig"

  require_file "$defconfig"
  if grep -q "^${key}=" "$defconfig"; then
    sed -i "s|^${key}=.*|${key}=${value}|g" "$defconfig"
  elif grep -q "^# ${key} is not set$" "$defconfig"; then
    sed -i "s|^# ${key} is not set$|${key}=${value}|g" "$defconfig"
  else
    printf '%s=%s\n' "$key" "$value" >> "$defconfig"
  fi

  grep -qxF "${key}=${value}" "$defconfig" ||
    die "failed to set ${key}=${value}"
}

disable_config() {
  local key="$1"
  local defconfig="${COMMON_DIR}/arch/arm64/configs/gki_defconfig"

  require_file "$defconfig"
  if grep -q "^${key}=" "$defconfig"; then
    sed -i "s|^${key}=.*|# ${key} is not set|g" "$defconfig"
  elif ! grep -q "^# ${key} is not set$" "$defconfig"; then
    printf '# %s is not set\n' "$key" >> "$defconfig"
  fi

  grep -qxF "# ${key} is not set" "$defconfig" ||
    die "failed to disable $key"
  if grep -q "^${key}=" "$defconfig"; then
    die "$key remains enabled"
  fi
}

apply_config_list() {
  local line key value
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="$(printf '%s' "$line" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
    [[ -z "$line" || "$line" == \#* ]] && continue
    if [[ "$line" == *=* ]]; then
      key="${line%%=*}"
      value="${line#*=}"
    else
      key="$line"
      value="y"
    fi
    set_config "$key" "$value"
  done
}

apply_patch_required() {
  local patch_file="$1"
  shift
  require_file "$patch_file"
  patch --batch --forward "$@" < "$patch_file"
}

assert_no_rejects() {
  local reject=""
  if IFS= read -r reject < <(find "$BUILD_DIR" -type f -name '*.rej' -print -quit); then
    die "patch reject found: $reject"
  fi
}

assert_config_enabled() {
  local config_file="$1"
  local key="$2"
  grep -qxF "${key}=y" "$config_file" ||
    die "${key}=y is missing from $config_file"
}

assert_config_disabled() {
  local config_file="$1"
  local key="$2"
  if grep -q "^${key}=" "$config_file"; then
    die "$key is enabled in $config_file"
  fi
}

assert_config_explicitly_disabled() {
  local config_file="$1"
  local key="$2"
  grep -qxF "# ${key} is not set" "$config_file" ||
    die "$key is not explicitly disabled in $config_file"
}

assert_config_value() {
  local config_file="$1"
  local key="$2"
  local value="$3"
  grep -qxF "${key}=${value}" "$config_file" ||
    die "${key}=${value} is missing from $config_file"
}

assert_config_oracle() {
  local config_file="$1"
  require_file "$config_file"

  assert_config_enabled "$config_file" CONFIG_USER_NS
  assert_config_enabled "$config_file" CONFIG_NOMOUNT
  assert_config_enabled "$config_file" CONFIG_NTSYNC
  assert_config_enabled "$config_file" CONFIG_FUSE_FS
  assert_config_enabled "$config_file" CONFIG_BPF_SYSCALL
  assert_config_enabled "$config_file" CONFIG_FUSE_BPF
  assert_config_enabled "$config_file" CONFIG_TCP_CONG_BBR
  assert_config_enabled "$config_file" CONFIG_TCP_CONG_BBR3
  assert_config_explicitly_disabled "$config_file" CONFIG_DEFAULT_BBR
  assert_config_enabled "$config_file" CONFIG_DEFAULT_BBR3
  assert_config_value "$config_file" CONFIG_DEFAULT_TCP_CONG '"bbr3"'
  assert_config_enabled "$config_file" CONFIG_KSU
  assert_config_enabled "$config_file" CONFIG_KSU_SUSFS
  assert_config_enabled "$config_file" CONFIG_KSU_SUSFS_OPEN_REDIRECT
  assert_config_enabled "$config_file" CONFIG_BBG
  assert_config_enabled "$config_file" CONFIG_DEBUG_INFO_BTF
  assert_config_enabled "$config_file" CONFIG_CIFS_XATTR
}

setup_build_environment() {
  stage "r7 setup-build-environment"
  mkdir -p "$KERNEL_DIR" "$REPO_DIR"

  local git_config="${BUILD_DIR}/gitconfig"
  git config --file "$git_config" user.name "github-actions[bot]"
  git config --file "$git_config" user.email "github-actions[bot]@users.noreply.github.com"
  export GIT_CONFIG_GLOBAL="$git_config"

  retry_network "repo launcher download" \
    curl --fail --location --silent --show-error \
      https://storage.googleapis.com/git-repo-downloads/repo \
      --output "$REPO_BIN"
  chmod +x "$REPO_BIN"

  clone_repository kernel_patches "$KERNEL_PATCHES_DIR" \
    https://github.com/WildKernels/kernel_patches.git
  clone_repository AnyKernel3 "$ANYKERNEL_DIR" \
    --branch gki-2.0 --single-branch \
    https://github.com/WildKernels/AnyKernel3.git

  require_dir "$KERNEL_PATCHES_DIR/.git"
  require_dir "$ANYKERNEL_DIR/.git"
  fetch_checkout_assert "$KERNEL_PATCHES_DIR" origin \
    "$KERNEL_PATCHES_COMMIT" kernel_patches
  fetch_checkout_assert "$ANYKERNEL_DIR" origin \
    "$ANYKERNEL_COMMIT" AnyKernel3
}

seed_kernel_source() {
  stage "seed kernel source cache"
  require_dir "$CACHE_DIR"
  require_file "$CACHE_DIR/common/Makefile"
  rsync -a --delete "$CACHE_DIR/" "$KERNEL_DIR/"

  safe_remove_tree "$KERNEL_DIR/out"
  safe_remove_tree "$KERNEL_DIR/common/out"
  safe_remove_tree "$KERNEL_DIR/KernelSU-Next"
  safe_remove_tree "$KERNEL_DIR/Baseband-guard"
  safe_remove_tree "$KERNEL_DIR/Droidspaces-OSS"
  safe_remove_tree "$KERNEL_DIR/susfs4ksu"
}

install_pinned_manifest() {
  local manifest=".repo/manifests/default.xml"
  require_file "$PINNED_MANIFEST"
  [[ "$(sha256sum "$PINNED_MANIFEST" | awk '{print $1}')" == \
      "$RESOLVED_MANIFEST_SHA256" ]] ||
    die "pinned resolved manifest SHA-256 mismatch"
  PINNED_MANIFEST_PATH="$PINNED_MANIFEST" \
  EXPECTED_PROJECT_COUNT="$RESOLVED_MANIFEST_PROJECT_COUNT" \
  EXPECTED_COMMON_COMMIT="$SELECTED_HEAD_COMMIT" \
  EXPECTED_COMMON_BRANCH="${SOURCE_BRANCH_REF#refs/heads/}" \
  EXPECTED_MANIFEST_BRANCH="$MANIFEST_BRANCH" \
    python3 <<'PY'
import os
import re
import xml.etree.ElementTree as ET

root = ET.parse(os.environ["PINNED_MANIFEST_PATH"]).getroot()
projects = list(root.iter("project"))
expected_count = int(os.environ["EXPECTED_PROJECT_COUNT"])
if len(projects) != expected_count:
    raise SystemExit(
        f"manifest project count mismatch: {len(projects)} != {expected_count}"
    )
for project in projects:
    revision = project.get("revision")
    if re.fullmatch(r"[0-9a-f]{40}", revision or "") is None:
        raise SystemExit(f"non-immutable manifest revision: {revision}")
common = [
    project
    for project in projects
    if project.get("name") == "kernel/common" and project.get("path") == "common"
]
if len(common) != 1:
    raise SystemExit(f"manifest has {len(common)} kernel/common projects, expected 1")
expected_commit = os.environ["EXPECTED_COMMON_COMMIT"]
expected_branch = os.environ["EXPECTED_COMMON_BRANCH"]
if (
    common[0].get("revision") != expected_commit
    or common[0].get("upstream") != expected_branch
    or common[0].get("dest-branch") != expected_branch
):
    raise SystemExit("kernel/common resolved manifest identity mismatch")
superprojects = list(root.iter("superproject"))
if len(superprojects) != 1 or superprojects[0].get("revision") != os.environ["EXPECTED_MANIFEST_BRANCH"]:
    raise SystemExit("manifest superproject branch identity mismatch")
PY
  cp "$PINNED_MANIFEST" "$manifest"
  cmp -s "$PINNED_MANIFEST" "$manifest" ||
    die "failed to install pinned resolved manifest"
}

verify_resolved_manifest_checkout() {
  PINNED_MANIFEST_PATH="$PINNED_MANIFEST" \
  KERNEL_ROOT="$KERNEL_DIR" \
  EXPECTED_PROJECT_COUNT="$RESOLVED_MANIFEST_PROJECT_COUNT" \
    python3 <<'PY'
import os
import pathlib
import subprocess
import xml.etree.ElementTree as ET

projects = list(ET.parse(os.environ["PINNED_MANIFEST_PATH"]).getroot().iter("project"))
expected_count = int(os.environ["EXPECTED_PROJECT_COUNT"])
if len(projects) != expected_count:
    raise SystemExit("resolved manifest project count changed")
root = pathlib.Path(os.environ["KERNEL_ROOT"])
for project in projects:
    name = project.get("name")
    path = root / (project.get("path") or name)
    expected = project.get("revision")
    actual = subprocess.check_output(
        ["git", "-C", str(path), "rev-parse", "HEAD"], text=True
    ).strip()
    if actual != expected:
        raise SystemExit(
            f"resolved project checkout mismatch: {name}: {actual} != {expected}"
        )
PY
}

initialize_manifest() {
  timeout "$INIT_TIMEOUT" "$REPO_BIN" init \
    --no-clone-bundle \
    -u "$MANIFEST_URL" \
    -b "$MANIFEST_BRANCH" \
    --depth=1 \
    --config-name < /dev/null
  assert_git_head "$KERNEL_DIR/.repo/manifests" "$MANIFEST_HEAD" kernel/manifest
  install_pinned_manifest
}

sync_kernel_source() {
  stage "r7 download-kernel with bounded, fail-closed sync"
  local attempt rc
  local synced="false"

  cd "$KERNEL_DIR"
  for ((attempt = 1; attempt <= MAX_SYNC_ATTEMPTS; attempt++)); do
    printf 'repo sync attempt %d/%d\n' "$attempt" "$MAX_SYNC_ATTEMPTS"
    if (( attempt > 1 )); then
      safe_remove_tree "$KERNEL_DIR/.repo"
    fi

    if initialize_manifest; then
      if timeout "$SYNC_TIMEOUT" "$REPO_BIN" sync \
        -c \
        --current-branch \
        --no-clone-bundle \
        --no-tags \
        --force-sync \
        --force-checkout \
        --jobs-checkout=4 \
        -j4 < /dev/null; then
        synced="true"
        break
      else
        rc=$?
      fi
    else
      rc=$?
    fi

    printf 'repo init/sync attempt %d failed with status %d\n' "$attempt" "$rc" >&2
    if (( attempt < MAX_SYNC_ATTEMPTS )); then
      sleep "$SYNC_RETRY_DELAY"
    fi
  done

  [[ "$synced" == "true" ]] ||
    die "repo sync failed after ${MAX_SYNC_ATTEMPTS} bounded attempts"
  verify_resolved_manifest_checkout
}

pin_common_head() {
  stage "pin audited kernel/common selected live LTS head"
  require_dir "$COMMON_DIR/.git"

  assert_git_head "$COMMON_DIR" "$SELECTED_HEAD_COMMIT" kernel/common
  git -C "$COMMON_DIR" clean -ffdqx

  assert_git_head "$COMMON_DIR" "$SELECTED_HEAD_COMMIT" kernel/common
  COMMON_PINNED_SOURCE_HEAD="$(git -C "$COMMON_DIR" rev-parse HEAD)"
  [[ "$COMMON_PINNED_SOURCE_HEAD" == "$SELECTED_HEAD_COMMIT" ]] ||
    die "recorded kernel/common source commit is not the selected live LTS head"
  [[ -z "$(git -C "$COMMON_DIR" status --porcelain)" ]] ||
    die "kernel/common is not clean immediately after pinning"
}

set_fixed_timestamp() {
  stage "set fixed build timestamp"
  local computed_epoch fixed_git_date source_epoch
  local git_author_epoch git_committer_epoch kbuild_epoch
  computed_epoch="$(date -u -d "$FIXED_BUILD_DATE" +%s)"
  [[ "$computed_epoch" == "$FIXED_SOURCE_DATE_EPOCH" ]] ||
    die "fixed timestamp epoch mismatch"
  source_epoch="$(git -C "$COMMON_DIR" show -s --format=%ct "$SELECTED_HEAD_COMMIT")"
  [[ "$source_epoch" == "$FIXED_SOURCE_DATE_EPOCH" ]] ||
    die "selected kernel/common commit epoch does not match the fixed source epoch"

  export SOURCE_DATE_EPOCH="$FIXED_SOURCE_DATE_EPOCH"
  export KBUILD_BUILD_USER=build-user KBUILD_BUILD_HOST=build-host
  export KBUILD_BUILD_TIMESTAMP
  KBUILD_BUILD_TIMESTAMP="$(date -u -d "@${SOURCE_DATE_EPOCH}" \
    '+%a %b %d %H:%M:%S UTC %Y')"
  fixed_git_date="$(date -u -d "@${SOURCE_DATE_EPOCH}" '+%Y-%m-%dT%H:%M:%SZ')"
  export GIT_AUTHOR_DATE="$fixed_git_date"
  export GIT_COMMITTER_DATE="$fixed_git_date"

  kbuild_epoch="$(date -u -d "$KBUILD_BUILD_TIMESTAMP" +%s)"
  git_author_epoch="$(date -u -d "$GIT_AUTHOR_DATE" +%s)"
  git_committer_epoch="$(date -u -d "$GIT_COMMITTER_DATE" +%s)"
  [[ "$source_epoch" == "$computed_epoch" &&
      "$computed_epoch" == "$FIXED_SOURCE_DATE_EPOCH" &&
      "$FIXED_SOURCE_DATE_EPOCH" == "$SOURCE_DATE_EPOCH" &&
      "$SOURCE_DATE_EPOCH" == "$kbuild_epoch" &&
      "$kbuild_epoch" == "$git_author_epoch" &&
      "$git_author_epoch" == "$git_committer_epoch" ]] ||
    die "selected source and build timestamp bindings diverged"
}

extract_and_assert_target() {
  stage "r7 extract-sublevel-file-name"
  local actual_version actual_patchlevel actual_sublevel
  actual_version="$(awk '/^VERSION = / {print $3; exit}' "$COMMON_DIR/Makefile")"
  actual_patchlevel="$(awk '/^PATCHLEVEL = / {print $3; exit}' "$COMMON_DIR/Makefile")"
  actual_sublevel="$(awk '/^SUBLEVEL = / {print $3; exit}' "$COMMON_DIR/Makefile")"
  [[ "${actual_version}.${actual_patchlevel}.${actual_sublevel}" == "$SELECTED_KERNEL_VERSION" ]] ||
    die "selected common head is not Linux $SELECTED_KERNEL_VERSION"
  grep -qxF "KMI_GENERATION=${KMI_GENERATION}" "$COMMON_DIR/build.config.common" ||
    die "selected common head is not KMI generation $KMI_GENERATION"
}

apply_kernel_fixes() {
  stage "WildKernels Android 12/5.10 BTF kernel fixes"
  (
    cd "$COMMON_DIR"
    apply_patch_required "$BTF_LIBBPF_PATCH" -p1
    apply_patch_required "$BTF_RESOLVER_PATCH" -p1
    apply_patch_required "$BTF_HOST_COMPAT_PATCH" -p1
    if [[ "$SUBLEVEL" == "43" ]]; then
      apply_patch_required "$BTF_KABI_PATCH" -p1
    fi
  )

  grep -Fq '$(MAKE) -C $(SUBCMD_SRC) EXTRA_CFLAGS="$(CFLAGS)" OUTPUT=$(abspath $(dir $@))/ $(abspath $@)' \
    "$COMMON_DIR/tools/bpf/resolve_btfids/Makefile" ||
    die "resolve_btfids subcmd host CFLAGS propagation fix was not applied"
  grep -Fq '$(MAKE) $(submake_extras) -C $(LIBBPF_SRC)' \
    "$COMMON_DIR/tools/bpf/resolve_btfids/Makefile" ||
    die "resolve_btfids libbpf host CFLAGS propagation fix was not applied"
  grep -Fq 'EXTRA_CFLAGS="$(CFLAGS)" $(abspath $@)' \
    "$COMMON_DIR/tools/bpf/resolve_btfids/Makefile" ||
    die "resolve_btfids libbpf host CFLAGS propagation fix was not applied"
  grep -Fq 'LDFLAGS := $(KBUILD_HOSTLDFLAGS)' \
    "$COMMON_DIR/tools/bpf/resolve_btfids/Makefile" ||
    die "resolve_btfids host LDFLAGS propagation fix was not applied"
  grep -Fq -- '-std=gnu11' "$COMMON_DIR/tools/bpf/resolve_btfids/Makefile" ||
    die "resolve_btfids gnu11 fix was not applied"
  if grep -Fq 'FEATURE_USER = .libbpf' "$COMMON_DIR/tools/lib/bpf/Makefile"; then
    die "libbpf feature detection remains enabled"
  fi
}

kernel_su_official_sync_commit() {
  local repository="$1"
  local official_url base_commit

  official_url="$(git -C "$repository" remote get-url official)"
  [[ "$official_url" == "$KERNELSU_OFFICIAL_REPOSITORY" ]] ||
    die "KernelSU official remote URL changed: $official_url"
  base_commit="$(git -C "$repository" merge-base HEAD \
    "refs/remotes/official/${KERNELSU_OFFICIAL_BRANCH}")"
  git -C "$repository" rev-parse "${base_commit}^{commit}"
}

kernelsu_setup_once() {
  (
    cd "$KERNEL_DIR"
    bash "$KERNELSU_SETUP_SCRIPT" --cleanup || true
    bash "$KERNELSU_SETUP_SCRIPT" dev-susfs
  )
}

setup_kernelsu() {
  stage "r7 kernelsu"
  retry_network "KernelSU setup script download" \
    curl --fail --location --silent --show-error \
      "https://raw.githubusercontent.com/pershoot/KernelSU-Next/${KERNELSU_COMMIT}/kernel/setup.sh" \
      --output "$KERNELSU_SETUP_SCRIPT"
  verify_file_sha256 "$KERNELSU_SETUP_SCRIPT" "$KERNELSU_SETUP_SHA256"
  retry_network "KernelSU setup" kernelsu_setup_once

  require_dir "$KERNEL_DIR/KernelSU-Next/.git"
  fetch_checkout_assert "$KERNEL_DIR/KernelSU-Next" origin \
    "$KERNELSU_COMMIT" KernelSU-Next
  assert_symlink_target "$COMMON_DIR/drivers/kernelsu" \
    "$KERNEL_DIR/KernelSU-Next/kernel" KernelSU-Next

  local repository base_commit commits_count ksu_version ksu_tag tag_ref
  repository="$KERNEL_DIR/KernelSU-Next"
  while IFS= read -r tag_ref; do
    git -C "$repository" update-ref -d "$tag_ref"
  done < <(git -C "$repository" for-each-ref --format="%(refname)" refs/tags)
  git -C "$repository" remote remove official 2>/dev/null || true
  git -C "$repository" remote add official "$KERNELSU_OFFICIAL_REPOSITORY"
  retry_network "KernelSU official tag commit fetch" git -C "$repository" fetch \
    --force --no-tags official "$KERNELSU_TAG_COMMIT"
  git -C "$repository" update-ref "refs/tags/${KERNELSU_TAG}" "$KERNELSU_TAG_COMMIT"
  retry_network "KernelSU official sync commit fetch" git -C "$repository" fetch \
    --force --no-tags official "$KERNELSU_BASE_COMMIT"
  git -C "$repository" update-ref \
    "refs/remotes/official/${KERNELSU_OFFICIAL_BRANCH}" "$KERNELSU_BASE_COMMIT"
  base_commit="$(kernel_su_official_sync_commit "$repository")"
  [[ "$base_commit" == "$KERNELSU_BASE_COMMIT" ]] ||
    die "KernelSU version base is $base_commit, expected $KERNELSU_BASE_COMMIT"
  ksu_tag="$(git -C "$repository" describe --tags --abbrev=0 "$base_commit")"
  [[ "$ksu_tag" == "$KERNELSU_TAG" ]] ||
    die "KernelSU version tag is $ksu_tag, expected $KERNELSU_TAG"
  commits_count="$(git -C "$repository" rev-list --count "$base_commit")"
  ksu_version="$((30000 + commits_count))"
  [[ "$ksu_version" == "$EXPECTED_KERNELSU_VERSION" ]] ||
    die "KernelSU version is $ksu_version, expected $EXPECTED_KERNELSU_VERSION"

  local kbuild="${KERNEL_DIR}/KernelSU-Next/kernel/Kbuild"
  require_file "$kbuild"
  grep -qxF 'KSU_VERSION_FALLBACK := 1' "$kbuild" ||
    die "KernelSU version fallback pattern is absent"
  sed -i \
    "s/^KSU_VERSION_FALLBACK := 1$/KSU_VERSION_FALLBACK := ${ksu_version}/" \
    "$kbuild"
  grep -qxF 'KSU_VERSION_TAG_FALLBACK := v0.0.1' "$kbuild" ||
    die "KernelSU tag fallback pattern is absent"
  sed -i \
    "s/^KSU_VERSION_TAG_FALLBACK := v0.0.1$/KSU_VERSION_TAG_FALLBACK := ${KERNELSU_TAG}/" \
    "$kbuild"
  KERNELSU_VERSION="$ksu_version"
  python3 "$WORKSPACE/tools/kernelsu_kbuild_context.py" adapt \
    "$BUILD_DIR" "$KERNELSU_COMMIT" "$KERNELSU_VERSION" "$KERNELSU_TAG"

  python3 "$WORKSPACE/tools/selinux_hide_compat.py" --linkage \
    "$KERNEL_DIR/KernelSU-Next/kernel/feature/selinux_hide.c"
  set_config CONFIG_KSU y
}

setup_susfs() {
  stage "r7 susfs"
  clone_repository SUSFS "$SUSFS_DIR" \
    --branch "gki-${TARGET_VERSION}" --single-branch \
    https://gitlab.com/simonpunk/susfs4ksu.git
  fetch_checkout_assert "$SUSFS_DIR" origin "$SUSFS_COMMIT" SUSFS
  (
    cd "$SUSFS_DIR"
    python3 "$WORKSPACE/tools/susfs_patch_contract.py" apply "$WORKSPACE" "$SUSFS_DIR"
  )

  apply_config_list <<'CONFIGS'
CONFIG_KSU_SUSFS=y
CONFIG_KSU_SUSFS_SUS_PATH=y
CONFIG_KSU_SUSFS_SUS_MOUNT=y
CONFIG_KSU_SUSFS_SUS_KSTAT=y
CONFIG_KSU_SUSFS_SPOOF_UNAME=y
CONFIG_KSU_SUSFS_ENABLE_LOG=y
CONFIG_KSU_SUSFS_HIDE_KSU_SUSFS_SYMBOLS=y
CONFIG_KSU_SUSFS_SPOOF_CMDLINE_OR_BOOTCONFIG=y
CONFIG_KSU_SUSFS_OPEN_REDIRECT=y
CONFIG_KSU_SUSFS_SUS_MAP=y
CONFIGS

  cp "$SUSFS_DIR"/kernel_patches/fs/* "$COMMON_DIR/fs/"
  cp "$SUSFS_DIR"/kernel_patches/include/linux/* "$COMMON_DIR/include/linux/"
  cmp -s "$SUSFS_DIR/kernel_patches/include/linux/susfs.h" \
    "$COMMON_DIR/include/linux/susfs.h" ||
    die "integrated SUSFS version header differs from pinned source"
  SUSFS_VERSION="$(extract_quoted_define \
    "$COMMON_DIR/include/linux/susfs.h" SUSFS_VERSION)"
  cp "$SUSFS_DIR/kernel_patches/50_add_susfs_in_gki-${TARGET_VERSION}.patch" \
    "$COMMON_DIR/"
  (
    cd "$COMMON_DIR"
    apply_patch_required "50_add_susfs_in_gki-${TARGET_VERSION}.patch" -p1
    require_file fs/namei.c
    grep -Fq 'set_nameidata(nd, old_dfd, fake_filename)' fs/namei.c ||
      die "required android12-5.10 set_nameidata form is absent"
  )
  python3 "$WORKSPACE/tools/susfs_statfs_context.py" adapt \
    "$BUILD_DIR" "$SUSFS_COMMIT" "$SELECTED_HEAD_COMMIT"
  python3 "$WORKSPACE/tools/susfs_read_context.py" adapt \
    "$BUILD_DIR" "$SUSFS_COMMIT" "$SELECTED_HEAD_COMMIT" "$KERNELSU_COMMIT"
  require_file "$COMMON_DIR/fs/susfs.c"
  grep -Fq 'SUSFS_BUILD_IDENTITY=' "$COMMON_DIR/fs/susfs.c" &&
    die "SUSFS compiled identity marker already exists"
  printf '%s\n' \
    '' \
    '/* Local read-only build identity; no exported symbol or KMI surface. */' \
    'static const char susfs_build_identity[] __attribute__((used)) =' \
    '    "SUSFS_BUILD_IDENTITY=" SUSFS_VERSION;' \
    >> "$COMMON_DIR/fs/susfs.c"
}

setup_nomount() {
  stage "NoMount exact dev snapshot built-in source integration"
  clone_exact_repository NoMount "$NOMOUNT_DIR" \
    "$NOMOUNT_REPOSITORY" "$NOMOUNT_COMMIT"

  ln -sfn "$(realpath --relative-to="$COMMON_DIR/fs" "$NOMOUNT_DIR/kernel/src")" \
    "$COMMON_DIR/fs/nomount"
  local make_entry='obj-$(CONFIG_NOMOUNT) += nomount/'
  local kconfig_entry='source "fs/nomount/Kconfig"'
  grep -Fqx "$make_entry" "$COMMON_DIR/fs/Makefile" ||
    printf '\n%s\n' "$make_entry" >> "$COMMON_DIR/fs/Makefile"
  python3 - "$COMMON_DIR/fs/Kconfig" "$kconfig_entry" <<'PY'
import pathlib, sys
path = pathlib.Path(sys.argv[1])
entry = sys.argv[2]
lines = path.read_text().splitlines()
if entry not in lines:
    indexes = [index for index, line in enumerate(lines) if line.strip() == "endmenu"]
    if not indexes:
        raise SystemExit("fs/Kconfig has no endmenu insertion boundary")
    lines.insert(indexes[-1], entry)
    path.write_text("\n".join(lines) + "\n")
PY
  apply_config_list <<'CONFIGS'
CONFIG_NOMOUNT=y
CONFIGS
  # WildKernels 29c6aaa7: OPEN_REDIRECT is enabled alongside NoMount.
  set_config CONFIG_KSU_SUSFS_OPEN_REDIRECT y
  python3 "$NOMOUNT_CONTRACT_TOOL" verify-source \
    "$NOMOUNT_CONTRACT" "$NOMOUNT_DIR" "$COMMON_DIR"
}

baseband_guard_setup_once() {
  (
    cd "$KERNEL_DIR"
    bash "$BASEBAND_GUARD_SETUP_SCRIPT" --cleanup || true
    bash "$BASEBAND_GUARD_SETUP_SCRIPT"
  )
}

setup_bbg() {
  stage "r7 bbg"
  retry_network "Baseband-guard setup script download" \
    curl --fail --location --silent --show-error \
      "https://raw.githubusercontent.com/vc-teahouse/Baseband-guard/${BASEBAND_GUARD_COMMIT}/setup.sh" \
      --output "$BASEBAND_GUARD_SETUP_SCRIPT"
  verify_file_sha256 "$BASEBAND_GUARD_SETUP_SCRIPT" \
    "$BASEBAND_GUARD_SETUP_SHA256"
  retry_network "Baseband-guard setup" baseband_guard_setup_once
  require_dir "$KERNEL_DIR/Baseband-guard"
  fetch_checkout_assert "$KERNEL_DIR/Baseband-guard" origin \
    "$BASEBAND_GUARD_COMMIT" Baseband-guard
  assert_symlink_target "$COMMON_DIR/security/baseband-guard" \
    "$KERNEL_DIR/Baseband-guard" Baseband-guard
  grep -Fq 'ccflags-y += -DBBG_VERSION=\"$(COMMIT_SHA)\"' \
    "$KERNEL_DIR/Baseband-guard/Makefile" ||
    die "Baseband-guard embedded version derivation is absent"
  BBG_VERSION="$(git -C "$KERNEL_DIR/Baseband-guard" rev-parse --short=8 HEAD)"
  [[ "$BBG_VERSION" == "${BASEBAND_GUARD_COMMIT:0:8}" ]] ||
    die "Baseband-guard embedded version identity does not match its pin"
  python3 "$BBG_CONTRACT_TOOL" verify-source \
    "$KERNEL_DIR/Baseband-guard" "$BASEBAND_GUARD_COMMIT" \
    "$BBG_SOURCE_CONTRACT_STAGED"

  local security_kconfig="${COMMON_DIR}/security/Kconfig"
  require_file "$security_kconfig"
  sed -i \
    '/^config LSM$/,/^help$/{ /^[[:space:]]*default/ { /baseband_guard/! s/selinux/selinux,baseband_guard/ } }' \
    "$security_kconfig"
  grep -q baseband_guard "$security_kconfig" ||
    die "Baseband Guard was not added to security/Kconfig"
  set_config CONFIG_BBG y
}

setup_networking() {
  stage "r7 networking including BBRv3"
  apply_config_list <<'CONFIGS'
CONFIG_IP_SET=y
CONFIG_IP_SET_MAX=65534
CONFIG_IP_SET_BITMAP_IP=y
CONFIG_IP_SET_BITMAP_IPMAC=y
CONFIG_IP_SET_BITMAP_PORT=y
CONFIG_IP_SET_HASH_IP=y
CONFIG_IP_SET_HASH_IPMARK=y
CONFIG_IP_SET_HASH_IPPORT=y
CONFIG_IP_SET_HASH_IPPORTIP=y
CONFIG_IP_SET_HASH_IPPORTNET=y
CONFIG_IP_SET_HASH_IPMAC=y
CONFIG_IP_SET_HASH_MAC=y
CONFIG_IP_SET_HASH_NETPORTNET=y
CONFIG_IP_SET_HASH_NET=y
CONFIG_IP_SET_HASH_NETNET=y
CONFIG_IP_SET_HASH_NETPORT=y
CONFIG_IP_SET_HASH_NETIFACE=y
CONFIG_IP_SET_LIST_SET=y
CONFIG_NETFILTER_XT_MATCH_ADDRTYPE=y
CONFIG_NETFILTER_XT_SET=y
CONFIG_NETFILTER_XT_TARGET_LOG=y
CONFIG_NETFILTER_XT_MATCH_RECENT=y
CONFIG_IP6_NF_NAT=y
CONFIG_IP6_NF_TARGET_MASQUERADE=y
CONFIG_TCP_CONG_ADVANCED=y
CONFIG_TCP_CONG_BBR=y
CONFIG_TCP_CONG_CUBIC=y
CONFIG_TCP_CONG_BIC=y
CONFIG_TCP_CONG_WESTWOOD=y
CONFIG_TCP_CONG_HTCP=y
CONFIG_NET_SCH_FQ=y
CONFIG_NET_SCH_FQ_CODEL=y
CONFIG_NET_SCH_CAKE=y
CONFIG_NET_ACT_CONNMARK=y
CONFIG_IP_NF_TARGET_TTL=y
CONFIG_IP6_NF_TARGET_HL=y
CONFIG_IP6_NF_MATCH_HL=y
CONFIG_WIREGUARD=y
CONFIGS

  local ipset_core="${COMMON_DIR}/net/netfilter/ipset/ip_set_core.c"
  require_file "$ipset_core"
  grep -q CONFIG_IP_SET_MAX "$ipset_core" ||
    die "CONFIG_IP_SET_MAX source pattern is absent"
  sed -i 's/CONFIG_IP_SET_MAX/65534/g' "$ipset_core"
  if grep -q CONFIG_IP_SET_MAX "$ipset_core"; then
    die "CONFIG_IP_SET_MAX source replacement failed"
  fi

  (
    cd "$COMMON_DIR"
    apply_patch_required \
      "$KERNEL_PATCHES_DIR/common/bbrv3/0001-net-tcp-backport-BBRv3-to-android12-5.10.patch" \
      -p1
    if ! grep -qF 'int proc_dou8vec_minmax(' include/linux/sysctl.h; then
      apply_patch_required \
        "$KERNEL_PATCHES_DIR/common/bbrv3/sysctl_add_proc_dou8vec_minmax.patch" \
        -p1
      apply_patch_required \
        "$KERNEL_PATCHES_DIR/common/bbrv3/sysctl_fix_data-races_in_proc_dou8vec_minmax.patch" \
        -p1
    fi
  )
  set_config CONFIG_TCP_CONG_BBR3 y
  disable_config CONFIG_DEFAULT_BBR
  set_config CONFIG_DEFAULT_BBR3 y
  set_config CONFIG_DEFAULT_TCP_CONG '"bbr3"'

  apply_config_list <<'CONFIGS'
CONFIG_CIFS=y
CONFIG_NETWORK_FILESYSTEMS=y
CONFIG_NETFS_SUPPORT=y
CONFIG_KEYS=y
CONFIG_CIFS_XATTR=y
CONFIG_CIFS_POSIX=y
CONFIGS
}

setup_droidspaces() {
  stage "r7 droidspaces"
  clone_repository Droidspaces-OSS "$DROIDSPACES_DIR" --depth=1 \
    https://github.com/ravindu644/Droidspaces-OSS.git
  fetch_checkout_assert "$DROIDSPACES_DIR" origin \
    "$DROIDSPACES_COMMIT" Droidspaces-OSS

  local patch_one="001.GKI-below-6.12-fix_sysvipc_kabi_6_7_8.patch"
  local patch_two="002.5.10_or_lower_use_android_abi_padding_for_posix_mqueue.patch"
  local patch_root="${DROIDSPACES_DIR}/Documentation/resources/kernel-patches/GKI/below-kernel-6.12"
  cp "${patch_root}/${patch_one}" "$COMMON_DIR/"
  cp "${patch_root}/${patch_two}" "$COMMON_DIR/"
  (
    cd "$COMMON_DIR"
    apply_patch_required "$patch_one" -p1
    apply_patch_required "$patch_two" -p1
  )

  apply_config_list <<'CONFIGS'
CONFIG_PID_NS=y
CONFIG_USER_NS=y
CONFIG_SYSVIPC=y
CONFIG_POSIX_MQUEUE=y
CONFIG_IPC_NS=y
CONFIG_DEVTMPFS=y
CONFIG_BINFMT_MISC=y
CONFIG_BINFMT_SCRIPT=y
CONFIG_BINFMT_ELF=y
CONFIGS
}

setup_ntsync() {
  stage "Wild FULL NTSync for android12-5.10"
  local compat_patch="${KERNEL_PATCHES_DIR}/common/ntsync/ntsync_compat_android12-5.10.patch"
  local base_patch="${KERNEL_PATCHES_DIR}/common/ntsync/ntsync_base.patch"

  (
    cd "$COMMON_DIR"
    apply_patch_required "$compat_patch" -p1
    apply_patch_required "$base_patch" -p1
  )
  require_file "$COMMON_DIR/drivers/misc/ntsync.c"
  require_file "$COMMON_DIR/include/uapi/linux/ntsync.h"
  grep -Fq "config NTSYNC" "$COMMON_DIR/drivers/misc/Kconfig" ||
    die "NTSync Kconfig symbol is absent after the pinned backport"
  grep -Fq 'obj-$(CONFIG_NTSYNC)' "$COMMON_DIR/drivers/misc/Makefile" ||
    die "NTSync build path is absent after the pinned backport"
  grep -Fq "NTSYNC_IOC_WAIT_ALL" "$COMMON_DIR/include/uapi/linux/ntsync.h" ||
    die "NTSync userspace ABI is absent after the pinned backport"
  set_config CONFIG_NTSYNC y
}

setup_fuse_bpf() {
  stage "Wild FULL FUSE-BPF v1.1 runtime for android12-5.10"
  verify_file_sha256 "$FUSE_BPF_BACKPORT_PATCH" "$FUSE_BPF_BACKPORT_SHA256"
  (
    cd "$COMMON_DIR"
    apply_patch_required "$FUSE_BPF_BACKPORT_PATCH" -p1
  )
  require_file "$COMMON_DIR/fs/fuse/backing.c"
  require_file "$COMMON_DIR/kernel/bpf/bpf_fuse.c"
  grep -Fq "config FUSE_BPF" "$COMMON_DIR/fs/fuse/Kconfig" ||
    die "FUSE-BPF Kconfig symbol is absent after the pinned backport"
  grep -Fq 'fuse-$(CONFIG_FUSE_BPF) += backing.o' "$COMMON_DIR/fs/fuse/Makefile" ||
    die "FUSE-BPF backing runtime is absent after the pinned backport"
  grep -Fq "BPF_PROG_TYPE_FUSE" "$COMMON_DIR/include/uapi/linux/bpf.h" ||
    die "FUSE-BPF program type is absent after the pinned backport"
  grep -Fq "fuse_bpf_init" "$COMMON_DIR/fs/fuse/inode.c" ||
    die "FUSE-BPF initialization path is absent after the pinned backport"
  grep -Fq "struct fuse_bpf_args" "$COMMON_DIR/include/uapi/linux/fuse.h" ||
    die "FUSE-BPF userspace ABI is absent after the pinned backport"
  set_config CONFIG_FUSE_FS y
  set_config CONFIG_BPF_SYSCALL y
  set_config CONFIG_FUSE_BPF y
}

apply_ptrace_patch() {
  stage "r7 ptrace"
  (
    cd "$COMMON_DIR"
    apply_patch_required "$KERNEL_PATCHES_DIR/gki_ptrace.patch" -p1 -F 3
  )
}

apply_unicode_fix() {
  stage "r7 unicode-fix"
  (
    cd "$COMMON_DIR"
    apply_patch_required \
      "$KERNEL_PATCHES_DIR/common/unicode_bypass_fix_6.1-.patch" \
      -p1
  )
}

apply_performance_allowlist() {
  stage "experimental ARM64 performance allowlist"
  local prefetch_patch="$KERNEL_PATCHES_DIR/common/mem_opt_prefetch.patch"
  local align_patch="$KERNEL_PATCHES_DIR/common/clear_page_16bytes_align.patch"
  local prefetch_sha256="da6572571b56afe8d6d0aac34727a362770bfbd32359e2fd13b1c00be2063ee4"
  local align_sha256="a4058de7b35494e88d58e5b74142fecde8c15d81bd0bf5307544b01225ce9bcc"

  require_file "$prefetch_patch"
  require_file "$align_patch"
  printf "%s  %s\n" "$prefetch_sha256" "$prefetch_patch" |
    sha256sum --check --status || die "mem_opt_prefetch.patch identity mismatch"
  printf "%s  %s\n" "$align_sha256" "$align_patch" |
    sha256sum --check --status || die "clear_page_16bytes_align.patch identity mismatch"

  (
    cd "$COMMON_DIR"
    apply_patch_required "$KERNEL_PATCHES_DIR/common/mem_opt_prefetch.patch" -p1
    apply_patch_required "$KERNEL_PATCHES_DIR/common/clear_page_16bytes_align.patch" -p1
    grep -Fq "prfm    pldl1strm, [src, #(1*L1_CACHE_BYTES)]" \
      arch/arm64/lib/copy_template.S || die "first copy prefetch marker missing"
    grep -Fq "prfm    pldl1strm, [src, #(4*L1_CACHE_BYTES)]" \
      arch/arm64/lib/copy_template.S || die "second copy prefetch marker missing"
    grep -Fq ".p2align 4" arch/arm64/lib/clear_page.S ||
      die "clear_page alignment marker missing"
    grep -Fq "SYM_FUNC_START_PI(clear_page)" arch/arm64/lib/clear_page.S ||
      die "clear_page function marker missing"
  )
}

apply_toolchain_compatibility() {
  stage "preserve Android 12 global stack-protector KMI with ZyC Clang 17"
  local compat_patch="$WORKSPACE/.github/patches/clang-r487747c-global-stackprotector.patch"
  local compat_sha256="b92cc0641cce3f0ee970a679095b867392321aac7561a2ddb6619932b801870e"

  require_file "$compat_patch"
  printf "%s  %s\n" "$compat_sha256" "$compat_patch" |
    sha256sum --check --status || die "global stack-protector compatibility-patch identity mismatch"
  git -C "$COMMON_DIR" apply --check --unidiff-zero --whitespace=error-all -p1 "$compat_patch"
  git -C "$COMMON_DIR" apply --unidiff-zero --whitespace=error-all -p1 "$compat_patch"
  (
    cd "$COMMON_DIR"
    python3 - <<'PY'
import pathlib

path = pathlib.Path("arch/arm64/Kconfig")
text = path.read_text()
symbol = "config CC_HAVE_STACKPROTECTOR_SYSREG"
setting = "\tdef_bool n"
expected = f"{symbol}\n{setting}\n"
if text.count(expected) != 1:
    raise SystemExit("CC_HAVE_STACKPROTECTOR_SYSREG is not forced off exactly once")
if "-mstack-protector-guard=sysreg" in text:
    raise SystemExit("sysreg stack-protector capability probe remains after compatibility patch")
PY
  )
}

setup_misc() {
  stage "r7 misc with upstream BTF prerequisites"
  apply_config_list <<'CONFIGS'
CONFIG_OVERLAY_FS=y
CONFIG_TMPFS_XATTR=y
CONFIG_TMPFS_POSIX_ACL=y
CONFIG_KALLSYMS=y
CONFIG_KALLSYMS_ALL=y
CONFIG_BPF_EVENTS=y
CONFIG_KPROBE_EVENTS=y
CONFIG_UPROBES=y
CONFIG_UPROBE_EVENTS=y
CONFIGS
}

setup_btf() {
  stage "WildKernels Android 12/5.10 BTF toolchain"
  local build_config="${COMMON_DIR}/build.config.gki.aarch64"

  require_file "$build_config"
  if ! grep -Eq '^ADDITIONAL_HOST_TOOLS=.*[[:space:]]dd([[:space:]"]|$)' \
    "$build_config"; then
    printf '%s\n' 'ADDITIONAL_HOST_TOOLS="${ADDITIONAL_HOST_TOOLS} dd"' \
      >> "$build_config"
  fi
  grep -Eq '^ADDITIONAL_HOST_TOOLS=.*[[:space:]]dd([[:space:]"]|$)' \
    "$build_config" || die "dd was not exposed to the hermetic host tools"
  if [[ "$SOURCE_ONLY" == 1 ]]; then
    set_config CONFIG_DEBUG_INFO_BTF y
    return
  fi
  local submodule_head expected_submodule_head

  require_command cmake
  require_command gcc
  require_command git
  require_command make
  require_command nproc

  mkdir -p -- "$PAHOLE_SRC_DIR"
  git -C "$PAHOLE_SRC_DIR" init --quiet
  git -C "$PAHOLE_SRC_DIR" remote add origin "$PAHOLE_REPOSITORY"
  retry_network "pahole source fetch" timeout "$INIT_TIMEOUT" \
    git -C "$PAHOLE_SRC_DIR" fetch \
      --force --depth=1 --no-tags origin "$PAHOLE_COMMIT"
  git -C "$PAHOLE_SRC_DIR" checkout --detach --force "$PAHOLE_COMMIT"
  assert_git_head "$PAHOLE_SRC_DIR" "$PAHOLE_COMMIT" pahole
  retry_network "pahole submodule fetch" timeout "$INIT_TIMEOUT" \
    git -C "$PAHOLE_SRC_DIR" submodule update --init --recursive --depth=1
  expected_submodule_head="$(git -C "$PAHOLE_SRC_DIR" ls-tree HEAD lib/bpf | awk '{print $3}')"
  submodule_head="$(git -C "$PAHOLE_SRC_DIR/lib/bpf" rev-parse HEAD)"
  [[ "$submodule_head" == "$expected_submodule_head" ]] ||
    die "pahole libbpf submodule is $submodule_head, expected $expected_submodule_head"

  cmake -S "$PAHOLE_SRC_DIR" -B "$PAHOLE_BUILD_DIR" \
    -D__LIB=lib \
    -DGIT_SUBMODULE=OFF \
    -DCMAKE_BUILD_TYPE=Release >/dev/null
  cmake --build "$PAHOLE_BUILD_DIR" --parallel "$(nproc)" --target pahole
  [[ -x "$PAHOLE_BUILD_DIR/pahole" ]] ||
    die "pinned pahole build did not produce an executable"

  [[ -e "$HERMETIC_PAHOLE" || -L "$HERMETIC_PAHOLE" ]] ||
    die "hermetic Android 12 pahole path is absent: $HERMETIC_PAHOLE"
  rm -f -- "$HERMETIC_PAHOLE"
  {
    printf '%s\n' '#!/bin/sh'
    printf "export LD_LIBRARY_PATH='%s'\"\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}\"\n" \
      "$PAHOLE_BUILD_DIR"
    printf "exec '%s' --skip_encoding_btf_enum64 --skip_encoding_btf_decl_tag --skip_encoding_btf_type_tag \"\$@\"\n" \
      "$PAHOLE_BUILD_DIR/pahole"
  } > "$HERMETIC_PAHOLE"
  chmod +x "$HERMETIC_PAHOLE"
  PAHOLE_VERSION="$("$HERMETIC_PAHOLE" --version | sed -n '1p')"
  [[ "$PAHOLE_VERSION" == "$PAHOLE_TAG" ]] ||
    die "pahole version is $PAHOLE_VERSION, expected $PAHOLE_TAG"

  # Final upstream state at 3357b859 deliberately does not apply the
  # xdp_buff or ELF_T_WORD experiments retained in BTF_PATCH_DIR.
  set_config CONFIG_DEBUG_INFO_BTF y
}

enforce_official_config_oracle() {
  stage "enforce official artifact config oracle with upstream BTF"
  set_config CONFIG_USER_NS y
  set_config CONFIG_NOMOUNT y
  set_config CONFIG_NTSYNC y
  set_config CONFIG_FUSE_FS y
  set_config CONFIG_BPF_SYSCALL y
  set_config CONFIG_FUSE_BPF y
  set_config CONFIG_TCP_CONG_BBR y
  set_config CONFIG_TCP_CONG_BBR3 y
  disable_config CONFIG_DEFAULT_BBR
  set_config CONFIG_DEFAULT_BBR3 y
  set_config CONFIG_DEFAULT_TCP_CONG '"bbr3"'
  set_config CONFIG_DEBUG_INFO_BTF y
  set_config CONFIG_KSU y
  set_config CONFIG_KSU_SUSFS y
  set_config CONFIG_KSU_SUSFS_OPEN_REDIRECT y
  set_config CONFIG_BBG y
  assert_config_oracle "$COMMON_DIR/arch/arm64/configs/gki_defconfig"
}

apply_kernel_branding() {
  stage "r7 apply-kernel-branding"
  local setlocalversion="${COMMON_DIR}/scripts/setlocalversion"
  require_file "$setlocalversion"
  sed -i '$d' "$setlocalversion"
  printf '%s\n' 'echo "-android12-Wild"' >> "$setlocalversion"
  chmod +x "$setlocalversion"
  [[ "$(tail -n 1 "$setlocalversion")" == 'echo "-android12-Wild"' ]] ||
    die "kernel branding was not applied"
}

remove_protected_exports() {
  stage "r7 remove-protected-exports"
  require_file "$KERNEL_DIR/build/build.sh"
  printf 'legacy build.sh detected; r7 action has no protected-export changes\n'
}

clean_kernel_flags() {
  stage "r7 clean-kernel-flags"
  local setlocalversion="${COMMON_DIR}/scripts/setlocalversion"
  sed -i 's/-dirty//' "$setlocalversion"
  [[ "$SOURCE_ONLY" == 1 ]] && return
  git -C "$COMMON_DIR" config user.name "github-actions[bot]"
  git -C "$COMMON_DIR" config user.email \
    "github-actions[bot]@users.noreply.github.com"
  git -C "$COMMON_DIR" add .
  if git -C "$COMMON_DIR" diff --cached --quiet; then
    die "clean-flags commit has no staged r7 changes"
  fi
  git -C "$COMMON_DIR" commit -m "$CLEAN_FLAGS_COMMIT_SUBJECT"

  local author_epoch committer_epoch
  author_epoch="$(git -C "$COMMON_DIR" show -s --format=%at HEAD)"
  committer_epoch="$(git -C "$COMMON_DIR" show -s --format=%ct HEAD)"
  [[ "$author_epoch" == "$SOURCE_DATE_EPOCH" &&
      "$SOURCE_DATE_EPOCH" == "$committer_epoch" ]] ||
    die "clean-flags commit did not use the fixed timestamp"
  COMMON_DERIVED_BUILD_HEAD="$(git -C "$COMMON_DIR" rev-parse HEAD)"
  assert_common_derived_lineage
}

assert_common_derived_lineage() {
  local actual_head parent parent_count subject

  [[ "$COMMON_PINNED_SOURCE_HEAD" == "$SELECTED_HEAD_COMMIT" ]] ||
    die "kernel/common pinned source identity was not recorded"
  [[ -n "$COMMON_DERIVED_BUILD_HEAD" ]] ||
    die "kernel/common derived clean-flags identity was not recorded"

  actual_head="$(git -C "$COMMON_DIR" rev-parse HEAD)"
  [[ "$actual_head" == "$COMMON_DERIVED_BUILD_HEAD" ]] ||
    die "kernel/common HEAD changed after the derived clean-flags commit"
  parent_count="$(git -C "$COMMON_DIR" rev-list --parents -n 1 HEAD |
    awk '{print NF - 1}')"
  [[ "$parent_count" == "1" ]] ||
    die "kernel/common derived clean-flags commit must have exactly one parent"
  parent="$(git -C "$COMMON_DIR" rev-parse HEAD^)"
  [[ "$parent" == "$COMMON_PINNED_SOURCE_HEAD" ]] ||
    die "kernel/common derived commit parent is $parent, expected $COMMON_PINNED_SOURCE_HEAD"
  subject="$(git -C "$COMMON_DIR" show -s --format=%s HEAD)"
  [[ "$subject" == "$CLEAN_FLAGS_COMMIT_SUBJECT" ]] ||
    die "kernel/common derived commit subject is unexpected: $subject"
}

prepare_experimental_source_config() {
  local build_config="${COMMON_DIR}/build.config.common"
  local old_setting="CLANG_PREBUILT_BIN=prebuilts-master/clang/host/linux-x86/clang-r416183b/bin"
  local new_setting="CLANG_PREBUILT_BIN=prebuilts-master/clang/host/linux-x86/${TOOLCHAIN_NAME}/bin"
  require_file "$build_config"
  grep -qxF "$old_setting" "$build_config" ||
    die "legacy clang-r416183b build-config setting is absent"
  sed -i "s#^CLANG_PREBUILT_BIN=.*#${new_setting}#" "$build_config"
  grep -qxF "$new_setting" "$build_config" ||
    die "experimental toolchain build-config override failed"
}

prepare_experimental_toolchain() {
  stage "prepare pinned experimental ZyC Clang 17 toolchain"
  local archive="${TOOLCHAIN_CACHE_DIR}/${TOOLCHAIN_ARCHIVE_NAME}"
  local archive_part="${archive}.part"
  local archive_source="$archive"
  local downloaded_part="0"
  local archive_entries="${BUILD_DIR}/toolchain-archive-entries.txt"
  local tree_digest_file="${BUILD_DIR}/toolchain-tree.sha256"
  local observed_tree_sha256
  local toolchain_root="${KERNEL_DIR}/prebuilts-master/clang/host/linux-x86/${TOOLCHAIN_NAME}"

  mkdir -p -- "$TOOLCHAIN_CACHE_DIR"
  df -hT "$TOOLCHAIN_CACHE_DIR"
  exec 8>"${TOOLCHAIN_CACHE_DIR}/${TOOLCHAIN_NAME}.lock"
  flock -n 8 || die "experimental toolchain cache is already locked"
  if [[ ! -s "$archive" ]]; then
    rm -f -- "$archive_part"
    retry_network "experimental toolchain archive download" \
      curl --fail --location --connect-timeout 30 --max-time 1200 \
        --output "$archive_part" "$TOOLCHAIN_ARCHIVE_URL"
    archive_source="$archive_part"
    downloaded_part="1"
  fi
  verify_file_sha256 "$archive_source" "$TOOLCHAIN_ARCHIVE_SHA256"
  TOOLCHAIN_ARCHIVE_TRANSPORT_SHA256="$TOOLCHAIN_ARCHIVE_SHA256"
  readonly TOOLCHAIN_ARCHIVE_TRANSPORT_SHA256
  safe_remove_tree "$toolchain_root"
  mkdir -p -- "$toolchain_root"
  if python3 - "$archive_source" "$archive_entries" "$toolchain_root" "$TOOLCHAIN_TREE_SHA256" "$tree_digest_file" <<'PY'
import hashlib
import json
import pathlib
import posixpath
import sys
import tarfile

archive_path = pathlib.Path(sys.argv[1])
entries_path = pathlib.Path(sys.argv[2])
toolchain_root = pathlib.Path(sys.argv[3]).resolve()
expected_tree_sha256 = sys.argv[4]
tree_digest_path = pathlib.Path(sys.argv[5])
entries = []
records = []
seen = set()
members = []
with tarfile.open(archive_path, "r:gz") as archive:
    for member in archive:
        path = pathlib.PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts:
            raise SystemExit(f"unsafe toolchain archive member: {member.name!r}")
        if member.name in seen:
            raise SystemExit(f"duplicate toolchain archive member: {member.name!r}")
        seen.add(member.name)
        mode = member.mode & 0o7777
        if member.isfile():
            source = archive.extractfile(member)
            if source is None:
                raise SystemExit(f"unreadable toolchain archive file: {member.name!r}")
            content_digest = hashlib.sha256()
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                content_digest.update(chunk)
            record = [member.name, "file", mode, member.size, content_digest.hexdigest()]
        elif member.isdir():
            record = [member.name, "dir", mode]
        elif member.issym() or member.islnk():
            target = member.linkname
            if target.startswith("/"):
                raise SystemExit(
                    f"absolute toolchain archive link: {member.name!r} -> {target!r}"
                )
            base = posixpath.dirname(member.name) if member.issym() else ""
            resolved = posixpath.normpath(posixpath.join(base, target))
            if resolved == ".." or resolved.startswith("../"):
                raise SystemExit(
                    f"escaping toolchain archive link: {member.name!r} -> {target!r}"
                )
            record = [
                member.name,
                "symlink" if member.issym() else "hardlink",
                mode,
                target,
            ]
        else:
            raise SystemExit(f"unsupported toolchain archive member: {member.name!r}")
        entries.append(member.name)
        records.append(record)
        members.append(member)
    if not entries:
        raise SystemExit("experimental toolchain archive is empty")
    tree_payload = "\n".join(
        json.dumps(record, separators=(",", ":"), ensure_ascii=True)
        for record in sorted(records, key=lambda item: item[0])
    ) + "\n"
    observed_tree_sha256 = hashlib.sha256(tree_payload.encode()).hexdigest()
    tree_digest_path.write_text(observed_tree_sha256 + "\n")
    if observed_tree_sha256 != expected_tree_sha256:
        raise SystemExit(
            "experimental toolchain tree identity mismatch: "
            f"{observed_tree_sha256}"
        )
    archive.extractall(path=toolchain_root, members=members, filter="data")
entries_path.write_text("\n".join(entries) + "\n")
PY
  then
    :
  else
    if [[ "$downloaded_part" == "1" ]]; then
      rm -f -- "$archive_part"
    fi
    die "experimental toolchain archive validation or extraction failed"
  fi
  [[ -s "$archive_entries" ]] || die "experimental toolchain archive inventory is empty"
  observed_tree_sha256="$(<"$tree_digest_file")"
  [[ "$observed_tree_sha256" == "$TOOLCHAIN_TREE_SHA256" ]] ||
    die "experimental toolchain tree identity mismatch: $observed_tree_sha256"
  if [[ "$downloaded_part" == "1" ]]; then
    mv "$archive_part" "$archive"
  fi
  CLANG_BIN="${toolchain_root}/bin"
  readonly CLANG_BIN
  require_file "$CLANG_BIN/clang"
  require_file "$CLANG_BIN/ld.lld"
  [[ -x "$CLANG_BIN/clang" ]] || die "experimental clang is not executable"
  [[ -x "$CLANG_BIN/ld.lld" ]] || die "experimental ld.lld is not executable"
  printf '%s  %s\n' "$TOOLCHAIN_CLANG_SHA256" "$CLANG_BIN/clang" |
    sha256sum --check --status || die "experimental clang identity mismatch"
  printf '%s  %s\n' "$TOOLCHAIN_LLD_SHA256" "$CLANG_BIN/ld.lld" |
    sha256sum --check --status || die "experimental ld.lld identity mismatch"
  [[ "$("$CLANG_BIN/clang" --version | sed -n '1p')" == "$TOOLCHAIN_CLANG_VERSION" ]] ||
    die "experimental clang version mismatch"
  [[ "$("$CLANG_BIN/ld.lld" --version | sed -n '1p')" == "$TOOLCHAIN_LLD_VERSION" ]] ||
    die "experimental ld.lld version mismatch"

  prepare_experimental_source_config
}

setup_compiler_cache() {
  [[ -n "${GKI_CCACHE_DIR:-}" ]] || die "compiler cache is required; refusing uncached fallback"
  [[ "$GKI_CCACHE_DIR" = /* && -d "$GKI_CCACHE_DIR" && ! -L "$GKI_CCACHE_DIR" ]] ||
    die "compiler cache directory is missing or unsafe"
  [[ "${GKI_CCACHE_EXPECT_EMPTY:-}" == true || "${GKI_CCACHE_EXPECT_EMPTY:-}" == false ]] ||
    die "compiler cache initial-state contract is missing"
  [[ -x /usr/bin/ccache ]] || die "ccache is required; refusing uncached fallback"
  [[ "$("$CLANG_BIN/clang" --version | sed -n '1p')" == "$TOOLCHAIN_CLANG_VERSION" ]] ||
    die "real pinned clang changed before ccache wrapping"
  require_file "$CLANG_BIN/clang++"
  if [[ "$GKI_CCACHE_EXPECT_EMPTY" == true ]]; then
    [[ -z "$(find "$GKI_CCACHE_DIR" -mindepth 1 -print -quit)" ]] ||
      die "clean compiler-cache build did not start empty"
    CCACHE_INITIAL_STATE="empty"
  else
    [[ -n "$(find "$GKI_CCACHE_DIR" -mindepth 1 -print -quit)" ]] ||
      die "cached compiler build did not receive the populated cache"
    CCACHE_INITIAL_STATE="populated"
  fi
  local ccache_temp_dir="$GKI_CCACHE_DIR/tmp" backing_fs
  mkdir -p -m 700 -- "$ccache_temp_dir" ||
    die "failed to create compiler-cache temporary directory"
  [[ -d "$ccache_temp_dir" && ! -L "$ccache_temp_dir" ]] ||
    die "compiler-cache temporary directory is missing or unsafe"
  backing_fs="$(findmnt -n -o FSTYPE --target "$ccache_temp_dir")" ||
    die "failed to identify compiler-cache temporary-directory backing filesystem"
  case "$backing_fs" in
    ext4|xfs) ;;
    *) die "compiler-cache temporary directory requires ext4 or xfs backing, found: $backing_fs" ;;
  esac
  export CCACHE_TEMPDIR="$ccache_temp_dir"
  export CCACHE_DIR="$GKI_CCACHE_DIR"
  export CCACHE_BASEDIR="$HOST_HOME"
  export CCACHE_COMPILERCHECK=content
  export CCACHE_NOHASHDIR=true
  python3 "$WORKSPACE/tools/ccache_contract.py" /usr/bin/ccache >/dev/null ||
    die "ccache required-interface preflight failed; refusing uncached fallback"
  local wrapper_dir="$BUILD_DIR/ccache-wrapper" compiler wrapper real
  mkdir -m 700 "$wrapper_dir"
  for compiler in clang clang++; do
    real="$CLANG_BIN/$compiler"
    wrapper="$wrapper_dir/$compiler"
    printf '%s\n' \
      '#!/usr/bin/env bash' \
      'set -Eeuo pipefail' \
      "export GKI_REAL_COMPILER='$real'" \
      'export GKI_CCACHE_BINARY=/usr/bin/ccache' \
      "exec '$WORKSPACE/tools/ccache-clang-wrapper.sh' \"\$@\"" > "$wrapper"
    chmod 700 "$wrapper"
  done
  BUILD_CC="$wrapper_dir/clang"
  BUILD_CXX="$wrapper_dir/clang++"
}

write_ccache_evidence() {
  [[ -n "${GKI_CCACHE_DIR:-}" ]] || die "compiler-cache evidence requires GKI_CCACHE_DIR"
  local ccache_temp_dir="$1"
  [[ -n "$ccache_temp_dir" ]] || die "compiler-cache evidence requires CCACHE_TEMPDIR"
  local stats="$BUILD_DIR/ccache-stats.txt" config="$BUILD_DIR/ccache-config.txt"
  /usr/bin/ccache --print-stats > "$stats" || die "ccache stats collection failed"
  /usr/bin/ccache --show-config > "$config" || die "ccache config collection failed"
  CCACHE_INITIAL_STATE="$CCACHE_INITIAL_STATE" CCACHE_OUTPUT="$CCACHE_EVIDENCE_OUTPUT" \
    CCACHE_STATS="$stats" CCACHE_CONFIG="$config" CCACHE_REAL_CLANG="$CLANG_BIN/clang" \
    CCACHE_TEMP_DIR="$ccache_temp_dir" \
    python3 - "$WORKSPACE/tools" <<'PY'
import json, os, pathlib, sys
sys.path.insert(0, sys.argv[1])
from ccache_contract import executable_version, parse_evidence
stats, config = parse_evidence(
    pathlib.Path(os.environ["CCACHE_STATS"]).read_text(),
    pathlib.Path(os.environ["CCACHE_CONFIG"]).read_text(),
    os.environ["CCACHE_DIR"], os.environ["CCACHE_TEMP_DIR"],
)
config["temporary_dir"] = "/review/ccache/tmp"
initial = os.environ["CCACHE_INITIAL_STATE"]
if initial == "empty" and stats.get("cache_miss", 0) <= 0:
    raise SystemExit("ccache did not compile and populate any cache entries")
hits = stats.get("direct_cache_hit", 0) + stats.get("preprocessed_cache_hit", 0)
if initial == "populated" and hits <= 0:
    raise SystemExit("reused compiler cache produced no cache hits")
data = {
    "schema_version": 1,
    "ccache_version": executable_version("/usr/bin/ccache"),
    "initial_state": initial,
    "cache_directory": "/review/ccache",
    "real_compiler": os.environ["CCACHE_REAL_CLANG"],
    "compiler_identity_preserved": True,
    "final_link_cached": False,
    "wrapper_policy": "only invocations containing exact -c use ccache",
    "config": config,
    "stats": stats,
}
pathlib.Path(os.environ["CCACHE_OUTPUT"]).write_text(
    json.dumps(data, indent=2, sort_keys=True) + "\n"
)
PY
}

prepare_legacy_source_config() {
  local build_config="${COMMON_DIR}/build.config.gki"
  require_file "$build_config"
  grep -q check_defconfig "$build_config" ||
    die "check_defconfig pattern is absent before r7 build setup"
  sed -i 's/check_defconfig//' "$build_config"
  if grep -q check_defconfig "$build_config"; then
    die "check_defconfig removal failed"
  fi
}

prepare_legacy_build() {
  stage "prepare legacy thin-LTO build"
  prepare_legacy_source_config

  local clang_entry="${KERNEL_DIR}/prebuilts-master/clang/host/linux-x86/${TOOLCHAIN_NAME}/bin/clang"
  [[ -x "$clang_entry" ]] || die "ZyC ${TOOLCHAIN_NAME} is missing"
  [[ "$(dirname "$(readlink -f "$clang_entry")")" == "$CLANG_BIN" ]] ||
    die "experimental clang path changed before build"
  [[ -x "$CLANG_BIN/clang" ]] || die "pinned clang executable is missing"
  [[ -x "$CLANG_BIN/ld.lld" ]] || die "pinned ld.lld executable is missing"
  if [[ ! -e "$CLANG_BIN/ld" ]]; then
    ln -s ld.lld "$CLANG_BIN/ld"
  fi

  export PATH="$CLANG_BIN:$PATH"
  setup_compiler_cache
  safe_remove_tree "$BUILD_OUT_DIR"
  mkdir -p "$BUILD_OUT_DIR"
  touch "$BUILD_DIR/wild_gki.fragment"
}

run_legacy_build() {
  local build_log="$1"
  (
    cd "$KERNEL_DIR"
    BUILD_GKI_ARTIFACTS="" \
    BUILD_GKI_CERTIFICATION_TOOLS=0 \
    BUILD_SYSTEM_DLKM=0 \
    SKIP_VENDOR_BOOT=1 \
    SKIP_EXT_MODULES=1 \
    SKIP_CP_KERNEL_HDR=1 \
    OUT_DIR="$BUILD_OUT_DIR" \
    LTO="$LTO_MODE" \
    BUILD_CONFIG=common/build.config.gki.aarch64 \
      bash build/build.sh -j"$(nproc)" \
        CC="$BUILD_CC" \
        CXX="$BUILD_CXX" \
        HOSTCC="$HOST_CC_COMMAND" \
        HOSTCXX="$HOST_CXX_COMMAND"
  ) 2>&1 | tee "$build_log"
}

assert_kernelsu_build_identity() {
  local build_log="$1"
  require_file "$build_log"
  grep -Fq -- "-- KernelSU-Next version: ${EXPECTED_KERNELSU_VERSION}" "$build_log" ||
    die "compiler did not emit expected KernelSU version in $build_log"
  grep -Fq -- "-- KernelSU-Next tag: ${KERNELSU_TAG}" "$build_log" ||
    die "compiler did not emit expected KernelSU tag in $build_log"
}

build_normal_kernel() {
  stage "r7 normal build"
  run_legacy_build "$NORMAL_BUILD_LOG"
  assert_kernelsu_build_identity "$NORMAL_BUILD_LOG"
  assert_config_oracle "$FINAL_CONFIG"
  assert_no_rejects
  require_file "$DIST_DIR/Image"
  cp "$DIST_DIR/Image" "$NORMAL_IMAGE"
  cp "$FINAL_CONFIG" "$NORMAL_CONFIG"
  [[ -s "$NORMAL_IMAGE" ]] || die "preserved normal Image is empty"
  [[ -s "$NORMAL_CONFIG" ]] || die "preserved normal config is empty"
}

assert_full_lto_config() {
  local config="$1"
  local label="$2"
  local required

  require_file "$config"
  for required in \
    'CONFIG_LTO=y' \
    'CONFIG_LTO_CLANG=y' \
    'CONFIG_LTO_CLANG_FULL=y' \
    '# CONFIG_LTO_CLANG_THIN is not set' \
    '# CONFIG_LTO_NONE is not set'; do
    grep -qxF "$required" "$config" ||
      die "$label compiled config does not prove Full LTO: missing $required"
  done
  ! grep -q '^CONFIG_LTO_NONE=' "$config" ||
    die "$label compiled config unexpectedly enables CONFIG_LTO_NONE"
  ! grep -q '^CONFIG_LTO_CLANG_THIN=' "$config" ||
    die "$label compiled config unexpectedly enables ThinLTO"
}

normalize_compiled_config() {
  local source_config="$1"
  local normalized_config="$2"

  require_file "$source_config"
  awk '
    BEGIN { normalized = 0 }
    index($0, "CONFIG_UNUSED_KSYMS_WHITELIST=") == 1 {
      print "CONFIG_UNUSED_KSYMS_WHITELIST=\"<temporary-path>\""
      normalized++
      next
    }
    { print }
    END {
      if (normalized != 1) {
        exit 1
      }
    }
  ' "$source_config" > "$normalized_config" ||
    die "failed to normalize CONFIG_UNUSED_KSYMS_WHITELIST in $source_config"
}

extract_embedded_kernel_release() {
  local image="$1"
  local matches version_line version

  require_file "$image"
  matches="$(mktemp "${BUILD_DIR}/embedded-release.XXXXXXXX")"
  if ! grep -ao 'Linux version [^[:space:]]*' "$image" > "$matches"; then
    die "embedded Linux version is absent from $image"
  fi
  while IFS= read -r version_line; do
    version="${version_line#Linux version }"
    [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+-[[:alnum:]._-]+$ ]] || continue
    printf '%s\n' "$version"
    return 0
  done < "$matches"
  die "embedded numeric Linux release is absent from $image"
}

assert_dependency_pins() {
  assert_git_head "$KERNEL_PATCHES_DIR" "$KERNEL_PATCHES_COMMIT" kernel_patches
  assert_git_head "$ANYKERNEL_DIR" "$ANYKERNEL_COMMIT" AnyKernel3
  assert_git_head "$KERNEL_DIR/KernelSU-Next" "$KERNELSU_COMMIT" KernelSU-Next
  assert_git_head "$SUSFS_DIR" "$SUSFS_COMMIT" SUSFS
  assert_git_head "$NOMOUNT_DIR" "$NOMOUNT_COMMIT" NoMount
  assert_git_head "$KERNEL_DIR/Baseband-guard" \
    "$BASEBAND_GUARD_COMMIT" Baseband-guard
  assert_git_head "$DROIDSPACES_DIR" "$DROIDSPACES_COMMIT" Droidspaces-OSS
  assert_git_head "$PAHOLE_SRC_DIR" "$PAHOLE_COMMIT" pahole
  assert_symlink_target "$COMMON_DIR/drivers/kernelsu" \
    "$KERNEL_DIR/KernelSU-Next/kernel" KernelSU-Next
  assert_symlink_target "$COMMON_DIR/security/baseband-guard" \
    "$KERNEL_DIR/Baseband-guard" Baseband-guard
  python3 "$NOMOUNT_CONTRACT_TOOL" verify-source \
    "$NOMOUNT_CONTRACT" "$NOMOUNT_DIR" "$COMMON_DIR"
  assert_common_derived_lineage
}

assert_component_identities() {
  local repository base_commit commits_count expected_ksu_version actual_susfs_version
  local actual_bbg_version kbuild

  repository="$KERNEL_DIR/KernelSU-Next"
  kbuild="${repository}/kernel/Kbuild"
  base_commit="$(kernel_su_official_sync_commit "$repository")"
  [[ "$base_commit" == "$KERNELSU_BASE_COMMIT" ]] ||
    die "KernelSU version base changed after setup"
  commits_count="$(git -C "$repository" rev-list --count "$base_commit")"
  expected_ksu_version="$((30000 + commits_count))"
  [[ "$expected_ksu_version" == "$EXPECTED_KERNELSU_VERSION" ]] ||
    die "KernelSU derived version changed after setup"
  [[ "$KERNELSU_VERSION" == "$expected_ksu_version" ]] ||
    die "KernelSU integrated version code changed after setup"
  grep -qxF "KSU_VERSION_FALLBACK := ${KERNELSU_VERSION}" "$kbuild" ||
    die "KernelSU integrated version code is absent from Kbuild"
  grep -qxF "KSU_VERSION_TAG_FALLBACK := ${KERNELSU_TAG}" "$kbuild" ||
    die "KernelSU integrated version tag is absent from Kbuild"
  python3 "$WORKSPACE/tools/kernelsu_kbuild_context.py" verify \
    "$BUILD_DIR" "$KERNELSU_COMMIT" "$KERNELSU_VERSION" "$KERNELSU_TAG"

  cmp -s "$SUSFS_DIR/kernel_patches/include/linux/susfs.h" \
    "$COMMON_DIR/include/linux/susfs.h" ||
    die "integrated SUSFS version header differs from pinned source"
  python3 "$WORKSPACE/tools/susfs_statfs_context.py" verify \
    "$BUILD_DIR" "$SUSFS_COMMIT" "$SELECTED_HEAD_COMMIT"
  python3 "$WORKSPACE/tools/susfs_read_context.py" verify \
    "$BUILD_DIR" "$SUSFS_COMMIT" "$SELECTED_HEAD_COMMIT" "$KERNELSU_COMMIT"
  actual_susfs_version="$(extract_quoted_define \
    "$COMMON_DIR/include/linux/susfs.h" SUSFS_VERSION)"
  [[ "$SUSFS_VERSION" == "$actual_susfs_version" ]] ||
    die "SUSFS integrated version changed after setup"

  actual_bbg_version="$(git -C "$KERNEL_DIR/Baseband-guard" \
    rev-parse --short=8 HEAD)"
  [[ "$BBG_VERSION" == "$actual_bbg_version" ]] ||
    die "Baseband-guard embedded version changed after setup"
  grep -Fq 'ccflags-y += -DBBG_VERSION=\"$(COMMIT_SHA)\"' \
    "$KERNEL_DIR/Baseband-guard/Makefile" ||
    die "Baseband-guard embedded version derivation is absent"
  [[ "$PAHOLE_VERSION" == "$PAHOLE_TAG" ]] ||
    die "pahole integrated version changed after setup"
}

assert_embedded_identity() {
  local image="$1"
  local label="$2"
  local identity="$3"

  [[ -n "$identity" ]] || die "$label identity is empty"
  grep -aFq -- "$identity" "$image" ||
    die "$label identity $identity is absent from $image"
}

write_calibration_result() {
  local normal_hash="$1"
  local normalized_hash="$2"
  local result_file="${GKI_CALIBRATION_RESULT_FILE:-}"
  local result_dir plan_file="${GKI_REFRESH_PLAN_FILE:-}"
  local candidate repository_commit

  [[ -n "$result_file" ]] || return 0
  [[ "$result_file" = /* ]] || die "calibration result path must be absolute"
  result_dir="$(dirname "$result_file")"
  [[ -d "$result_dir" && ! -L "$result_dir" ]] ||
    die "calibration result directory is missing or unsafe"
  [[ -n "$plan_file" && "$plan_file" = /* ]] ||
    die "calibration refresh plan path must be absolute"
  require_file "$plan_file"
  [[ ! -L "$plan_file" ]] || die "calibration refresh plan is a symlink"
  [[ ! -e "$result_file" && ! -L "$result_file" ]] ||
    die "refusing to overwrite calibration result"
  candidate="${result_file}.new"
  [[ ! -e "$candidate" && ! -L "$candidate" ]] ||
    die "refusing pre-existing calibration result candidate"
  repository_commit="$(git -C "$WORKSPACE" rev-parse HEAD)"
  [[ "$repository_commit" =~ ^[0-9a-f]{40}$ ]] ||
    die "calibration repository commit is malformed"
  [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ ]] || die "calibration run id is malformed"
  [[ "${GITHUB_RUN_ATTEMPT:-1}" =~ ^[0-9]+$ ]] || die "calibration run attempt is malformed"

  CAL_KERNELSU_FRESHNESS="$BUILD_DIR/kernelsu-official-freshness.json" \
  CAL_OUTPUT="$candidate" \
  CAL_PLAN="$plan_file" \
  CAL_EXPECTED_PLAN_SHA256="${GKI_REFRESH_PLAN_SHA256:?}" \
  CAL_REPOSITORY_COMMIT="$repository_commit" \
  CAL_RUN_ID="$GITHUB_RUN_ID" \
  CAL_RUN_ATTEMPT="${GITHUB_RUN_ATTEMPT:-1}" \
  CAL_KERNEL_RELEASE="$EXPECTED_KERNEL_RELEASE" \
  CAL_SOURCE_MODE="$SOURCE_MODE" \
  CAL_SOURCE_BRANCH_REF="$SOURCE_BRANCH_REF" \
  CAL_SELECTED_HEAD_COMMIT="$SELECTED_HEAD_COMMIT" \
  CAL_SELECTED_KERNEL_VERSION="$SELECTED_KERNEL_VERSION" \
  CAL_KMI_GENERATION="$KMI_GENERATION" \
  CAL_MANIFEST_BRANCH="$MANIFEST_BRANCH" \
  CAL_MANIFEST_HEAD="$MANIFEST_HEAD" \
  CAL_PATCHLEVEL_BASELINE_TAG="$PATCHLEVEL_BASELINE_TAG" \
  CAL_PATCHLEVEL_BASELINE_TAG_REF="$PATCHLEVEL_BASELINE_TAG_REF" \
  CAL_PATCHLEVEL_BASELINE_TAG_OBJECT="$PATCHLEVEL_BASELINE_TAG_OBJECT" \
  CAL_PATCHLEVEL_BASELINE_PEELED_COMMIT="$PATCHLEVEL_BASELINE_PEELED_COMMIT" \
  CAL_RESOLVED_MANIFEST_PATH="$RESOLVED_MANIFEST_RELATIVE_PATH" \
  CAL_RESOLVED_MANIFEST_SHA256="$RESOLVED_MANIFEST_SHA256" \
  CAL_RESOLVED_MANIFEST_PROJECT_COUNT="$RESOLVED_MANIFEST_PROJECT_COUNT" \
  CAL_KERNELSU_VERSION="$KERNELSU_VERSION" \
  CAL_KERNELSU_TAG="$KERNELSU_TAG" \
  CAL_KERNELSU_TAG_OBJECT="$KERNELSU_TAG_OBJECT" \
  CAL_KERNELSU_TAG_COMMIT="$KERNELSU_TAG_COMMIT" \
  CAL_SUSFS_PATCH_CONTRACT="$WORKSPACE/.github/config/susfs-patches.json" \
  CAL_NOMOUNT_CONTRACT="$NOMOUNT_CONTRACT" \
  CAL_HOST_CLANG_SHA256="$HOST_CLANG_SHA256" \
  CAL_HOST_CLANGXX_SHA256="$HOST_CLANGXX_SHA256" \
  CAL_HOST_LLD_SHA256="$HOST_LLD_SHA256" \
  CAL_HOST_CLANG_VERSION="$HOST_CLANG_VERSION" \
  CAL_HOST_LLD_VERSION="$HOST_LLD_VERSION" \
  CAL_HOST_CC_COMMAND="$HOST_CC_COMMAND" \
  CAL_HOST_CXX_COMMAND="$HOST_CXX_COMMAND" \
  CAL_TOOLCHAIN_NAME="$TOOLCHAIN_NAME" \
  CAL_TOOLCHAIN_VERSION="$TOOLCHAIN_CLANG_VERSION" \
  CAL_NORMAL_HASH="$normal_hash" \
  CAL_CONFIG_HASH="$normalized_hash" \
    python3 <<'PY'
import hashlib
import hmac
import json
import os
import pathlib

output = pathlib.Path(os.environ["CAL_OUTPUT"])
plan_path = pathlib.Path(os.environ["CAL_PLAN"])
plan_bytes = plan_path.read_bytes()
plan = json.loads(plan_bytes)
actual_plan_sha256 = hashlib.sha256(plan_bytes).hexdigest()
if not hmac.compare_digest(actual_plan_sha256, os.environ["CAL_EXPECTED_PLAN_SHA256"]):
    raise SystemExit("generated refresh-plan hash changed during calibration")
host_contract = {key.lower(): os.environ["CAL_" + key] for key in (
    "HOST_CLANG_SHA256", "HOST_CLANGXX_SHA256", "HOST_LLD_SHA256",
    "HOST_CLANG_VERSION", "HOST_LLD_VERSION", "HOST_CC_COMMAND", "HOST_CXX_COMMAND",
)}
if plan.get("host_contract") != host_contract:
    raise SystemExit("calibration host contract differs from reviewed plan")
result = {
    "host_contract": host_contract,
    "schema_version": 1,
    "kind": "android12-gki-calibration",
    "official_kernel_freshness": json.loads(pathlib.Path(os.environ["CAL_KERNELSU_FRESHNESS"]).read_text()),
    "candidate_repository_commit": os.environ["CAL_REPOSITORY_COMMIT"],
    "base_repository_commit": plan["base_repository_commit"],
    "refresh_plan_sha256": actual_plan_sha256,
    "forgejo_run_id": int(os.environ["CAL_RUN_ID"]),
    "forgejo_run_attempt": int(os.environ["CAL_RUN_ATTEMPT"]),
    "freshness": {
        "pre_build": "passed",
        "post_compile": "passed",
        "pre_package": "passed",
    },
    "kernel_release": os.environ["CAL_KERNEL_RELEASE"],
    "selected_source": {
        "source_mode": os.environ["CAL_SOURCE_MODE"],
        "branch_ref": os.environ["CAL_SOURCE_BRANCH_REF"],
        "selected_head_commit": os.environ["CAL_SELECTED_HEAD_COMMIT"],
        "kernel_version": os.environ["CAL_SELECTED_KERNEL_VERSION"],
        "kmi_generation": int(os.environ["CAL_KMI_GENERATION"]),
        "manifest_branch": os.environ["CAL_MANIFEST_BRANCH"],
        "manifest_head": os.environ["CAL_MANIFEST_HEAD"],
        "patchlevel_baseline": {
            "tag": os.environ["CAL_PATCHLEVEL_BASELINE_TAG"],
            "tag_ref": os.environ["CAL_PATCHLEVEL_BASELINE_TAG_REF"],
            "tag_object": os.environ["CAL_PATCHLEVEL_BASELINE_TAG_OBJECT"],
            "peeled_commit": os.environ["CAL_PATCHLEVEL_BASELINE_PEELED_COMMIT"],
        },
    },
    "resolved_manifest": {
        "path": os.environ["CAL_RESOLVED_MANIFEST_PATH"],
        "sha256": os.environ["CAL_RESOLVED_MANIFEST_SHA256"],
        "project_count": int(os.environ["CAL_RESOLVED_MANIFEST_PROJECT_COUNT"]),
    },
    "kernelsu": {
        "version": int(os.environ["CAL_KERNELSU_VERSION"]),
        "tag": os.environ["CAL_KERNELSU_TAG"],
        "tag_object": os.environ["CAL_KERNELSU_TAG_OBJECT"],
        "tag_commit": os.environ["CAL_KERNELSU_TAG_COMMIT"],
    },
    "nomount": json.load(open(os.environ["CAL_NOMOUNT_CONTRACT"], encoding="utf-8")),
    "susfs_patches": json.load(open(os.environ["CAL_SUSFS_PATCH_CONTRACT"], encoding="utf-8")),
    "toolchain": {
        "name": os.environ["CAL_TOOLCHAIN_NAME"],
        "version": os.environ["CAL_TOOLCHAIN_VERSION"],
    },
    "hashes": {
        "normal_image_sha256": os.environ["CAL_NORMAL_HASH"],
        "normalized_config_sha256": os.environ["CAL_CONFIG_HASH"],
    },
    "terminal_reason": "calibration-sentinel",
    "publishable": False,
}
with output.open("x", encoding="utf-8") as stream:
    json.dump(result, stream, indent=2, sort_keys=True)
    stream.write("\n")
    stream.flush()
    os.fsync(stream.fileno())
PY
  mv -- "$candidate" "$result_file"
  [[ -s "$result_file" ]] || die "calibration result is empty"
}

verify_compiled_outputs() {
  local normal_normalized="${BUILD_DIR}/normal.normalized.config"
  local normal_release normal_hash normalized_hash

  require_file "$NORMAL_IMAGE"
  [[ -s "$NORMAL_IMAGE" ]] || die "normal Image is empty"

  normal_hash="$(sha256sum "$NORMAL_IMAGE" | awk '{print $1}')"
  normal_release="$(extract_embedded_kernel_release "$NORMAL_IMAGE")"
  [[ "$normal_release" == "$EXPECTED_KERNEL_RELEASE" ]] ||
    die "normal Image release is $normal_release, expected $EXPECTED_KERNEL_RELEASE"
  assert_component_identities
  assert_embedded_identity "$NORMAL_IMAGE" KernelSU "$KERNELSU_TAG"
  assert_embedded_identity "$NORMAL_IMAGE" SUSFS "$SUSFS_VERSION"
  assert_embedded_identity "$NORMAL_IMAGE" Baseband-guard "$BBG_VERSION"

  assert_full_lto_config "$NORMAL_CONFIG" normal
  normalize_compiled_config "$NORMAL_CONFIG" "$normal_normalized"
  assert_config_oracle "$normal_normalized"
  cp "$normal_normalized" "$NORMALIZED_CONFIG"
  normalized_hash="$(sha256sum "$NORMALIZED_CONFIG" | awk '{print $1}')"

  if [[ "$EXPECTED_NORMAL_IMAGE_SHA256" == "$CALIBRATION_SHA256" &&
        "$EXPECTED_NORMALIZED_CONFIG_SHA256" == "$CALIBRATION_SHA256" ]]; then
    write_calibration_result "$normal_hash" "$normalized_hash"
    printf 'CALIBRATION_NORMAL_IMAGE_SHA256=%s\n' "$normal_hash" >&2
    printf 'CALIBRATION_NORMALIZED_CONFIG_SHA256=%s\n' "$normalized_hash" >&2
    printf '%s\n' 'ERROR: experimental ZyC Clang 17 calibration required' >&2
    exit 86
  fi

  [[ "$normal_hash" == "$EXPECTED_NORMAL_IMAGE_SHA256" ]] ||
    die "normal Image SHA256 is $normal_hash, expected experimental ZyC Clang 17 payload $EXPECTED_NORMAL_IMAGE_SHA256"
  [[ "$normalized_hash" == "$EXPECTED_NORMALIZED_CONFIG_SHA256" ]] ||
    die "normalized config SHA256 is $normalized_hash, expected $EXPECTED_NORMALIZED_CONFIG_SHA256 calibrated from $CONFIG_HASH_CALIBRATION_SOURCE"
}

package_anykernel() {
  stage "r7 WildKernels AnyKernel3 packaging"
  require_file "$NORMAL_IMAGE"

  find "$ANYKERNEL_DIR" -maxdepth 1 -type f \
    -name 'Image*' -delete
  cp "$NORMAL_IMAGE" "$ANYKERNEL_DIR/Image"
  python3 "$WORKSPACE/tools/gki_archive_provenance.py" \
    --family android12 --workspace "$WORKSPACE" --image "$NORMAL_IMAGE" \
    --kernelsu-freshness "$BUILD_DIR/kernelsu-official-freshness.json" \
    --output "$ANYKERNEL_DIR/gki-provenance.json"

  safe_remove_tree "$ANYKERNEL_DIR/.git"
  find "$ANYKERNEL_DIR" -type f \
    \( -name '*.patch' -o -name '*.rej' \) -delete
  if IFS= read -r unwanted < <(
    find "$ANYKERNEL_DIR" -type f \( -name '*.patch' -o -name '*.rej' \) \
      -print -quit
  ); then
    die "forbidden packaging file remains: $unwanted"
  fi

  local root_payloads
  root_payloads="$(find "$ANYKERNEL_DIR" -maxdepth 1 -type f \
    -name 'Image*' \
    -printf '%f\n' | LC_ALL=C sort)"
  [[ "$root_payloads" == "Image" ]] ||
    die "AnyKernel payload contract is not exactly one Image"

  [[ ! -e "$OUTPUT_ZIP" ]] ||
    die "refusing to overwrite existing output: $OUTPUT_ZIP"
  local staged_zip="${BUILD_DIR}/${OUTPUT_NAME}"
  local entry_list="${BUILD_DIR}/anykernel-entries.txt"
  (
    cd "$ANYKERNEL_DIR"
    find . -mindepth 1 \( -type f -o -type l \) -printf '%P\n' |
      LC_ALL=C sort > "$entry_list"
    [[ -s "$entry_list" ]] || die "AnyKernel file inventory is empty"
    find . -mindepth 1 -exec touch -h -d "@${SOURCE_DATE_EPOCH}" {} +
    zip -X -q "$staged_zip" -@ < "$entry_list"
  )

  mv "$staged_zip" "$OUTPUT_ZIP"
}

verify_flash_archive() {
  stage "fail-closed post-build archive gates"
  require_file "$OUTPUT_ZIP"

  python3 - "$OUTPUT_ZIP" "$NORMAL_IMAGE" <<'PY'
import hashlib
import pathlib
import re
import sys
import zipfile

archive_path = pathlib.Path(sys.argv[1])
payload_path = pathlib.Path(sys.argv[2])

def fail(message):
    raise SystemExit(f"ERROR: {message}")

with zipfile.ZipFile(archive_path) as archive:
    bad_crc = archive.testzip()
    if bad_crc is not None:
        fail(f"ZIP CRC failure: {bad_crc}")

    infos = archive.infolist()
    names = [info.filename for info in infos]
    if names != sorted(names):
        fail("ZIP entries are not in lexical order")
    if len(names) != len(set(names)):
        fail("ZIP contains duplicate paths")

    for name in names:
        candidate = name[:-1] if name.endswith("/") else name
        parts = candidate.split("/")
        if (
            not candidate
            or name.startswith("/")
            or "\\" in name
            or re.match(r"^[A-Za-z]:", name)
            or any(part in {"", ".", ".."} for part in parts)
        ):
            fail(f"ZIP contains unsafe path: {name!r}")
        if (
            ".git" in parts
            or name.endswith(".rej")
            or name.endswith(".patch")
            or parts[-1] == "Image.lz4"
        ):
            fail(f"ZIP contains forbidden residue: {name}")

    image_entries = sorted(
        name
        for name in names
        if pathlib.PurePosixPath(name).name.startswith("Image")
    )
    if image_entries != ["Image"]:
        fail("ZIP payload contract is not exactly one Image")

    data = archive.read("Image")
    if not data:
        fail("ZIP payload is empty: Image")
    if data != payload_path.read_bytes():
        fail("ZIP payload differs from preserved build output: Image")
PY
}

write_provenance_manifest() {
  stage "write runtime provenance manifest"
  local repository_commit normal_release
  local clang_version lld_version staged_manifest bbg_tree
  local compiled_config_inventory

  repository_commit="$(git -C "$WORKSPACE" rev-parse HEAD)"
  assert_common_derived_lineage
  assert_component_identities
  normal_release="$(extract_embedded_kernel_release "$NORMAL_IMAGE")"
  clang_version="$("$CLANG_BIN/clang" --version | sed -n '1p')"
  lld_version="$("$CLANG_BIN/ld.lld" --version | sed -n '1p')"

  bbg_tree="$(git -C "$KERNEL_DIR/Baseband-guard" rev-parse 'HEAD^{tree}')"
  staged_manifest="${BUILD_DIR}/${PROVENANCE_NAME}"
  compiled_config_inventory="${BUILD_DIR}/compiled-config-inventory.json"
  GKI_EXPECTED_SUSFS_VERSION="$SUSFS_VERSION" python3 "$CONFIG_INVENTORY_TOOL" \
    "$NORMAL_IMAGE" "$compiled_config_inventory"
  python3 - "$compiled_config_inventory" "$TOOLCHAIN_CLANG_VERSION" \
    "$TOOLCHAIN_LLD_VERSION" <<'PY'
import json, re, sys
path, expected_clang, expected_lld = sys.argv[1:]
identity = json.load(open(path, encoding="utf-8"))["compiler_identity"]
version = re.search(r"\bclang version ([0-9.]+)", expected_clang)
llvm = re.search(r"\bllvm-project ([0-9a-f]{40})\b", expected_clang)
lld = re.search(r"\bLLD ([0-9.]+)\b", expected_lld)
if version is None or llvm is None or lld is None:
    raise SystemExit("pinned experimental toolchain identity constants are invalid")
required = dict(
    producer="ZyC",
    android_revision=None,
    clang_version=version.group(1),
    llvm_commit=llvm.group(1),
    lld_version=lld.group(1),
)
bad = [f"{key}={identity.get(key)!r} expected {value!r}"
       for key, value in required.items() if identity.get(key) != value]
if expected_clang not in identity.get("banner", ""):
    bad.append("exact clang identity absent from Image banner")
if bad:
    raise SystemExit("experimental clang identity mismatch: " + "; ".join(bad))
PY
  write_ccache_evidence "$CCACHE_TEMPDIR"

  PROV_REPOSITORY_COMMIT="$repository_commit" \
  PROV_REFRESH_PLAN="$WORKSPACE/reproducibility/latest-component-refresh.json" \
  PROV_REFRESH_APPROVAL="$WORKSPACE/reproducibility/latest-component-refresh-approval.json" \
  PROV_COMMON_SOURCE_COMMIT="$COMMON_PINNED_SOURCE_HEAD" \
  PROV_COMMON_DERIVED_COMMIT="$COMMON_DERIVED_BUILD_HEAD" \
  PROV_COMMON_DERIVED_SUBJECT="$CLEAN_FLAGS_COMMIT_SUBJECT" \
  PROV_NORMAL_RELEASE="$normal_release" \
  PROV_KERNELSU_VERSION="$KERNELSU_VERSION" \
  PROV_KERNELSU_TAG="$KERNELSU_TAG" \
  PROV_SELINUX_HIDE_HELPER="$WORKSPACE/tools/selinux_hide_compat.py" \
  PROV_KERNELSU_SOURCE="$KERNEL_DIR/KernelSU-Next" \
  PROV_KERNELSU_SETUP_SCRIPT="$KERNELSU_SETUP_SCRIPT" \
  PROV_SUSFS_VERSION="$SUSFS_VERSION" \
  PROV_SUSFS_HEADER="$COMMON_DIR/include/linux/susfs.h" \
  PROV_BBG_VERSION="$BBG_VERSION" \
  PROV_BBG_TREE="$bbg_tree" \
  PROV_BBG_SETUP_SCRIPT="$BASEBAND_GUARD_SETUP_SCRIPT" \
  PROV_CLANG_VERSION="$clang_version" \
  PROV_LLD_VERSION="$lld_version" \
  PROV_TOOLCHAIN_NAME="$TOOLCHAIN_NAME" \
  PROV_TOOLCHAIN_REPOSITORY_COMMIT="$TOOLCHAIN_REPOSITORY_COMMIT" \
  PROV_TOOLCHAIN_TREE_SHA256="$TOOLCHAIN_TREE_SHA256" \
  PROV_TOOLCHAIN_ARCHIVE_TRANSPORT_SHA256="$TOOLCHAIN_ARCHIVE_TRANSPORT_SHA256" \
  PROV_CLANG="$CLANG_BIN/clang" \
  PROV_LLD="$CLANG_BIN/ld.lld" \
  PROV_ARCHIVE="$OUTPUT_ZIP" \
  PROV_NORMAL_IMAGE="$NORMAL_IMAGE" \
  PROV_CONFIG="$NORMALIZED_CONFIG" \
  PROV_EXPECTED_CONFIG_SHA256="$EXPECTED_NORMALIZED_CONFIG_SHA256" \
  PROV_CONFIG_HASH_CALIBRATION_SOURCE="$CONFIG_HASH_CALIBRATION_SOURCE" \
  PROV_COMPILED_CONFIG_INVENTORY="$compiled_config_inventory" \
  PROV_CCACHE_EVIDENCE="$CCACHE_EVIDENCE_OUTPUT" \
  PROV_TARGET_VERSION="$TARGET_VERSION" \
  PROV_SUBLEVEL="$SUBLEVEL" \
  PROV_OS_PATCH_LEVEL="$OS_PATCH_LEVEL" \
  PROV_FEATURE_SET="$FEATURE_SET" \
  PROV_LTO_MODE="$LTO_MODE" \
  PROV_OUTPUT_NAME="$OUTPUT_NAME" \
  PROV_SOURCE_DATE_EPOCH="$SOURCE_DATE_EPOCH" \
  PROV_SOURCE_MODE="$SOURCE_MODE" \
  PROV_SOURCE_BRANCH_REF="$SOURCE_BRANCH_REF" \
  PROV_SELECTED_HEAD_COMMIT="$SELECTED_HEAD_COMMIT" \
  PROV_SELECTED_KERNEL_VERSION="$SELECTED_KERNEL_VERSION" \
  PROV_KMI_GENERATION="$KMI_GENERATION" \
  PROV_MANIFEST_BRANCH="$MANIFEST_BRANCH" \
  PROV_MANIFEST_HEAD="$MANIFEST_HEAD" \
  PROV_PATCHLEVEL_BASELINE_TAG="$PATCHLEVEL_BASELINE_TAG" \
  PROV_PATCHLEVEL_BASELINE_TAG_REF="$PATCHLEVEL_BASELINE_TAG_REF" \
  PROV_PATCHLEVEL_BASELINE_TAG_OBJECT="$PATCHLEVEL_BASELINE_TAG_OBJECT" \
  PROV_PATCHLEVEL_BASELINE_PEELED_COMMIT="$PATCHLEVEL_BASELINE_PEELED_COMMIT" \
  PROV_PINNED_MANIFEST="$PINNED_MANIFEST" \
  PROV_RESOLVED_MANIFEST_PATH="$RESOLVED_MANIFEST_RELATIVE_PATH" \
  PROV_RESOLVED_MANIFEST_SHA256="$RESOLVED_MANIFEST_SHA256" \
  PROV_RESOLVED_MANIFEST_PROJECT_COUNT="$RESOLVED_MANIFEST_PROJECT_COUNT" \
  PROV_WILDKERNELS_FEATURE_REVIEW_COMMIT="$WILDKERNELS_FEATURE_REVIEW_COMMIT" \
  PROV_WILDKERNELS_UPDATES_THROUGH_COMMIT="$WILDKERNELS_UPDATES_THROUGH_COMMIT" \
  PROV_KERNELSU_COMMIT="$KERNELSU_COMMIT" \
  PROV_KERNELSU_BASE_COMMIT="$KERNELSU_BASE_COMMIT" \
  PROV_KERNELSU_TAG_OBJECT="$KERNELSU_TAG_OBJECT" \
  PROV_KERNELSU_TAG_COMMIT="$KERNELSU_TAG_COMMIT" \
  PROV_KERNELSU_OFFICIAL_REPOSITORY="$KERNELSU_OFFICIAL_REPOSITORY" \
  PROV_KERNELSU_OFFICIAL_BRANCH="$KERNELSU_OFFICIAL_BRANCH" \
  PROV_KERNELSU_MANAGER_SOURCE_COMMIT="$KERNELSU_MANAGER_SOURCE_COMMIT" \
  PROV_KERNELSU_MANAGER_WORKFLOW="$KERNELSU_MANAGER_WORKFLOW" \
  PROV_KERNELSU_MANAGER_RUN_ID="$KERNELSU_MANAGER_RUN_ID" \
  PROV_KERNELSU_MANAGER_URL="$KERNELSU_MANAGER_URL" \
  PROV_SUSFS_PATCH_CONTRACT="$WORKSPACE/.github/config/susfs-patches.json" \
  PROV_SUSFS_COMMIT="$SUSFS_COMMIT" \
  PROV_KERNEL_PATCHES_COMMIT="$KERNEL_PATCHES_COMMIT" \
  PROV_NTSYNC_COMPAT_PATCH="$KERNEL_PATCHES_DIR/common/ntsync/ntsync_compat_android12-5.10.patch" \
  PROV_NTSYNC_BASE_PATCH="$KERNEL_PATCHES_DIR/common/ntsync/ntsync_base.patch" \
  PROV_FUSE_BPF_BACKPORT_PATCH="$FUSE_BPF_BACKPORT_PATCH" \
  PROV_FUSE_BPF_BACKPORT_SOURCE_COMMIT="$FUSE_BPF_BACKPORT_SOURCE_COMMIT" \
  PROV_FUSE_BPF_BACKPORT_5_10_BASE_COMMIT="$FUSE_BPF_BACKPORT_5_10_BASE_COMMIT" \
  PROV_FUSE_BPF_BACKPORT_5_10_TIP_COMMIT="$FUSE_BPF_BACKPORT_5_10_TIP_COMMIT" \
  PROV_FUSE_BPF_ANDROID12_ORACLE_REPOSITORY="$FUSE_BPF_ANDROID12_ORACLE_REPOSITORY" \
  PROV_FUSE_BPF_ANDROID12_ORACLE_COMMIT="$FUSE_BPF_ANDROID12_ORACLE_COMMIT" \
  PROV_FUSE_BPF_ANDROID12_PREPARATION_COMMIT="$FUSE_BPF_ANDROID12_PREPARATION_COMMIT" \
  PROV_FUSE_BPF_ANDROID12_V1_COMMIT="$FUSE_BPF_ANDROID12_V1_COMMIT" \
  PROV_FUSE_BPF_ANDROID12_FIX_TIP_COMMIT="$FUSE_BPF_ANDROID12_FIX_TIP_COMMIT" \
  PROV_FUSE_BPF_ANDROID12_ABI_FIX_COMMIT="$FUSE_BPF_ANDROID12_ABI_FIX_COMMIT" \
  PROV_FUSE_BPF_ANDROID12_READDIR_SHA256="$FUSE_BPF_ANDROID12_READDIR_SHA256" \
  PROV_PERFORMANCE_PREFETCH_PATCH="$KERNEL_PATCHES_DIR/common/mem_opt_prefetch.patch" \
  PROV_PERFORMANCE_ALIGN_PATCH="$KERNEL_PATCHES_DIR/common/clear_page_16bytes_align.patch" \
  PROV_TOOLCHAIN_COMPAT_PATCH="$WORKSPACE/.github/patches/clang-r487747c-global-stackprotector.patch" \
  PROV_ANYKERNEL_COMMIT="$ANYKERNEL_COMMIT" \
  PROV_BASEBAND_GUARD_COMMIT="$BASEBAND_GUARD_COMMIT" \
  PROV_DROIDSPACES_COMMIT="$DROIDSPACES_COMMIT" \
  PROV_KERNELSU_FRESHNESS="$BUILD_DIR/kernelsu-official-freshness.json" \
  PROV_SUSFS_READ_CONTEXT="$BUILD_DIR/susfs-read-context.json" \
  PROV_SUSFS_STATFS_CONTEXT="$BUILD_DIR/susfs-statfs-context.json" \
  PROV_KERNELSU_KBUILD_CONTEXT="$BUILD_DIR/kernelsu-kbuild-context.json" \
  PROV_NOMOUNT_REPOSITORY="$NOMOUNT_REPOSITORY" \
  PROV_NOMOUNT_COMMIT="$NOMOUNT_COMMIT" \
  PROV_NOMOUNT_KERNEL_SOURCE_TREE="$NOMOUNT_KERNEL_SOURCE_TREE" \
  PROV_NOMOUNT_MODULE_ASSET_URL="$NOMOUNT_MODULE_ASSET_URL" \
  PROV_NOMOUNT_MODULE_ASSET_SHA256="$NOMOUNT_MODULE_ASSET_SHA256" \
  PROV_PAHOLE_REPOSITORY="$PAHOLE_REPOSITORY" \
  PROV_PAHOLE_TAG="$PAHOLE_TAG" \
  PROV_PAHOLE_TAG_OBJECT="$PAHOLE_TAG_OBJECT" \
  PROV_PAHOLE_COMMIT="$PAHOLE_COMMIT" \
  PROV_BTF_KABI_PATCH="$BTF_KABI_PATCH" \
  PROV_BTF_LIBBPF_PATCH="$BTF_LIBBPF_PATCH" \
  PROV_BTF_RESOLVER_PATCH="$BTF_RESOLVER_PATCH" \
  PROV_BTF_HOST_COMPAT_PATCH="$BTF_HOST_COMPAT_PATCH" \
  PROV_BTF_XDP_PATCH="$BTF_XDP_PATCH" \
  PROV_BTF_ELF_WORD_PATCH="$BTF_ELF_WORD_PATCH" \
    python3 - "$staged_manifest" <<'PY'
import datetime
import hashlib
import json
import os
import pathlib
import zipfile

output = pathlib.Path(__import__("sys").argv[1])
compiled_config_inventory = json.loads(
    pathlib.Path(os.environ["PROV_COMPILED_CONFIG_INVENTORY"]).read_text()
)

def file_record(path):
    path = pathlib.Path(path)
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
            size += len(block)
    return {"sha256": digest.hexdigest(), "size": size}

def selinux_hide_linkage_identity():
    import runpy
    import subprocess

    helper_path = os.environ["PROV_SELINUX_HIDE_HELPER"]
    helper = runpy.run_path(helper_path)
    source_root = pathlib.Path(os.environ["PROV_KERNELSU_SOURCE"])
    relative = "kernel/feature/selinux_hide.c"
    original = subprocess.check_output([
        "git", "-C", str(source_root), "show",
        os.environ["PROV_KERNELSU_COMMIT"] + ":" + relative,
    ])
    form, expected = helper["_linkage_text"](original.decode("utf-8"))
    integrated = (source_root / relative).read_bytes()
    if integrated != expected.encode("utf-8"):
        raise SystemExit("selinux_hide linkage integrated source identity mismatch")
    return {
        "helper": {"path": "tools/selinux_hide_compat.py", **file_record(helper_path)},
        "arguments": ["--linkage"],
        "source_path": relative,
        "source_form": form,
        "behavior": {"legacy": "legacy-adapted", "conditional": "conditional-no-op",
                     "upstream-fixed": "upstream-fixed-no-op",
                     "legacy-patched": "legacy-already-adapted-no-op"}[form],
        "original_sha256": hashlib.sha256(original).hexdigest(),
        "integrated_sha256": hashlib.sha256(integrated).hexdigest(),
    }

archive_path = pathlib.Path(os.environ["PROV_ARCHIVE"])
with zipfile.ZipFile(archive_path) as archive:
    inventory = []
    for info in archive.infolist():
        data = archive.read(info.filename)
        inventory.append(
            {
                "path": info.filename,
                "size": info.file_size,
                "compressed_size": info.compress_size,
                "crc32": f"{info.CRC:08x}",
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )

epoch = int(os.environ["PROV_SOURCE_DATE_EPOCH"])
selected_source = {
    "source_mode": os.environ["PROV_SOURCE_MODE"],
    "branch_ref": os.environ["PROV_SOURCE_BRANCH_REF"],
    "selected_head_commit": os.environ["PROV_SELECTED_HEAD_COMMIT"],
    "kernel_version": os.environ["PROV_SELECTED_KERNEL_VERSION"],
    "kmi_generation": int(os.environ["PROV_KMI_GENERATION"]),
    "manifest_branch": os.environ["PROV_MANIFEST_BRANCH"],
    "manifest_head": os.environ["PROV_MANIFEST_HEAD"],
    "patchlevel_baseline": {
        "tag": os.environ["PROV_PATCHLEVEL_BASELINE_TAG"],
        "tag_ref": os.environ["PROV_PATCHLEVEL_BASELINE_TAG_REF"],
        "tag_object": os.environ["PROV_PATCHLEVEL_BASELINE_TAG_OBJECT"],
        "peeled_commit": os.environ["PROV_PATCHLEVEL_BASELINE_PEELED_COMMIT"],
    },
}  # exact selected source identity
refresh_plan_path = pathlib.Path(os.environ["PROV_REFRESH_PLAN"])
refresh_plan_bytes = refresh_plan_path.read_bytes()
refresh_plan = json.loads(refresh_plan_bytes)
if refresh_plan.get("selected_source") != selected_source:
    raise SystemExit("tracked refresh plan selected-source identity mismatch")
refresh_approval_path = pathlib.Path(os.environ["PROV_REFRESH_APPROVAL"])
refresh_approval = None
if refresh_approval_path.exists():
    refresh_approval = json.loads(refresh_approval_path.read_text())
    if (
        refresh_approval.get("schema_version") != 1
        or not refresh_approval.get("approving_actor")
        or not refresh_approval.get("refresh_plan_sha256")
        or not refresh_approval.get("calibration_sha256")
        or refresh_approval.get("refresh_plan_sha256")
        != hashlib.sha256(refresh_plan_bytes).hexdigest()
        or refresh_approval.get("selected_source") != selected_source
        or refresh_approval.get("resolved_manifest") != refresh_plan.get("resolved_manifest")
    ):
        raise SystemExit("invalid tracked refresh approval evidence")
manifest = {
    "official_kernel_freshness": json.loads(pathlib.Path(os.environ["PROV_KERNELSU_FRESHNESS"]).read_text()),
    "schema_version": 3,
    "repository": {"commit": os.environ["PROV_REPOSITORY_COMMIT"]},
    "compiler_identity": compiled_config_inventory["compiler_identity"],
    "feature_audit": compiled_config_inventory["feature_audit"],
    "compiler_cache": json.load(open(os.environ["PROV_CCACHE_EVIDENCE"], encoding="utf-8")),
    "selected_linker": {
        "evidence": "pinned build-tool provenance",
        "version": os.environ["PROV_LLD_VERSION"],
        **file_record(os.environ["PROV_LLD"]),
    },
    "verification_status": "build-verified-not-boot-tested",
    "refresh_review": {
        "plan_sha256": hashlib.sha256(refresh_plan_bytes).hexdigest(),
        "approval": refresh_approval,
        "approval_sha256": hashlib.sha256(refresh_approval_path.read_bytes()).hexdigest(),
    },
    "source": selected_source,
    "resolved_manifest": {
        "path": os.environ["PROV_RESOLVED_MANIFEST_PATH"],
        "sha256": os.environ["PROV_RESOLVED_MANIFEST_SHA256"],
        "project_count": int(os.environ["PROV_RESOLVED_MANIFEST_PROJECT_COUNT"]),
        "verified_file": file_record(os.environ["PROV_PINNED_MANIFEST"]),
    },
    "dependencies": {
        "freshness": {
            "verified_against_live_refs": True,
            "policy": "exact-selected-LTS-head-and-component-refs",
            "phases": ["pre_build", "post_compile", "pre_package"],
            "network_retry": {
                "attempts": 5,
                "fixed_delay_seconds": 5,
                "tls_verification": "required",
            },
        },
        "kernel/common": {
            "pinned_source_commit": os.environ["PROV_COMMON_SOURCE_COMMIT"],
            "source_mode": os.environ["PROV_SOURCE_MODE"],
            "source_branch_ref": os.environ["PROV_SOURCE_BRANCH_REF"],
            "derived_clean_flags_commit": os.environ["PROV_COMMON_DERIVED_COMMIT"],
            "derived_commit_parent": os.environ["PROV_COMMON_SOURCE_COMMIT"],
            "derived_commit_subject": os.environ["PROV_COMMON_DERIVED_SUBJECT"],
        },
        "WildKernels-feature-review": {
            "reviewed_upstream_commit": os.environ["PROV_WILDKERNELS_FEATURE_REVIEW_COMMIT"],
            "role": "review reference; all consumed sources are pinned separately",
        },
        "WildKernels-selected-updates": {
            "reviewed_through_commit": os.environ["PROV_WILDKERNELS_UPDATES_THROUGH_COMMIT"],
            "scope": "Android 12/5.10 current WildKernels changes reviewed through e0ecd61219baaa0c3eae821246e31136302fd0dc (2026-10-01); preserved compiler/Full-LTO, device, cache and single-Image exceptions; refreshed artifact/source postconditions and build/runtime evidence remain pending",
        },
        "KernelSU-Next": {
            "commit": os.environ["PROV_KERNELSU_COMMIT"],
            "official_sync": {
                "repository": os.environ["PROV_KERNELSU_OFFICIAL_REPOSITORY"],
                "branch": os.environ["PROV_KERNELSU_OFFICIAL_BRANCH"],
                "commit": os.environ["PROV_KERNELSU_BASE_COMMIT"],
                "version_code": int(os.environ["PROV_KERNELSU_VERSION"]),
                "version_tag": os.environ["PROV_KERNELSU_TAG"],
            },
            "manager": {
                "repository": "https://github.com/KernelSU-Next/KernelSU-Next",
                "workflow": os.environ["PROV_KERNELSU_MANAGER_WORKFLOW"],
                "run_id": int(os.environ["PROV_KERNELSU_MANAGER_RUN_ID"]),
                "run_url": os.environ["PROV_KERNELSU_MANAGER_URL"],
                "source_commit": os.environ["PROV_KERNELSU_MANAGER_SOURCE_COMMIT"],
            },
            "version_tag_object": os.environ["PROV_KERNELSU_TAG_OBJECT"],
            "version_tag_commit": os.environ["PROV_KERNELSU_TAG_COMMIT"],
            "setup_branch": "dev-susfs",
            "setup_script": file_record(os.environ["PROV_KERNELSU_SETUP_SCRIPT"]),
        },
        "SUSFS": {
            "commit": os.environ["PROV_SUSFS_COMMIT"],
            "setup_branch": "gki-android12-5.10",
        },
        "susfs_patches": json.load(open(os.environ["PROV_SUSFS_PATCH_CONTRACT"], encoding="utf-8")),
        "susfs_statfs_context": json.load(open(os.environ["PROV_SUSFS_STATFS_CONTEXT"], encoding="utf-8")),
        "susfs_read_context": json.load(open(os.environ["PROV_SUSFS_READ_CONTEXT"], encoding="utf-8")),
        "kernelsu_kbuild_context": json.load(open(os.environ["PROV_KERNELSU_KBUILD_CONTEXT"], encoding="utf-8")),
        "kernel_patches": {"commit": os.environ["PROV_KERNEL_PATCHES_COMMIT"]},
        "AnyKernel3": {
            "commit": os.environ["PROV_ANYKERNEL_COMMIT"],
            "setup_branch": "gki-2.0",
        },
        "Baseband-guard": {
            "commit": os.environ["PROV_BASEBAND_GUARD_COMMIT"],
            "setup_script": file_record(os.environ["PROV_BBG_SETUP_SCRIPT"]),
        },
        "Droidspaces-OSS": {
            "commit": os.environ["PROV_DROIDSPACES_COMMIT"]
        },
        "nomount": compiled_config_inventory["nomount_identity"],
        "pahole": {
            "repository": os.environ["PROV_PAHOLE_REPOSITORY"],
            "tag": os.environ["PROV_PAHOLE_TAG"],
            "tag_object": os.environ["PROV_PAHOLE_TAG_OBJECT"],
            "commit": os.environ["PROV_PAHOLE_COMMIT"],
        },
    },
    "btf_patches": {
        "applied": [
            {
                "path": ".github/actions/btf/patches/0001-libbpf-remove-feature-detection-BTF.patch",
                **file_record(os.environ["PROV_BTF_LIBBPF_PATCH"]),
            },
            {
                "path": ".github/actions/btf/patches/0002-resolve_btfids-inherit-host-linker-flags.patch",
                **file_record(os.environ["PROV_BTF_RESOLVER_PATCH"]),
            },
        ],
        "host_compatibility": {
            "path": ".github/patches/android12-5.10-resolve-btfids-host-cflags.patch",
            "reason": "propagate the hermetic host sysroot to resolve_btfids libsubcmd on glibc >= 2.38",
            **file_record(os.environ["PROV_BTF_HOST_COMPAT_PATCH"]),
        },
        "sublevel_43_only": {
            "path": ".github/actions/btf/patches/0001-ANDROID-GKI-rework-the-ANDROID_KABI_USE-macro-to-not.patch",
            **file_record(os.environ["PROV_BTF_KABI_PATCH"]),
        },
        "retained_but_disabled_at_upstream_3357b859": [
            {
                "path": ".github/actions/btf/patches/0003-btf-emit-xdp-buff.patch",
                **file_record(os.environ["PROV_BTF_XDP_PATCH"]),
            },
            {
                "path": ".github/actions/btf/patches/0004-resolve_btfids-elf-word.patch",
                **file_record(os.environ["PROV_BTF_ELF_WORD_PATCH"]),
            },
        ],
    },
    "performance_patches": [
        {
            "path": "common/mem_opt_prefetch.patch",
            **file_record(os.environ["PROV_PERFORMANCE_PREFETCH_PATCH"]),
        },
        {
            "path": "common/clear_page_16bytes_align.patch",
            **file_record(os.environ["PROV_PERFORMANCE_ALIGN_PATCH"]),
        },
    ],
    "wild_full_feature_backports": {
        "ntsync": {
            "source_repository_commit": os.environ["PROV_KERNEL_PATCHES_COMMIT"],
            "patches": [
                {
                    "path": "common/ntsync/ntsync_compat_android12-5.10.patch",
                    **file_record(os.environ["PROV_NTSYNC_COMPAT_PATCH"]),
                },
                {
                    "path": "common/ntsync/ntsync_base.patch",
                    **file_record(os.environ["PROV_NTSYNC_BASE_PATCH"]),
                },
            ],
        },
        "fuse_bpf": {
            "source_repository": "https://android.googlesource.com/kernel/common",
            "reviewed_v1_1_squash_commit": os.environ["PROV_FUSE_BPF_BACKPORT_SOURCE_COMMIT"],
            "android13_5_10_base_commit": os.environ["PROV_FUSE_BPF_BACKPORT_5_10_BASE_COMMIT"],
            "android13_5_10_selected_tip_commit": os.environ["PROV_FUSE_BPF_BACKPORT_5_10_TIP_COMMIT"],
            "android12_compile_oracle": {
                "repository": os.environ["PROV_FUSE_BPF_ANDROID12_ORACLE_REPOSITORY"],
                "tree_commit": os.environ["PROV_FUSE_BPF_ANDROID12_ORACLE_COMMIT"],
                "preparation_commit": os.environ["PROV_FUSE_BPF_ANDROID12_PREPARATION_COMMIT"],
                "conflict_resolved_v1_commit": os.environ["PROV_FUSE_BPF_ANDROID12_V1_COMMIT"],
                "fix_tip_commit": os.environ["PROV_FUSE_BPF_ANDROID12_FIX_TIP_COMMIT"],
                "abi_fix_commit": os.environ["PROV_FUSE_BPF_ANDROID12_ABI_FIX_COMMIT"],
                "readdir_sha256": os.environ["PROV_FUSE_BPF_ANDROID12_READDIR_SHA256"],
            },
            "path": ".github/patches/android12-5.10-fuse-bpf-v1.1-backport.patch",
            **file_record(os.environ["PROV_FUSE_BPF_BACKPORT_PATCH"]),
        },
    },
    "toolchain_compatibility_patches": [
        {
            "path": ".github/patches/clang-r487747c-global-stackprotector.patch",
            "reason": "preserve Android 12 global stack protector and __stack_chk_guard KMI with Clang 17",
            **file_record(os.environ["PROV_TOOLCHAIN_COMPAT_PATCH"]),
        },
    ],
    "component_identities": {
        "KernelSU-Next": {
            "integration": "common/drivers/kernelsu symlink to pinned repository",
            "source_commit": os.environ["PROV_KERNELSU_COMMIT"],
            "official_sync_commit": os.environ["PROV_KERNELSU_BASE_COMMIT"],
            "version_code": int(os.environ["PROV_KERNELSU_VERSION"]),
            "version_tag": os.environ["PROV_KERNELSU_TAG"],
            "manager_url": os.environ["PROV_KERNELSU_MANAGER_URL"],
            "selinux_hide_linkage": selinux_hide_linkage_identity(),
        },
        "SUSFS": {
            "integration": "version header copied from pinned repository",
            "source_commit": os.environ["PROV_SUSFS_COMMIT"],
            "version": os.environ["PROV_SUSFS_VERSION"],
            "integrated_version_header": file_record(os.environ["PROV_SUSFS_HEADER"]),
        },
        "Baseband-guard": {
            "integration": "common/security/baseband-guard symlink to pinned repository",
            "source_commit": os.environ["PROV_BASEBAND_GUARD_COMMIT"],
            "source_tree": os.environ["PROV_BBG_TREE"],
            "embedded_version": os.environ["PROV_BBG_VERSION"],
        },
        "nomount": {
            "integration": "common/fs/nomount symlink to pinned kernel/src tree",
            "source_commit": os.environ["PROV_NOMOUNT_COMMIT"],
            "kernel_source_tree": os.environ["PROV_NOMOUNT_KERNEL_SOURCE_TREE"],
            "module_asset_sha256": os.environ["PROV_NOMOUNT_MODULE_ASSET_SHA256"],
        },
    },
    "toolchain": {
        "name": os.environ["PROV_TOOLCHAIN_NAME"],
        "source_repository_commit": os.environ["PROV_TOOLCHAIN_REPOSITORY_COMMIT"],
        "tree_sha256": os.environ["PROV_TOOLCHAIN_TREE_SHA256"],
        "transport_archive_sha256": os.environ["PROV_TOOLCHAIN_ARCHIVE_TRANSPORT_SHA256"],
        "clang": {
            "version": os.environ["PROV_CLANG_VERSION"],
            **file_record(os.environ["PROV_CLANG"]),
        },
        "lld": {
            "version": os.environ["PROV_LLD_VERSION"],
            **file_record(os.environ["PROV_LLD"]),
        },
    },
    "inputs": {
        "target_version": os.environ["PROV_TARGET_VERSION"],
        "sublevel": os.environ["PROV_SUBLEVEL"],
        "os_patch_level": os.environ["PROV_OS_PATCH_LEVEL"],
        "feature_set": os.environ["PROV_FEATURE_SET"],
        "lto_mode": os.environ["PROV_LTO_MODE"],
        "output_filename": os.environ["PROV_OUTPUT_NAME"],
        "calibration_approval": "reproducibility/latest-component-refresh-approval.json",
        "config_hash_calibration_source": os.environ["PROV_CONFIG_HASH_CALIBRATION_SOURCE"],
        "status": "experimental-toolchain-candidate",
        "candidate": True,
    },
    "source_date_epoch": {
        "seconds": epoch,
        "utc": datetime.datetime.fromtimestamp(
            epoch, datetime.timezone.utc
        ).isoformat().replace("+00:00", "Z"),
    },
    "embedded_versions": {
        "Image": os.environ["PROV_NORMAL_RELEASE"],
    },
    "normalized_config": {
        "expected_sha256": os.environ["PROV_EXPECTED_CONFIG_SHA256"],
        "normalization": (
            "Only CONFIG_UNUSED_KSYMS_WHITELIST temporary path replaced "
            "with <temporary-path>."
        ),
        **file_record(os.environ["PROV_CONFIG"]),
    },
    "compiled_config_inventory": compiled_config_inventory,
    "payloads": {
        "Image": file_record(os.environ["PROV_NORMAL_IMAGE"]),
    },
    "flash_zip": {
        "filename": archive_path.name,
        **file_record(archive_path),
        "inventory": inventory,
    },
}
output.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
PY

  [[ ! -e "$OUTPUT_PROVENANCE" ]] ||
    die "refusing to overwrite existing output: $OUTPUT_PROVENANCE"
  mv "$staged_manifest" "$OUTPUT_PROVENANCE"
  [[ -s "$OUTPUT_PROVENANCE" ]] || die "provenance manifest is empty"
  publish_file_no_clobber "$BBG_SOURCE_CONTRACT_STAGED" "$BBG_SOURCE_CONTRACT"
  python3 "$CACHE_CORRECTNESS_TOOL" snapshot \
    "$compiled_config_inventory" "$OUTPUT_PROVENANCE" "$OUTPUT_ZIP" \
    "$CACHE_CORRECTNESS_OUTPUT"
  if [[ -n "${GKI_CACHE_REFERENCE_SNAPSHOT:-}" ]]; then
    require_file "$GKI_CACHE_REFERENCE_SNAPSHOT"
    python3 "$CACHE_CORRECTNESS_TOOL" compare \
      "$GKI_CACHE_REFERENCE_SNAPSHOT" "$CACHE_CORRECTNESS_OUTPUT" \
      --output "${CACHE_CORRECTNESS_OUTPUT%.json}.comparison.json"
  fi
  python3 "$RUNTIME_VALIDATION_TOOL" template \
    "$compiled_config_inventory" "$OUTPUT_PROVENANCE" \
    "$RUNTIME_VALIDATION_TEMPLATE"
  python3 "$PSTORE_AUDIT_TOOL" template \
    "$compiled_config_inventory" "$OUTPUT_PROVENANCE" \
    "$PSTORE_AUDIT_TEMPLATE"
  python3 "$BBG_CONTRACT_TOOL" runtime-template \
    "$compiled_config_inventory" "$OUTPUT_PROVENANCE" \
    "$BBG_SOURCE_CONTRACT" "$BBG_RUNTIME_TEMPLATE"
  printf 'Build complete: %s\nProvenance: %s\n' \
    "$OUTPUT_ZIP" "$OUTPUT_PROVENANCE"
}

main() {
  if [[ "${SOURCE_ONLY:-0}" == 1 ]]; then
    verify_file_sha256 "$PINNED_MANIFEST" "$RESOLVED_MANIFEST_SHA256"
    python3 "$WORKSPACE/tools/refresh_source_contract.py" prepare "$PINNED_MANIFEST" "$BUILD_DIR"
    export TMPDIR="$BUILD_DIR/tmp" PYTHONPYCACHEPREFIX="$BUILD_DIR/pycache"
    python3 "$WORKSPACE/tools/kernelsu_official_freshness.py" \
      --workspace "$WORKSPACE" --family android12 --phase pre_build \
      --output "$BUILD_DIR/kernelsu-official-freshness.json"
    load_nomount_contract
    clone_exact_repository kernel_patches "$KERNEL_PATCHES_DIR" \
      https://github.com/WildKernels/kernel_patches.git "$KERNEL_PATCHES_COMMIT"
    clone_exact_repository AnyKernel3 "$ANYKERNEL_DIR" \
      https://github.com/WildKernels/AnyKernel3.git "$ANYKERNEL_COMMIT"
    pin_common_head
    set_fixed_timestamp
    extract_and_assert_target
  else
  [[ -n "${GKI_CCACHE_DIR:-}" ]] || die "compiler cache is required; refusing uncached fallback"
  [[ "$GKI_CCACHE_DIR" = /* && -d "$GKI_CCACHE_DIR" && ! -L "$GKI_CCACHE_DIR" && -O "$GKI_CCACHE_DIR" ]] ||
    die "compiler cache directory is missing or unsafe"
  [[ "${GKI_CCACHE_EXPECT_EMPTY:-}" == true || "${GKI_CCACHE_EXPECT_EMPTY:-}" == false ]] ||
    die "compiler cache initial-state contract is missing"
  [[ "$FEATURE_SET" == "FULL" ]] || die "feature set must remain FULL"
  [[ "$LTO_MODE" == "full" ]] || die "LTO mode must be full"
  preflight_host_compilers
  verify_file_sha256 "$BTF_KABI_PATCH" \
    "f07f7b0c3656d70fb82ac1c548d7ac37a2f641b3afc4e2e28713d946fa740776"
  verify_file_sha256 "$BTF_LIBBPF_PATCH" \
    "9d080fb2b95f66650372c761c70dc4986963bf9b773a5cc21388754ad0c5eb26"
  verify_file_sha256 "$BTF_RESOLVER_PATCH" \
    "54fc9834742032495a38ab898fad2a0a2e06a8ed401afe9253bdc2741769fa11"
  verify_file_sha256 "$BTF_XDP_PATCH" \
    "a10713384bfb3068713b69ac1cd45074bbcbb73cd3cbd117c88116247dcc9fe3"
  verify_file_sha256 "$BTF_ELF_WORD_PATCH" \
    "dd0006e9f4663fd1e23cea08fc62532fb66b054bba26088e3d435736bfd56d31"
  verify_file_sha256 "$BTF_HOST_COMPAT_PATCH" \
    "537976e21cb8e9e5fcd172be15952539d7870a740b415c4e641ca5f8917a69f9"
  require_file "$REFRESH_APPROVAL_EVIDENCE"
  require_file "$PINNED_MANIFEST"
  require_file "$RELEASE_RESOLVER"
  require_file "$CONFIG_INVENTORY_TOOL"
  require_file "$CACHE_CORRECTNESS_TOOL"
  [[ -x "$WORKSPACE/tools/ccache-clang-wrapper.sh" ]] ||
    die "ccache clang wrapper is missing or not executable"
  require_file "$WORKSPACE/tools/ccache_contract.py"
  require_file "$RUNTIME_VALIDATION_TOOL"
  require_file "$PSTORE_AUDIT_TOOL"
  require_file "$BBG_CONTRACT_TOOL"
  load_nomount_contract
  [[ "$(git -C "$WORKSPACE" rev-parse --show-toplevel)" == "$WORKSPACE" ]] ||
    die "GITHUB_WORKSPACE is not the repository root"
  [[ ! -e "$OUTPUT_ZIP" ]] ||
    die "refusing to overwrite existing output: $OUTPUT_ZIP"
  [[ ! -e "$OUTPUT_PROVENANCE" ]] ||
    die "refusing to overwrite existing output: $OUTPUT_PROVENANCE"
  [[ ! -e "$CACHE_CORRECTNESS_OUTPUT" ]] ||
    die "refusing to overwrite existing output: $CACHE_CORRECTNESS_OUTPUT"
  [[ ! -e "$CCACHE_EVIDENCE_OUTPUT" ]] ||
    die "refusing to overwrite existing output: $CCACHE_EVIDENCE_OUTPUT"
  [[ ! -e "$RUNTIME_VALIDATION_TEMPLATE" ]] ||
    die "refusing to overwrite existing output: $RUNTIME_VALIDATION_TEMPLATE"
  [[ ! -e "$PSTORE_AUDIT_TEMPLATE" ]] ||
    die "refusing to overwrite existing output: $PSTORE_AUDIT_TEMPLATE"
  [[ ! -e "$BBG_SOURCE_CONTRACT" ]] ||
    die "refusing to overwrite existing output: $BBG_SOURCE_CONTRACT"
  [[ ! -e "$BBG_RUNTIME_TEMPLATE" ]] ||
    die "refusing to overwrite existing output: $BBG_RUNTIME_TEMPLATE"

  assert_source_contract
  prepare_build_dir
  assert_latest_component_refs pre_build
  printf 'Build directory: %s\n' "$BUILD_DIR"
  setup_build_environment
  seed_kernel_source
  sync_kernel_source
  pin_common_head
  set_fixed_timestamp
  extract_and_assert_target
  fi
  apply_kernel_fixes
  setup_kernelsu
  setup_susfs
  setup_nomount
  setup_bbg
  setup_networking
  setup_droidspaces
  setup_ntsync
  setup_fuse_bpf
  apply_ptrace_patch
  apply_unicode_fix
  apply_performance_allowlist
  apply_toolchain_compatibility
  setup_misc
  setup_btf
  enforce_official_config_oracle
  apply_kernel_branding
  remove_protected_exports
  clean_kernel_flags
  assert_no_rejects
  if [[ "$SOURCE_ONLY" == 1 ]]; then
    prepare_experimental_source_config
    prepare_legacy_source_config
    python3 "$WORKSPACE/tools/kernelsu_kbuild_context.py" preflight \
      "$BUILD_DIR" "$KERNELSU_COMMIT" "$KERNELSU_VERSION" "$KERNELSU_TAG"
    python3 "$WORKSPACE/tools/refresh_source_contract.py" finish "$PINNED_MANIFEST" "$BUILD_DIR"
    return
  fi
  prepare_experimental_toolchain
  prepare_legacy_build
  build_normal_kernel
  assert_dependency_pins
  assert_latest_component_refs post_compile
  assert_latest_component_refs pre_package
  verify_compiled_outputs
  package_anykernel
  verify_flash_archive
  write_provenance_manifest
}

main "$@"
