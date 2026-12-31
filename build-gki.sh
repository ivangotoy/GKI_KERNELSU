#!/usr/bin/env bash
# Android 12 / 5.10 GKI from the pins in upstreams.json and manifests/.
# prepare: sync the manifest, fetch every component and apply every patch.
# compile: one kernel.org LLVM 17 Full LTO build, verify the Image, package one ZIP.
set -Eeuo pipefail

WORKSPACE="${GITHUB_WORKSPACE:-$(pwd -P)}"
readonly WORKSPACE
readonly PHASE="${1:-}"
[[ "$#" == 1 && ( "$PHASE" == prepare || "$PHASE" == compile ) ]] || {
  echo "usage: $0 prepare|compile" >&2; exit 2;
}
readonly FAMILY="android12-5.10"
PINS="$(python3 "$WORKSPACE/tools/components.py" env "$FAMILY" --workspace "$WORKSPACE")"
eval "$PINS"
readonly COMMON_COMMIT KERNEL_VERSION BAKASU_COMMIT SUSFS_COMMIT KERNEL_PATCHES_COMMIT ANYKERNEL_COMMIT
readonly BASEBAND_GUARD_COMMIT DROIDSPACES_COMMIT NOMOUNT_COMMIT MANIFEST_COMMIT
readonly TARGET_VERSION="android12-5.10"
readonly FEATURE_SET="FULL"
readonly LTO_MODE="full"
readonly KMI_GENERATION="9"
readonly SOURCE_BRANCH_REF="refs/heads/android12-5.10-lts"
readonly SELECTED_HEAD_COMMIT="$COMMON_COMMIT"
readonly SELECTED_KERNEL_VERSION="$KERNEL_VERSION"
readonly MANIFEST_BRANCH="common-android12-5.10-lts"
readonly MANIFEST_HEAD="$MANIFEST_COMMIT"
readonly KERNELSU_COMMIT="$BAKASU_COMMIT"
readonly BAKASU_REPOSITORY="https://git.digtvbg.com/ivangotoy/BakaSU.git"
readonly NOMOUNT_REPOSITORY="https://git.digtvbg.com/ivangotoy/nomount.git"
readonly REPO_LAUNCHER_COMMIT="97dc5c1bd9527c2abe2183b16a4b7ef037dc34a7"
readonly REPO_LAUNCHER_SHA256="6cba294d6218bbd4a1500598207b3979c752c7a122aef9429e4d7fef688833b5"
readonly PAHOLE_REPOSITORY="https://github.com/acmel/dwarves.git"
readonly PAHOLE_TAG="v1.31"
readonly PAHOLE_COMMIT="1f2805b6eef104df3125143c949b391f6122e5b9"
readonly CACHE_DIR="${GKI_KERNEL_CACHE:-/home/gki/gki-kernel-cache/kernel}"
readonly TOOLCHAIN_NAME="llvm-17.0.6-x86_64"
readonly TOOLCHAIN_TREE_SHA256="ed1f40153ecf07d64802887ba9a43276876a8fdc0aa4f47624f06e454110c0b9"
readonly TOOLCHAIN_ARCHIVE_SHA256="46d90a2bc7f89ecf97a9ca7bdb5268bef9076091ed6d422d41953259a0dd522b"
readonly TOOLCHAIN_CLANG_SHA256="b02069bffbac33abe7728c8373d175f817d757d255028139bd2168a9a75eb373"
readonly TOOLCHAIN_LLD_SHA256="818de1322bfba07c26220eeabf33b744fd12e033ec945a953980d662286185a6"
readonly TOOLCHAIN_CLANG_VERSION="ClangBuiltLinux clang version 17.0.6 (https://github.com/llvm/llvm-project.git 6009708b4367171ccdbf4b5905cb6a803753fe18)"
readonly TOOLCHAIN_LLD_VERSION="ClangBuiltLinux LLD 17.0.6 (compatible with GNU linkers)"
readonly TOOLCHAIN_CACHE_DIR="/home/gki/Downloads/GKI-toolchain-cache/llvm-17.0.6"
readonly TOOLCHAIN_ARCHIVE_NAME="${TOOLCHAIN_NAME}.tar.xz"
readonly TOOLCHAIN_ARCHIVE_URL="https://cdn.kernel.org/pub/tools/llvm/files/${TOOLCHAIN_ARCHIVE_NAME}"
readonly OUTPUT_NAME="gki-a12-${KERNEL_VERSION}.zip"
readonly PROVENANCE_NAME="${OUTPUT_NAME%.zip}.provenance.json"
readonly EXPECTED_KERNEL_RELEASE="${KERNEL_VERSION}-android12-Wild"
readonly CLEAN_FLAGS_COMMIT_SUBJECT="Wild: Clean Dirty Flag"
readonly MAX_NETWORK_ATTEMPTS="5"
readonly NETWORK_RETRY_DELAY="5"
readonly MAX_SYNC_ATTEMPTS="5"
readonly INIT_TIMEOUT="5m"
readonly CLONE_TIMEOUT="20m"
readonly DOWNLOAD_TIMEOUT="300"
readonly SYNC_TIMEOUT="15m"
readonly SYNC_RETRY_DELAY="5"
readonly HOST_CC_COMMAND="env PATH=/usr/bin:/bin /usr/bin/clang"
readonly HOST_CXX_COMMAND="env PATH=/usr/bin:/bin /usr/bin/clang++"

readonly PINNED_MANIFEST="${WORKSPACE}/manifests/${FAMILY}.xml"
RESOLVED_MANIFEST_PROJECT_COUNT="$(grep -c '<project ' "$PINNED_MANIFEST")"
readonly RESOLVED_MANIFEST_PROJECT_COUNT
readonly BUILD_DIR="/home/gki/gki-build-${KERNEL_VERSION}-lts-head-${COMMON_COMMIT:0:7}-llvm17-fulllto"
BUILD_LOCK="${BUILD_DIR}.lock"
readonly BUILD_LOCK
BUILD_DIR_OWNED="0"

cleanup_build_dir() {
  local rc=$?
  if [[ "$BUILD_DIR_OWNED" == "1" && -d "$BUILD_DIR" && ! -L "$BUILD_DIR" ]]; then
    rm -rf -- "$BUILD_DIR"
  fi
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
readonly BASEBAND_GUARD_SETUP_SCRIPT="${BUILD_DIR}/baseband-guard-setup.sh"
readonly NORMAL_IMAGE="${BUILD_DIR}/Image"
readonly NORMAL_CONFIG="${BUILD_DIR}/normal.config"
readonly NORMAL_BUILD_LOG="${BUILD_DIR}/normal-build.log"
readonly OUTPUT_DIR="${GKI_OUTPUT_DIR:-$WORKSPACE}"
readonly OUTPUT_ZIP="${OUTPUT_DIR}/${OUTPUT_NAME}"
readonly OUTPUT_PROVENANCE="${OUTPUT_DIR}/${PROVENANCE_NAME}"
readonly BTF_PATCH_DIR="${WORKSPACE}/patches/btf"
readonly BTF_LIBBPF_PATCH="${BTF_PATCH_DIR}/0001-libbpf-remove-feature-detection-BTF.patch"
readonly BTF_RESOLVER_PATCH="${BTF_PATCH_DIR}/0002-resolve_btfids-inherit-host-linker-flags.patch"
readonly BTF_HOST_COMPAT_PATCH="${WORKSPACE}/patches/android12-5.10-resolve-btfids-host-cflags.patch"
readonly BBR3_CTX_OWNERSHIP_PATCH="${WORKSPACE}/patches/android12-5.10-bbr3-ctx-ownership.patch"
readonly NFT_PERNET_GENCURSOR_PATCH="${WORKSPACE}/patches/android12-5.10-nf-tables-pernet-gencursor.patch"
readonly MASS_STORAGE_DVD_PATCH="${WORKSPACE}/patches/android12-5.10-mass-storage-dvd.patch"
readonly AMNEZIAWG_PATCH="${WORKSPACE}/patches/amneziawg-v3.1.20260906-in-tree.patch"
readonly USERNS_CAP_PATCH="${WORKSPACE}/patches/android12-5.10-userns-require-cap-sys-admin.patch"
readonly NTSYNC_PERM_RETRY_PATCH="${WORKSPACE}/patches/ntsync-dev-node-permission-retry.patch"
readonly MANIFEST_URL="https://android.googlesource.com/kernel/manifest"

COMMON_PINNED_SOURCE_HEAD=""
COMMON_DERIVED_BUILD_HEAD=""
KERNELSU_VERSION=""
KERNELSU_TAG=""
CLANG_BIN=""
REPOSITORY_COMMIT=""
SUSFS_VERSION=""
BBG_VERSION=""
PAHOLE_VERSION=""
BUILD_CC="clang"
BUILD_CXX="clang++"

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

git_clone_once() {
  local target="$1"
  shift

  safe_remove_tree "$target"
  timeout "$CLONE_TIMEOUT" git clone "$@" "$target"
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
  shift 4

  retry_network "$label fetch" timeout "$INIT_TIMEOUT" \
    git -C "$repository" fetch --force --no-tags "$@" "$remote" "$commit"
  git -C "$repository" checkout --detach --force "$commit"
  assert_git_head "$repository" "$commit" "$label"
}

clone_exact_repository() {
  local label="$1"
  local target="$2"
  local repository="$3"
  local commit="$4"
  shift 4

  safe_remove_tree "$target"
  git init -q "$target"
  git -C "$target" remote add origin "$repository"
  fetch_checkout_assert "$target" origin "$commit" "$label" "$@"
}

assert_latest_component_refs() {
  stage "component freshness: $1"
  python3 "$WORKSPACE/tools/components.py" fresh "$1" --family "$FAMILY" --workspace "$WORKSPACE"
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
  assert_config_explicitly_disabled "$config_file" CONFIG_DEFAULT_BBR3
  assert_config_enabled "$config_file" CONFIG_DEFAULT_CUBIC
  assert_config_value "$config_file" CONFIG_DEFAULT_TCP_CONG '"cubic"'
  assert_config_enabled "$config_file" CONFIG_KSU
  assert_config_enabled "$config_file" CONFIG_KSU_SUSFS
  assert_config_enabled "$config_file" CONFIG_KSU_SUSFS_OPEN_REDIRECT
  if grep -Fqx 'config KSU_SUSFS_PRIORITY_UID_FILTER' "$KERNEL_DIR/BakaSU/kernel/Kconfig"; then
    assert_config_enabled "$config_file" CONFIG_KSU_SUSFS_PRIORITY_UID_FILTER
  fi
  assert_config_enabled "$config_file" CONFIG_BBG
  assert_config_enabled "$config_file" CONFIG_DEBUG_INFO_BTF
  assert_config_enabled "$config_file" CONFIG_CIFS_XATTR
}

# The launcher runs before any source check: take it only at its pinned commit and hash.
download_repo_launcher() {
  local encoded candidate="${REPO_BIN}.download"
  rm -f -- "$candidate"
  encoded="$(curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --connect-timeout 30 --max-time "$DOWNLOAD_TIMEOUT" \
    "https://gerrit.googlesource.com/git-repo/+/${REPO_LAUNCHER_COMMIT}/repo?format=TEXT")" || return
  printf '%s' "$encoded" | base64 --decode > "$candidate" || { rm -f -- "$candidate"; return 1; }
  if [[ "$(sha256sum "$candidate" | awk '{print $1}')" != "$REPO_LAUNCHER_SHA256" ]]; then
    rm -f -- "$candidate"
    printf 'ERROR: repo launcher hash mismatch\n' >&2
    return 1
  fi
  chmod 700 "$candidate" && mv -- "$candidate" "$REPO_BIN"
}

setup_build_environment() {
  stage "r7 setup-build-environment"
  mkdir -p "$KERNEL_DIR" "$REPO_DIR"

  local git_config="${BUILD_DIR}/gitconfig"
  git config --file "$git_config" user.name "github-actions[bot]"
  git config --file "$git_config" user.email "github-actions[bot]@users.noreply.github.com"
  export GIT_CONFIG_GLOBAL="$git_config"

  retry_network "repo launcher download" download_repo_launcher

  # Only the pinned trees are used: fetch each pin alone, without history.
  clone_exact_repository kernel_patches "$KERNEL_PATCHES_DIR" \
    https://github.com/WildKernels/kernel_patches.git "$KERNEL_PATCHES_COMMIT" --depth=1
  clone_exact_repository AnyKernel3 "$ANYKERNEL_DIR" \
    https://github.com/WildKernels/AnyKernel3.git "$ANYKERNEL_COMMIT" --depth=1
}

seed_kernel_source() {
  stage "seed kernel source cache"
  require_dir "$CACHE_DIR"
  require_file "$CACHE_DIR/common/Makefile"
  rsync -a --delete "$CACHE_DIR/" "$KERNEL_DIR/"

  safe_remove_tree "$KERNEL_DIR/out"
  safe_remove_tree "$KERNEL_DIR/common/out"
  safe_remove_tree "$KERNEL_DIR/BakaSU"
  safe_remove_tree "$KERNEL_DIR/Baseband-guard"
  safe_remove_tree "$KERNEL_DIR/Droidspaces-OSS"
  safe_remove_tree "$KERNEL_DIR/susfs4ksu"
}

install_pinned_manifest() {
  local manifest=".repo/manifests/default.xml"
  require_file "$PINNED_MANIFEST"
  PINNED_MANIFEST_PATH="$PINNED_MANIFEST" \
  EXPECTED_PROJECT_COUNT="$RESOLVED_MANIFEST_PROJECT_COUNT" \
  EXPECTED_COMMON_COMMIT="$SELECTED_HEAD_COMMIT" \
  EXPECTED_COMMON_BRANCH="${SOURCE_BRANCH_REF#refs/heads/}" \
  EXPECTED_MANIFEST_BRANCH="$MANIFEST_BRANCH" \
    python3 <<'PY' || die "pinned resolved manifest failed validation"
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

# Runs as an `if` condition, where set -e is off: every step needs its own check.
initialize_manifest() {
  timeout "$INIT_TIMEOUT" "$REPO_BIN" init \
    --no-clone-bundle \
    -u "$MANIFEST_URL" \
    -b "$MANIFEST_BRANCH" \
    --repo-url=https://gerrit.googlesource.com/git-repo \
    --repo-rev="$REPO_LAUNCHER_COMMIT" \
    --depth=1 \
    --config-name < /dev/null || return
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
  stage "set fixed build timestamp from the kernel/common commit"
  local fixed_git_date
  SOURCE_DATE_EPOCH="$(git -C "$COMMON_DIR" show -s --format=%ct "$SELECTED_HEAD_COMMIT")"
  [[ "$SOURCE_DATE_EPOCH" =~ ^[1-9][0-9]+$ ]] || die "kernel/common commit time is malformed"
  export SOURCE_DATE_EPOCH
  export KBUILD_BUILD_USER=build-user KBUILD_BUILD_HOST=build-host
  export KBUILD_BUILD_TIMESTAMP
  KBUILD_BUILD_TIMESTAMP="$(date -u -d "@${SOURCE_DATE_EPOCH}" \
    '+%a %b %d %H:%M:%S UTC %Y')"
  fixed_git_date="$(date -u -d "@${SOURCE_DATE_EPOCH}" '+%Y-%m-%dT%H:%M:%SZ')"
  export GIT_AUTHOR_DATE="$fixed_git_date"
  export GIT_COMMITTER_DATE="$fixed_git_date"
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

setup_kernelsu() {
  stage "BakaSU pinned root integration"
  [[ ! -e "$COMMON_DIR/drivers/kernelsu" && ! -L "$COMMON_DIR/drivers/kernelsu" ]] ||
    die "refusing an existing kernelsu integration"
  clone_exact_repository BakaSU "$KERNEL_DIR/BakaSU" "$BAKASU_REPOSITORY" "$KERNELSU_COMMIT"
  retry_network "BakaSU tag fetch" timeout "$INIT_TIMEOUT" \
    git -C "$KERNEL_DIR/BakaSU" fetch -q --tags origin
  # A separate assignment: eval "$(...)" would hide a failing tool from set -e.
  BAKASU_IDENTITY="$(python3 "$WORKSPACE/tools/bakasu_identity.py" "$KERNEL_DIR/BakaSU")"; eval "$BAKASU_IDENTITY"
  ln -s "$(realpath --relative-to="$COMMON_DIR/drivers" "$KERNEL_DIR/BakaSU/kernel")" "$COMMON_DIR/drivers/kernelsu"
  local make_entry='obj-$(CONFIG_KSU) += kernelsu/'
  grep -Fqx "$make_entry" "$COMMON_DIR/drivers/Makefile" ||
    printf '\n%s\n' "$make_entry" >> "$COMMON_DIR/drivers/Makefile"
  grep -q 'source "drivers/kernelsu/Kconfig"' "$COMMON_DIR/drivers/Kconfig" ||
    sed -i '/endmenu/i source "drivers/kernelsu/Kconfig"' "$COMMON_DIR/drivers/Kconfig"
  set_config CONFIG_KSU y
  set_config CONFIG_KSU_MULTI_MANAGER_SUPPORT n
}

setup_susfs() {
  stage "r7 susfs"
  clone_repository SUSFS "$SUSFS_DIR" \
    --branch "gki-${TARGET_VERSION}" --single-branch \
    https://gitlab.com/simonpunk/susfs4ksu.git
  fetch_checkout_assert "$SUSFS_DIR" origin "$SUSFS_COMMIT" SUSFS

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
CONFIG_KSU_SUSFS_PRIORITY_UID_FILTER=y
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
    python3 "$WORKSPACE/tools/susfs_statx_context.py" \
      "50_add_susfs_in_gki-${TARGET_VERSION}.patch" fs/stat.c "$BUILD_DIR/susfs-statx-context.patch"
    apply_patch_required "$BUILD_DIR/susfs-statx-context.patch" -p1
    require_file fs/namei.c
    grep -Fq 'set_nameidata(nd, old_dfd, fake_filename)' fs/namei.c ||
      die "required android12-5.10 set_nameidata form is absent"
  )
  # Local BakaSU/SUSFS ABI and lifetime corrections (read hook, SELinux policy
  # wrappers, preinit recovery, priority filter worker, SUNRPC SELinux rule).
  apply_patch_required "$WORKSPACE/patches/android12-5.10-bakasu-susfs.patch" -d "$KERNEL_DIR" -p1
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
  stage "NoMount pinned built-in source integration"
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
}

baseband_guard_setup_once() {
  (
    cd "$KERNEL_DIR"
    timeout "$INIT_TIMEOUT" bash "$BASEBAND_GUARD_SETUP_SCRIPT" --cleanup || true
    timeout "$INIT_TIMEOUT" bash "$BASEBAND_GUARD_SETUP_SCRIPT"
  )
}

setup_bbg() {
  stage "r7 bbg"
  retry_network "Baseband-guard setup script download" \
    curl --fail --location --silent --show-error --connect-timeout 30 --max-time "$DOWNLOAD_TIMEOUT" \
      "https://raw.githubusercontent.com/vc-teahouse/Baseband-guard/${BASEBAND_GUARD_COMMIT}/setup.sh" \
      --output "$BASEBAND_GUARD_SETUP_SCRIPT"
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
    python3 "$WORKSPACE/tools/android12_bbr_context.py" \
      "$KERNEL_PATCHES_DIR/common/bbrv3/0001-net-tcp-backport-BBRv3-to-android12-5.10.patch" \
      "$COMMON_DIR/net/ipv4/sysctl_net_ipv4.c" "$BUILD_DIR/android12-bbr-context.patch"
    apply_patch_required "$BUILD_DIR/android12-bbr-context.patch" -p1
    if ! grep -qF 'int proc_dou8vec_minmax(' include/linux/sysctl.h; then
      apply_patch_required \
        "$KERNEL_PATCHES_DIR/common/bbrv3/sysctl_add_proc_dou8vec_minmax.patch" \
        -p1
      apply_patch_required \
        "$KERNEL_PATCHES_DIR/common/bbrv3/sysctl_fix_data-races_in_proc_dou8vec_minmax.patch" \
        -p1
    fi
    # Per-socket BBRv3 ctx ownership and flag-dispatched loss hook.
    apply_patch_required "$BBR3_CTX_OWNERSHIP_PATCH" -p1
    grep -Fq '#define TCP_CONG_HAS_LOSS_HOOK' include/net/tcp.h ||
      die "BBRv3 loss-hook flag is absent"
    if grep -Fq 'strncmp(ca_ops->name, "bbr3", 4)' net/ipv4/tcp_input.c; then
      die "BBRv3 name-compare loss hook remains"
    fi
  )
  set_config CONFIG_TCP_CONG_BBR3 y
  disable_config CONFIG_DEFAULT_BBR
  disable_config CONFIG_DEFAULT_BBR3
  set_config CONFIG_DEFAULT_CUBIC y
  set_config CONFIG_DEFAULT_TCP_CONG '"cubic"'

  apply_config_list <<'CONFIGS'
CONFIG_CIFS=y
CONFIG_NETWORK_FILESYSTEMS=y
CONFIG_NETFS_SUPPORT=y
CONFIG_KEYS=y
CONFIG_CIFS_XATTR=y
CONFIG_CIFS_POSIX=y
CONFIGS

  setup_nftables
  setup_amneziawg
  # NFSv4 client only; SUNRPC and lockd keep per-namespace state in net_generic.
  apply_config_list <<'CONFIGS'
CONFIG_NET_SCH_PIE=y
CONFIG_NET_SCH_FQ_PIE=y
CONFIG_NFS_FS=y
CONFIG_NFS_V2=n
CONFIG_NFS_V3=n
CONFIG_NFS_V4=y
CONFIG_NFS_SWAP=n
CONFIG_NFS_V4_1=y
CONFIG_NFS_V4_2=y
CONFIG_NFS_V4_1_MIGRATION=n
CONFIG_NFS_USE_LEGACY_DNS=n
CONFIG_NFS_USE_KERNEL_DNS=y
CONFIG_NFS_DISABLE_UDP_SUPPORT=y
CONFIG_NFS_V4_2_READ_PLUS=n
CONFIG_NFSD=n
CONFIGS
}

setup_nftables() {
  stage "nftables with the stock struct net layout"
  (
    cd "$COMMON_DIR"
    apply_patch_required "$NFT_PERNET_GENCURSOR_PATCH" -p1
    if grep -Fq 'struct netns_nftables' include/net/net_namespace.h; then
      die "struct net still carries the nf_tables member"
    fi
  )
  # The bridge family selects NETFILTER_FAMILY_BRIDGE, which grows struct netns_nf.
  apply_config_list <<'CONFIGS'
CONFIG_NF_TABLES=y
CONFIG_NF_TABLES_INET=y
CONFIG_NF_TABLES_NETDEV=y
CONFIG_NFT_NUMGEN=y
CONFIG_NFT_CT=y
CONFIG_NFT_COUNTER=y
CONFIG_NFT_CONNLIMIT=y
CONFIG_NFT_LOG=y
CONFIG_NFT_LIMIT=y
CONFIG_NFT_MASQ=y
CONFIG_NFT_REDIR=y
CONFIG_NFT_NAT=y
CONFIG_NFT_TUNNEL=y
CONFIG_NFT_OBJREF=y
CONFIG_NFT_QUEUE=n
CONFIG_NFT_QUOTA=y
CONFIG_NFT_REJECT=y
CONFIG_NFT_COMPAT=y
CONFIG_NFT_HASH=y
CONFIG_NFT_FIB_INET=y
CONFIG_NFT_XFRM=y
CONFIG_NFT_SOCKET=y
CONFIG_NFT_OSF=n
CONFIG_NFT_TPROXY=y
CONFIG_NFT_SYNPROXY=n
CONFIG_NF_DUP_NETDEV=n
CONFIG_NFT_DUP_NETDEV=n
CONFIG_NFT_FWD_NETDEV=n
CONFIG_NFT_FIB_NETDEV=n
CONFIG_NF_FLOW_TABLE=n
CONFIG_NF_TABLES_IPV4=y
CONFIG_NFT_DUP_IPV4=y
CONFIG_NFT_FIB_IPV4=y
CONFIG_NF_TABLES_ARP=y
CONFIG_NF_TABLES_IPV6=y
CONFIG_NFT_DUP_IPV6=y
CONFIG_NFT_FIB_IPV6=y
CONFIG_NF_TABLES_BRIDGE=n
CONFIGS
}

setup_amneziawg() {
  stage "AmneziaWG built in next to WireGuard"
  (
    cd "$COMMON_DIR"
    [[ ! -e drivers/net/amneziawg ]] || die "refusing an existing AmneziaWG tree"
    apply_patch_required "$AMNEZIAWG_PATCH" -p1
    python3 - <<'PY'
import pathlib
kconfig = pathlib.Path("drivers/net/Kconfig")
text = kconfig.read_text()
anchor, entry = "config EQUALIZER\n", 'source "drivers/net/amneziawg/Kconfig"\n\n'
if text.count(anchor) != 1 or entry in text:
    raise SystemExit("AmneziaWG Kconfig anchor changed")
kconfig.write_text(text.replace(anchor, entry + anchor, 1))
makefile = pathlib.Path("drivers/net/Makefile")
text = makefile.read_text()
anchor, entry = "obj-$(CONFIG_WIREGUARD) += wireguard/\n", "obj-$(CONFIG_AMNEZIAWG) += amneziawg/\n"
if text.count(anchor) != 1 or entry in text:
    raise SystemExit("AmneziaWG Makefile anchor changed")
makefile.write_text(text.replace(anchor, anchor + entry, 1))
PY
  )
  apply_config_list <<'CONFIGS'
CONFIG_AMNEZIAWG=y
CONFIG_AMNEZIAWG_DEBUG=n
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
    # Creating a user namespace requires CAP_SYS_ADMIN in the caller's namespace.
    apply_patch_required "$USERNS_CAP_PATCH" -p1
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
CONFIG_MACVLAN=y
CONFIGS

  # User-requested DroidSpaces optional CPU/process limits (not upstream requirements).
  apply_config_list <<'CONFIGS'
CONFIG_CGROUPS=y
CONFIG_CGROUP_SCHED=y
CONFIG_FAIR_GROUP_SCHED=y
CONFIG_CFS_BANDWIDTH=n
CONFIG_CGROUP_PIDS=n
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
    # Retry the /dev/ntsync permission pass until ueventd creates the node.
    apply_patch_required "$NTSYNC_PERM_RETRY_PATCH" -p1
  )
  require_file "$COMMON_DIR/drivers/misc/ntsync.c"
  grep -Fq 'NTSYNC_PERM_TRIES' "$COMMON_DIR/drivers/misc/ntsync.c" ||
    die "NTSync permission retry is absent"
  require_file "$COMMON_DIR/include/uapi/linux/ntsync.h"
  grep -Fq "config NTSYNC" "$COMMON_DIR/drivers/misc/Kconfig" ||
    die "NTSync Kconfig symbol is absent after the pinned backport"
  grep -Fq 'obj-$(CONFIG_NTSYNC)' "$COMMON_DIR/drivers/misc/Makefile" ||
    die "NTSync build path is absent after the pinned backport"
  grep -Fq "NTSYNC_IOC_WAIT_ALL" "$COMMON_DIR/include/uapi/linux/ntsync.h" ||
    die "NTSync userspace ABI is absent after the pinned backport"
  set_config CONFIG_NTSYNC y
}

setup_mass_storage_dvd() {
  stage "USB CD/DVD gadget: an image over 2.36 GB is a DVD, not a truncated CD"
  (
    cd "$COMMON_DIR"
    apply_patch_required "$MASS_STORAGE_DVD_PATCH" -p1
  )
}

setup_fuse_bpf() {
  stage "Wild FULL FUSE-BPF v1.1 runtime for android12-5.10"
  (
    cd "$COMMON_DIR"
    apply_patch_required "$WORKSPACE/patches/android12-5.10-fuse-bpf-v1.1-backport.patch" -p1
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

  require_file "$prefetch_patch"
  require_file "$align_patch"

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
  stage "preserve Android 12 global stack-protector KMI with LLVM 17"
  local compat_patch="$WORKSPACE/patches/clang-r487747c-global-stackprotector.patch"

  require_file "$compat_patch"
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
  # xdp_buff or ELF_T_WORD experiments; BTF_PATCH_DIR holds only the two
  # patches applied in apply_kernel_fixes.
  set_config CONFIG_DEBUG_INFO_BTF y
}

enforce_official_config_oracle() {
  local cfg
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
  disable_config CONFIG_DEFAULT_BBR3
  set_config CONFIG_DEFAULT_CUBIC y
  set_config CONFIG_DEFAULT_TCP_CONG '"cubic"'
  set_config CONFIG_DEBUG_INFO_BTF y
  set_config CONFIG_KSU y
  set_config CONFIG_KSU_SUSFS y
  set_config CONFIG_KSU_SUSFS_OPEN_REDIRECT y
  set_config CONFIG_BBG y
  # USB serial (ttyUSB; ttyACM is built in already) and ISO images on the phone.
  # BLK_DEV_SR stays off: it selects CDROM, which changes struct gendisk.
  for cfg in CONFIG_USB_SERIAL CONFIG_USB_SERIAL_FTDI_SIO CONFIG_USB_SERIAL_CP210X CONFIG_USB_SERIAL_CH341 CONFIG_ISO9660_FS CONFIG_JOLIET CONFIG_UDF_FS; do set_config "$cfg" y; done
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
  stage "prepare pinned kernel.org LLVM 17 toolchain"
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
# The archive holds one top directory named like the toolchain; it is extracted beside it.
top = toolchain_root.name
entries = []
records = []
seen = set()
members = []
with tarfile.open(archive_path, "r:xz") as archive:
    for member in archive:
        path = pathlib.PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or path.parts[:1] != (top,):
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
    archive.extractall(path=toolchain_root.parent, members=members, filter="data")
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
  [[ -x /usr/bin/ccache ]] || die "ccache is required; refusing uncached fallback"
  [[ "$("$CLANG_BIN/clang" --version | sed -n '1p')" == "$TOOLCHAIN_CLANG_VERSION" ]] ||
    die "real pinned clang changed before ccache wrapping"
  require_file "$CLANG_BIN/clang++"
  mkdir -p -m 700 -- "$GKI_CCACHE_DIR/tmp"
  export CCACHE_TEMPDIR="$GKI_CCACHE_DIR/tmp"
  export CCACHE_DIR="$GKI_CCACHE_DIR"
  export CCACHE_BASEDIR=/home/gki
  export CCACHE_COMPILERCHECK=content
  export CCACHE_NOHASHDIR=true
  export CCACHE_MAXSIZE=30G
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
  stage "prepare legacy Full LTO build"

  local clang_entry="${KERNEL_DIR}/prebuilts-master/clang/host/linux-x86/${TOOLCHAIN_NAME}/bin/clang"
  [[ -x "$clang_entry" ]] || die "${TOOLCHAIN_NAME} is missing"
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
      python3 "$WORKSPACE/tools/resource_guard.py" \
        --report "$BUILD_DIR/resource-guard.json" -- \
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
  grep -Fq -- "-- BakaSU version code: ${KERNELSU_VERSION}" "$build_log" ||
    die "compiler did not emit expected KernelSU version in $build_log"
  grep -Fq -- "-- BakaSU version name: ${KERNELSU_TAG}-${KERNELSU_COMMIT:0:8}" "$build_log" ||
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
  assert_git_head "$KERNEL_DIR/BakaSU" "$KERNELSU_COMMIT" BakaSU
  assert_git_head "$SUSFS_DIR" "$SUSFS_COMMIT" SUSFS
  assert_git_head "$NOMOUNT_DIR" "$NOMOUNT_COMMIT" NoMount
  assert_git_head "$KERNEL_DIR/Baseband-guard" \
    "$BASEBAND_GUARD_COMMIT" Baseband-guard
  assert_git_head "$DROIDSPACES_DIR" "$DROIDSPACES_COMMIT" Droidspaces-OSS
  assert_symlink_target "$COMMON_DIR/drivers/kernelsu" \
    "$KERNEL_DIR/BakaSU/kernel" BakaSU
  assert_symlink_target "$COMMON_DIR/security/baseband-guard" \
    "$KERNEL_DIR/Baseband-guard" Baseband-guard
  assert_common_derived_lineage
}

assert_component_identities() {
  local actual_susfs_version actual_bbg_version
  cmp -s "$SUSFS_DIR/kernel_patches/include/linux/susfs.h" \
    "$COMMON_DIR/include/linux/susfs.h" ||
    die "integrated SUSFS version header differs from pinned source"
  actual_susfs_version="$(extract_quoted_define \
    "$COMMON_DIR/include/linux/susfs.h" SUSFS_VERSION)"
  [[ "$SUSFS_VERSION" == "$actual_susfs_version" ]] ||
    die "SUSFS integrated version changed after setup"
  actual_bbg_version="$(git -C "$KERNEL_DIR/Baseband-guard" \
    rev-parse --short=8 HEAD)"
  [[ "$BBG_VERSION" == "$actual_bbg_version" ]] ||
    die "Baseband-guard embedded version changed after setup"
}

assert_embedded_identity() {
  local image="$1"
  local label="$2"
  local identity="$3"

  [[ -n "$identity" ]] || die "$label identity is empty"
  grep -aFq -- "$identity" "$image" ||
    die "$label identity $identity is absent from $image"
}

verify_compiled_outputs() {
  local normal_normalized="${BUILD_DIR}/normal.normalized.config"
  local normal_release

  require_file "$NORMAL_IMAGE"
  [[ -s "$NORMAL_IMAGE" ]] || die "normal Image is empty"
  normal_release="$(extract_embedded_kernel_release "$NORMAL_IMAGE")"
  [[ "$normal_release" == "$EXPECTED_KERNEL_RELEASE" ]] ||
    die "normal Image release is $normal_release, expected $EXPECTED_KERNEL_RELEASE"
  assert_component_identities
  assert_embedded_identity "$NORMAL_IMAGE" BakaSU "${KERNELSU_TAG}-${KERNELSU_COMMIT:0:8}"
  assert_embedded_identity "$NORMAL_IMAGE" SUSFS "$SUSFS_VERSION"
  assert_embedded_identity "$NORMAL_IMAGE" Baseband-guard "$BBG_VERSION"

  assert_full_lto_config "$NORMAL_CONFIG" normal
  normalize_compiled_config "$NORMAL_CONFIG" "$normal_normalized"
  assert_config_oracle "$normal_normalized"
  python3 "$WORKSPACE/tools/verify_image.py" --family "$FAMILY" --image "$NORMAL_IMAGE" \
    --kernel-release "$EXPECTED_KERNEL_RELEASE" --clang-version "$TOOLCHAIN_CLANG_VERSION" \
    --kernelsu-full-version "${KERNELSU_TAG}-${KERNELSU_COMMIT:0:8}" --susfs-version "$SUSFS_VERSION" \
    --build-epoch "$SOURCE_DATE_EPOCH" --output "$BUILD_DIR/image-inventory.json"
}

package_anykernel() {
  stage "r7 WildKernels AnyKernel3 packaging"
  require_file "$NORMAL_IMAGE"

  find "$ANYKERNEL_DIR" -maxdepth 1 -type f \
    -name 'Image*' -delete
  cp "$NORMAL_IMAGE" "$ANYKERNEL_DIR/Image"
  python3 "$WORKSPACE/tools/provenance.py" image --family "$FAMILY" --artifact "${OUTPUT_NAME%.zip}" \
    --workspace "$WORKSPACE" --inventory "$BUILD_DIR/image-inventory.json" \
    --repository-commit "$REPOSITORY_COMMIT" \
    --field "build_epoch=$SOURCE_DATE_EPOCH" --field "lto=$LTO_MODE" \
    --field "build_system=build/build.sh" --field "target_toolchain=$TOOLCHAIN_NAME" \
    --field "clang_version=$TOOLCHAIN_CLANG_VERSION" --field "lld_version=$TOOLCHAIN_LLD_VERSION" \
    --field "toolchain_archive_sha256=$TOOLCHAIN_ARCHIVE_SHA256" \
    --field "host_clang=$(/usr/bin/clang --version | sed -n '1p')" \
    --field "host_clang_sha256=$(sha256sum /usr/bin/clang | awk '{print $1}')" \
    --field "host_lld=$(/usr/bin/ld.lld --version | sed -n '1p')" \
    --field "pahole=$PAHOLE_TAG $PAHOLE_COMMIT" \
    --field "kernelsu_version=$KERNELSU_VERSION" --field "kernelsu_tag=$KERNELSU_TAG" \
    --field "susfs_version=$SUSFS_VERSION" --field "baseband_guard_version=$BBG_VERSION" \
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

  # The sandbox binds the output directory as its own mount, so this mv copies across mounts; it lands
  # under a staging name next to the output and only a same-directory rename publishes it.
  mv "$staged_zip" "${OUTPUT_ZIP}.partial" || {
    rm -f -- "${OUTPUT_ZIP}.partial"
    die "failed to move the ZIP into the output directory"
  }
  mv "${OUTPUT_ZIP}.partial" "$OUTPUT_ZIP"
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
  stage "record the build"
  python3 "$WORKSPACE/tools/provenance.py" package --record "$ANYKERNEL_DIR/gki-provenance.json" \
    --zip "$OUTPUT_ZIP" --output "$OUTPUT_PROVENANCE"
  printf 'Build complete: %s\nProvenance: %s\n' "$OUTPUT_ZIP" "$OUTPUT_PROVENANCE"
}

save_state() {
  local name
  for name in REPOSITORY_COMMIT SOURCE_DATE_EPOCH KERNELSU_VERSION KERNELSU_TAG SUSFS_VERSION \
              BBG_VERSION PAHOLE_VERSION COMMON_PINNED_SOURCE_HEAD COMMON_DERIVED_BUILD_HEAD CLANG_BIN; do
    printf '%s=%q\n' "$name" "${!name}"
  done > "$BUILD_DIR/state.env"
}

main() {
  if [[ "$PHASE" == prepare ]]; then
    [[ "$FEATURE_SET" == "FULL" ]] || die "feature set must remain FULL"
    [[ "$LTO_MODE" == "full" ]] || die "LTO mode must be full"
    require_file "$PINNED_MANIFEST"
    [[ "$(git -C "$WORKSPACE" rev-parse --show-toplevel)" == "$WORKSPACE" ]] ||
      die "GITHUB_WORKSPACE is not the repository root"
    REPOSITORY_COMMIT="$(git -C "$WORKSPACE" rev-parse HEAD)"
    preflight_host_compilers
    prepare_build_dir
    assert_latest_component_refs pre_build
    printf 'Build directory: %s\n' "$BUILD_DIR"
    setup_build_environment
    seed_kernel_source
    sync_kernel_source
    pin_common_head
    set_fixed_timestamp
    extract_and_assert_target
    apply_kernel_fixes
    setup_kernelsu
    setup_susfs
    setup_nomount
    setup_bbg
    setup_networking
    setup_droidspaces
    setup_ntsync
    setup_mass_storage_dvd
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
    prepare_legacy_source_config
    prepare_experimental_toolchain
    save_state
    BUILD_DIR_OWNED="0"
    printf 'PREPARED=%s\n' "$BUILD_DIR"
    return
  fi
  [[ -f "$BUILD_DIR/state.env" && ! -L "$BUILD_DIR/state.env" ]] || die "build directory is not prepared: $BUILD_DIR"
  BUILD_DIR_OWNED="1"
  # shellcheck disable=SC1091
  source "$BUILD_DIR/state.env"
  export GIT_CONFIG_GLOBAL="${BUILD_DIR}/gitconfig"
  [[ "$REPOSITORY_COMMIT" == "$(git -C "$WORKSPACE" rev-parse HEAD)" ]] ||
    die "prepared tree belongs to another commit"
  set_fixed_timestamp
  [[ ! -e "$OUTPUT_ZIP" && ! -e "$OUTPUT_PROVENANCE" ]] || die "refusing to overwrite existing output"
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
