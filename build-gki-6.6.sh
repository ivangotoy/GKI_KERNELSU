#!/usr/bin/env bash
# Android 15 / 6.6 GKI from the pins in upstreams.json and manifests/.
# prepare: sync the manifest, fetch every component and apply every patch.
# compile: one kernel.org LLVM 18 Full LTO Kleaf build, verify the Image, package one ZIP.
set -Eeuo pipefail

REPO_ROOT="${GITHUB_WORKSPACE:-$(pwd -P)}"
readonly PHASE="${1:-}"
[[ "$#" == 1 && ( "$PHASE" == prepare || "$PHASE" == compile ) ]] || {
  echo "usage: $0 prepare|compile" >&2; exit 2;
}
readonly FAMILY=android15-6.6
PINS="$(python3 "$REPO_ROOT/tools/components.py" env "$FAMILY" --workspace "$REPO_ROOT")"
eval "$PINS"
readonly COMMON_COMMIT KERNEL_VERSION BAKASU_COMMIT SUSFS_COMMIT KERNEL_PATCHES_COMMIT ANYKERNEL_COMMIT
readonly BASEBAND_GUARD_COMMIT DROIDSPACES_COMMIT NOMOUNT_COMMIT MANIFEST_COMMIT
readonly PINNED_MANIFEST="$REPO_ROOT/manifests/$FAMILY.xml"
MANIFEST_PROJECT_COUNT="$(grep -c '<project ' "$PINNED_MANIFEST")"
readonly MANIFEST_PROJECT_COUNT
readonly KERNEL_SUBLEVEL="${KERNEL_VERSION##*.}"
readonly MANIFEST_BRANCH=common-android15-6.6-lts
readonly LTO_MODE=full
readonly BAKASU_REPOSITORY=https://git.digtvbg.com/ivangotoy/BakaSU.git
readonly NOMOUNT_REPOSITORY=https://git.digtvbg.com/ivangotoy/nomount.git
readonly REPO_LAUNCHER_COMMIT=97dc5c1bd9527c2abe2183b16a4b7ef037dc34a7
readonly REPO_LAUNCHER_SHA256=6cba294d6218bbd4a1500598207b3979c752c7a122aef9429e4d7fef688833b5
readonly ARTIFACT="gki-a15-$KERNEL_VERSION"
readonly KERNEL_RELEASE="$KERNEL_VERSION-android15-Wild"
readonly BBG_COMMIT="$BASEBAND_GUARD_COMMIT"
readarray -t TOOLCHAIN < <(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from llvm_toolchain import EXPECTED as e; print(e["name"]); print(e["clang_version"]); print(e["lld_version"])' "$REPO_ROOT/tools")
readonly TOOLCHAIN_NAME="${TOOLCHAIN[0]}" TOOLCHAIN_CLANG_VERSION="${TOOLCHAIN[1]}" TOOLCHAIN_LLD_VERSION="${TOOLCHAIN[2]}"
BUILD_ROOT="/home/gki/gki-6.6-${KERNEL_VERSION}-lts-head-${COMMON_COMMIT:0:7}-llvm18-fulllto"
LOCK_DIR="/home/gki/.cache/gki-locks"
LOCK_FILE="$LOCK_DIR/android15-6.6.lock"
BAZEL_CACHE="${GKI_BAZEL_CACHE:-/home/gki/.cache/gki-bazel-android15-6.6}"
SIGNING_KEY_CACHE="$BUILD_ROOT/run-signing-key.pem"
KERNEL_DIR="$BUILD_ROOT/kernel"
KERNEL_CACHE="${GKI_KERNEL_CACHE:-/home/gki/gki-kernel-cache-np3/kernel}"
COMMON_DIR="$KERNEL_DIR/common"
ANYKERNEL_DIR="$BUILD_ROOT/AnyKernel3"
NOMOUNT_DIR="$BUILD_ROOT/NoMount"
DROIDSPACES_DIR="$BUILD_ROOT/Droidspaces-OSS"
OUTPUT_DIR="${GKI_OUTPUT_DIR:-$REPO_ROOT}"
OUTPUT_ZIP="$OUTPUT_DIR/$ARTIFACT.zip"
OUTPUT_PROVENANCE="$OUTPUT_DIR/$ARTIFACT.provenance.json"
BUILD_OWNED=0
readonly LLVM_TOOLCHAIN_ROOT="/review/llvm-toolchain"
readonly MAX_NETWORK_ATTEMPTS="5"
readonly NETWORK_RETRY_DELAY="5"
# repo sync keeps its 50 min ceiling; 2 attempts plus both compiles fit the 150 min job limit.
readonly MAX_SYNC_ATTEMPTS="2"

cleanup() {
  local rc=$?
  if [[ "$BUILD_OWNED" == 1 && "$BUILD_ROOT" == /home/gki/gki-6.6-* && -d "$BUILD_ROOT" && ! -L "$BUILD_ROOT" ]]; then
    rm -rf -- "$BUILD_ROOT"
  fi
  return "$rc"
}



resolve_official_tool() {
  local root="$1" tool="$2" root_real tool_real
  [[ -d "$root" && ! -L "$root" ]] || { echo "ERROR: official toolchain root is missing or symlinked" >&2; return 1; }
  root_real="$(realpath -e -- "$root")" || { echo "ERROR: official toolchain root is unresolved" >&2; return 1; }
  [[ -f "$tool" ]] || { echo "ERROR: official tool is missing" >&2; return 1; }
  tool_real="$(realpath -e -- "$tool")" || { echo "ERROR: official tool is unresolved" >&2; return 1; }
  case "$tool_real" in
    "$root_real"/*) ;;
    *) echo "ERROR: official tool resolves outside root" >&2; return 1 ;;
  esac
  printf '%s\n' "$tool_real"
}

require_disk_backed() {
  local path="$1" parent source fs fs_findmnt source_real attested=false
  parent="$path"
  while [[ ! -e "$parent" ]]; do parent="${parent%/*}"; done
  fs="$(df -P -T "$parent" | awk 'NR == 2 {print $2}')"
  read -r source fs_findmnt < <(findmnt -no SOURCE,FSTYPE --target "$parent") || {
    echo "ERROR: findmnt reports no filesystem for $path" >&2
    exit 1
  }
  [[ "$fs" == "$fs_findmnt" ]] || { echo "ERROR: filesystem identity mismatch for $path" >&2; exit 1; }
  if [[ "${GKI_DISK_ATTESTATION_FILE:-}" == /review/disk-attestation \
        && -f "$GKI_DISK_ATTESTATION_FILE" && ! -L "$GKI_DISK_ATTESTATION_FILE" \
        && "$(cat "$GKI_DISK_ATTESTATION_FILE")" == gki-sandbox-disk-v1 ]]; then
    attested=true
  fi
  case "$fs" in
    ext4|xfs)
      [[ "$attested" == true ]] && return 0
      ;;
    *)
      echo "ERROR: unsupported disk filesystem rejected for $path ($fs)" >&2
      exit 1
      ;;
  esac
  # findmnt represents bind mounts as /dev/device[/mounted/subpath]. Verify
  # the physical device identity, not the namespace-local bind suffix.
  source="${source%%\[*}"
  source_real="$(realpath -e -- "$source" 2>/dev/null)" || {
    echo "ERROR: unresolved backing source rejected for $path ($source)" >&2
    exit 1
  }
  case "$source_real" in
    /dev/nvme[0-9]*n[0-9]*p[0-9]*|/dev/sd[a-z][0-9]*|/dev/vd[a-z][0-9]*|/dev/mmcblk[0-9]*p[0-9]*) ;;
    *)
      echo "ERROR: unsupported backing source rejected for $path ($source_real)" >&2
      exit 1
      ;;
  esac
}

require_free_space() {
  local path="$1" minimum_kib="$2" parent free_kib
  parent="$path"
  while [[ ! -e "$parent" ]]; do parent="${parent%/*}"; done
  free_kib="$(df -Pk "$parent" | awk 'NR == 2 {print $4}')"
  if [[ ! "$free_kib" =~ ^[0-9]+$ ]] || (( free_kib < minimum_kib )); then
    echo "ERROR: insufficient free disk space for $path: ${free_kib:-unknown} KiB" >&2
    exit 1
  fi
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "ERROR: required command is missing: $1" >&2
    exit 1
  }
}

download_repo_launcher() {
  local encoded candidate="${REPO_LAUNCHER}.download"
  if encoded="$(timeout 90s curl --fail --silent --show-error --location --retry 3 --retry-delay 3 \
      --proto '=https' --proto-redir '=https' \
      "https://gerrit.googlesource.com/git-repo/+/${REPO_LAUNCHER_COMMIT}/repo?format=TEXT")"; then
    if ! printf '%s' "$encoded" | base64 --decode > "$candidate"; then
      rm -f -- "$candidate"
      echo "ERROR: malformed repo launcher download" >&2
      return 1
    fi
  else
    echo "Primary repo launcher transport failed; trying pinned GitHub mirror" >&2
    if ! timeout 90s curl --fail --silent --show-error --location --retry 3 --retry-delay 3 \
        --proto '=https' --proto-redir '=https' \
        "https://raw.githubusercontent.com/GerritCodeReview/git-repo/${REPO_LAUNCHER_COMMIT}/repo" > "$candidate"; then
      rm -f -- "$candidate"
      echo "ERROR: both repo launcher transports failed" >&2
      return 1
    fi
  fi
  if [[ "$(sha256sum "$candidate" | awk '{print $1}')" != "$REPO_LAUNCHER_SHA256" ]]; then
    rm -f -- "$candidate"
    echo "ERROR: repo launcher hash mismatch" >&2
    return 1
  fi
  chmod 700 "$candidate" && mv -- "$candidate" "$REPO_LAUNCHER"
}

prepare_run_signing_key() {
  local target="$COMMON_DIR/certs/run_signing_key.pem"
  local candidate="${SIGNING_KEY_CACHE}.new"
  local kleaf="$KERNEL_DIR/build/kernel/kleaf/common_kernels.bzl"
  local git_dir expected_git_dir git_info git_exclude
  local key_public cert_public
  if [[ ! -e "$SIGNING_KEY_CACHE" && ! -L "$SIGNING_KEY_CACHE" ]]; then
    [[ ! -e "$candidate" && ! -L "$candidate" ]] || {
      echo "ERROR: signing-key candidate already exists" >&2
      exit 1
    }
    umask 077
    openssl req -new -nodes -utf8 -sha256 -days 36500 -batch -x509 \
      -subj '/CN=Run scoped kernel key/' \
      -addext 'basicConstraints=critical,CA:FALSE' \
      -addext 'keyUsage=digitalSignature' \
      -addext 'subjectKeyIdentifier=hash' \
      -addext 'authorityKeyIdentifier=keyid:always' \
      -outform PEM -out "$candidate" -keyout "$candidate" \
      >/dev/null 2>&1 || {
        rm -f -- "$candidate"
        echo "ERROR: run-scoped kernel signing key generation failed" >&2
        exit 1
      }
    chmod 0600 "$candidate"
    if ! ln "$candidate" "$SIGNING_KEY_CACHE"; then
      rm -f -- "$candidate"
      echo "ERROR: run-scoped kernel signing key publication raced" >&2
      exit 1
    fi
    rm -f -- "$candidate"
  fi
  [[ -f "$SIGNING_KEY_CACHE" && ! -L "$SIGNING_KEY_CACHE" \
        && -O "$SIGNING_KEY_CACHE" \
        && "$(stat -c %a "$SIGNING_KEY_CACHE")" == 600 ]] || {
    echo "ERROR: run-scoped kernel signing key is unsafe" >&2
    exit 1
  }
  openssl pkey -in "$SIGNING_KEY_CACHE" -noout >/dev/null 2>&1 || {
    echo "ERROR: run-scoped kernel private key is invalid" >&2
    exit 1
  }
  openssl x509 -in "$SIGNING_KEY_CACHE" -noout >/dev/null 2>&1 || {
    echo "ERROR: run-scoped kernel certificate is invalid" >&2
    exit 1
  }
  key_public="$(openssl pkey -in "$SIGNING_KEY_CACHE" -pubout 2>/dev/null)"
  cert_public="$(openssl x509 -in "$SIGNING_KEY_CACHE" -pubkey -noout 2>/dev/null)"
  [[ -n "$key_public" && "$key_public" == "$cert_public" ]] || {
    echo "ERROR: run-scoped kernel key and certificate do not match" >&2
    exit 1
  }
  git_dir="$(realpath -e -- "$(git -C "$COMMON_DIR" rev-parse --absolute-git-dir)")"
  expected_git_dir="$(realpath -e -- "$KERNEL_DIR/.repo/projects/common.git")"
  [[ "$git_dir" == "$expected_git_dir" && -d "$git_dir" && ! -L "$git_dir" && -O "$git_dir" ]] || {
    echo "ERROR: common repository Git directory is unsafe" >&2
    exit 1
  }
  git_info="$git_dir/info"
  git_exclude="$git_info/exclude"
  [[ -d "$git_info" && ! -L "$git_info" && -O "$git_info" \
        && -f "$kleaf" && ! -L "$kleaf" ]] || {
    echo "ERROR: run-scoped signing-key integration inputs are unsafe" >&2
    exit 1
  }
  if [[ ! -e "$git_exclude" && ! -L "$git_exclude" ]]; then
    python3 - "$git_exclude" <<'PY'
import os, sys
fd = os.open(
    sys.argv[1],
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
    0o600,
)
os.close(fd)
PY
  fi
  [[ -f "$git_exclude" && ! -L "$git_exclude" && -O "$git_exclude" ]] || {
    echo "ERROR: Git exclude file is unsafe" >&2
    exit 1
  }
  grep -qxF '/certs/run_signing_key.pem' "$git_exclude" ||
    printf '%s\n' '/certs/run_signing_key.pem' >> "$git_exclude"
  [[ ! -e "$target" && ! -L "$target" ]] || {
    echo "ERROR: kernel signing-key target unexpectedly exists" >&2
    exit 1
  }
  install -m 600 "$SIGNING_KEY_CACHE" "$target"
  git -C "$COMMON_DIR" check-ignore -q certs/run_signing_key.pem || {
    echo "ERROR: run-scoped kernel signing key is not excluded from Git" >&2
    exit 1
  }
  cmp -s "$SIGNING_KEY_CACHE" "$target" || {
    echo "ERROR: installed kernel signing key differs from run-scoped key" >&2
    exit 1
  }
  python3 - "$kleaf" <<'PY'
import pathlib, sys
path = pathlib.Path(sys.argv[1])
text = path.read_text()
anchor = '        srcs = [name + "_sources"],\n'
entry = '        module_signing_key = "//common:certs/run_signing_key.pem",\n'
private_output = '            "certs/signing_key.pem",\n'
if entry not in text:
    if text.count(anchor) != 1:
        raise SystemExit("Kleaf module-signing input anchor is absent or ambiguous")
    text = text.replace(anchor, anchor + entry, 1)
if private_output in text:
    if text.count(private_output) != 1:
        raise SystemExit("Kleaf generated private-key output is ambiguous")
    text = text.replace(private_output, "", 1)
if text.count(entry) != 1:
    raise SystemExit("Kleaf module-signing input is absent or ambiguous")
if private_output in text:
    raise SystemExit("Kleaf still exports the generated private key")
path.write_text(text)
PY
}

reject_git_credentials() {
  local output status
  set +e
  # Names and origins only: a value can be the credential itself (an Authorization header).
  output="$(git config --show-origin --name-only --get-regexp '(^credential\..*helper$|^http\..*extraheader$|^includeif\.)' </dev/null)"
  status=$?
  set -e
  if (( status != 0 && status != 1 )); then
    echo "ERROR: unable to inspect Git credential configuration" >&2
    exit 1
  fi
  if [[ -n "$output" ]]; then
    printf '%s\n' "$output" >&2
    echo "ERROR: credential/http.extraheader/includeif configuration rejected" >&2
    exit 1
  fi
}




# Same bounded retry as build-gki.sh: each attempt keeps its own timeout.
retry_network() {
  local label="$1"
  shift
  local attempt rc="1" max="${RETRY_ATTEMPTS:-$MAX_NETWORK_ATTEMPTS}"

  for ((attempt = 1; attempt <= max; attempt++)); do
    if "$@"; then
      return 0
    else
      rc=$?
    fi
    if (( attempt < max )); then
      printf '%s attempt %d/%d failed with status %d; retrying in %ss\n' \
        "$label" "$attempt" "$max" "$rc" \
        "$NETWORK_RETRY_DELAY" >&2
      sleep "$NETWORK_RETRY_DELAY"
    else
      printf '%s failed after %d attempts with status %d\n' \
        "$label" "$max" "$rc" >&2
    fi
  done
  return "$rc"
}

# Runs under retry_network's if, where set -e is off: every step needs its own check.
# Each attempt starts from an empty destination, so a failed fetch leaves nothing behind.
fetch_exact_once() {
  local url="$1" commit="$2" destination="$3"
  shift 3
  rm -rf -- "$destination" || return
  git init -q "$destination" || return
  git -C "$destination" remote add origin "$url" || return
  timeout 10m git -C "$destination" fetch "$@" origin "$commit" < /dev/null
}

# Runs under retry_network's if; drops the .repo a failed attempt may leave.
repo_init_once() {
  rm -rf -- "$KERNEL_DIR/.repo" || return
  timeout 3m repo init \
    -u https://android.googlesource.com/kernel/manifest \
    -b "$MANIFEST_BRANCH" \
    --repo-url=https://gerrit.googlesource.com/git-repo \
    --repo-rev="$REPO_LAUNCHER_COMMIT" \
    --depth=1 --no-clone-bundle --config-name < /dev/null
}

clone_exact() {
  local url="$1" commit="$2" destination="$3"
  retry_network "$destination fetch" fetch_exact_once "$url" "$commit" "$destination" --depth=1
  git -C "$destination" checkout -q --detach FETCH_HEAD
  [[ "$(git -C "$destination" rev-parse HEAD)" == "$commit" ]] || {
    echo "ERROR: exact dependency checkout mismatch: $destination" >&2
    exit 1
  }
}

clone_exact_full() {
  local url="$1" commit="$2" destination="$3"
  retry_network "$destination fetch" fetch_exact_once "$url" "$commit" "$destination" --no-tags
  git -C "$destination" checkout -q --detach FETCH_HEAD
  [[ "$(git -C "$destination" rev-parse HEAD)" == "$commit" ]] || {
    echo "ERROR: exact full dependency checkout mismatch: $destination" >&2
    exit 1
  }
  [[ ! -f "$destination/.git/shallow" ]] || {
    echo "ERROR: full dependency checkout is unexpectedly shallow: $destination" >&2
    exit 1
  }
}

setup_nomount() {
  clone_exact "$NOMOUNT_REPOSITORY" "$NOMOUNT_COMMIT" "$NOMOUNT_DIR"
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
  set_config CONFIG_NOMOUNT y
  # NoMount requires OPEN_REDIRECT.
  set_config CONFIG_KSU_SUSFS_OPEN_REDIRECT y
}

apply_patch_exact() {
  local directory="$1" patch_file="$2"
  [[ -s "$patch_file" ]] || {
    echo "ERROR: patch is absent or empty: $patch_file" >&2
    exit 1
  }
  patch --batch --forward --no-backup-if-mismatch -d "$directory" -p1 < "$patch_file"
}

apply_repo_patch_exact() {
  apply_patch_exact "$1" "$REPO_ROOT/$2"
}

apply_clear_page_alignment_port() {
  local directory="$1" patch_file="$2"
  local target="$directory/arch/arm64/lib/clear_page.S"
  [[ -s "$patch_file" && -f "$target" ]] || {
    echo "ERROR: clear_page alignment port input is absent" >&2
    exit 1
  }
  grep -Fq '+	.p2align 4' "$patch_file" || {
    echo "ERROR: clear_page source patch no longer carries 16-byte alignment" >&2
    exit 1
  }
  grep -Fq 'SYM_FUNC_START_PI(clear_page)' "$patch_file" || {
    echo "ERROR: clear_page source patch identity marker changed" >&2
    exit 1
  }
  python3 - "$target" <<'PY'
import pathlib, sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
anchor = "SYM_FUNC_START(__pi_clear_page)\n"
replacement = "\t.p2align 4\n" + anchor
if text.count(anchor) != 1 or replacement in text:
    raise SystemExit("clear_page alignment port target mismatch")
path.write_text(text.replace(anchor, replacement, 1))
PY
}

set_config() {
  local key="$1" value="$2"
  local defconfig="$COMMON_DIR/arch/arm64/configs/gki_defconfig"
  if grep -q "^${key}=" "$defconfig"; then
    sed -i "s|^${key}=.*|${key}=${value}|" "$defconfig"
  elif grep -q "^# ${key} is not set$" "$defconfig"; then
    sed -i "s|^# ${key} is not set$|${key}=${value}|" "$defconfig"
  else
    printf '%s=%s\n' "$key" "$value" >> "$defconfig"
  fi
}

disable_config() {
  local key="$1"
  local defconfig="$COMMON_DIR/arch/arm64/configs/gki_defconfig"
  if grep -q "^${key}=" "$defconfig"; then
    sed -i "s|^${key}=.*|# ${key} is not set|" "$defconfig"
  elif ! grep -q "^# ${key} is not set$" "$defconfig"; then
    printf '# %s is not set\n' "$key" >> "$defconfig"
  fi

  grep -qxF "# ${key} is not set" "$defconfig" || {
    echo "ERROR: failed to disable $key" >&2
    exit 1
  }
  if grep -q "^${key}=" "$defconfig"; then
    echo "ERROR: $key remains enabled" >&2
    exit 1
  fi
}


install_pinned_manifest() {
  cp "$PINNED_MANIFEST" "$KERNEL_DIR/.repo/manifests/default.xml"
}

verify_resolved_manifest() {
  python3 "$REPO_ROOT/tools/verify_manifest_source.py" \
    "$PINNED_MANIFEST" "$KERNEL_DIR" "$MANIFEST_PROJECT_COUNT" || return 1
}


prepare_frozen_llvm_toolchain() {
  local toolchain_parent="$KERNEL_DIR/prebuilts/clang/host/linux-x86"
  local toolchain_root="$toolchain_parent/clang-r510928"
  require_disk_backed "$LLVM_TOOLCHAIN_ROOT"
  [[ -z "$(git -C "$toolchain_parent" status --porcelain --untracked-files=all -- clang-r510928 kleaf/versions.bzl)" ]] || { echo "ERROR: Kleaf compiler support is modified" >&2; exit 1; }
  resolve_official_tool "$LLVM_TOOLCHAIN_ROOT" "$LLVM_TOOLCHAIN_ROOT/bin/clang" >/dev/null || exit 1
  resolve_official_tool "$LLVM_TOOLCHAIN_ROOT" "$LLVM_TOOLCHAIN_ROOT/bin/ld.lld" >/dev/null || exit 1
  grep -qxF 'CLANG_VERSION=r510928' "$COMMON_DIR/build.config.constants" || { echo "ERROR: compiler overlay selector changed" >&2; exit 1; }
  grep -qxF '    "r510928",' "$toolchain_parent/kleaf/versions.bzl" || { echo "ERROR: compiler overlay registration changed" >&2; exit 1; }
  python3 "$REPO_ROOT/tools/llvm_toolchain.py" overlay "$LLVM_TOOLCHAIN_ROOT" "$toolchain_root"
}
freshness() {
  python3 "$REPO_ROOT/tools/components.py" fresh "$1" --family "$FAMILY" --workspace "$REPO_ROOT"
}

for tool in awk base64 chmod cmp cp curl df findmnt flock git grep install ln mkdir mv openssl patch perl python3 realpath rm sed sha256sum stat timeout unzip; do
  require_command "$tool"
done
[[ ! -e "$OUTPUT_ZIP" && ! -e "$OUTPUT_PROVENANCE" ]] || { echo "ERROR: refusing to overwrite existing output" >&2; exit 1; }
if [[ "$PHASE" == compile ]]; then
  [[ -f "$BUILD_ROOT/state.env" && ! -L "$BUILD_ROOT/state.env" ]] || { echo "ERROR: build root is not prepared: $BUILD_ROOT" >&2; exit 1; }
  BUILD_OWNED=1
  trap cleanup EXIT
  # shellcheck disable=SC1091
  source "$BUILD_ROOT/state.env"
  [[ "$REPOSITORY_COMMIT" == "$(git -C "$REPO_ROOT" rev-parse HEAD)" ]] || { echo "ERROR: prepared tree belongs to another commit" >&2; exit 1; }
  export TMPDIR="$BUILD_ROOT/tmp"
  export PATH="$BUILD_ROOT/bin:$PATH"
else
# Wild's build epoch: the 5th of the current UTC month at 04:20.
SOURCE_DATE_EPOCH="$(date -u -d "$(date -u +%Y-%m)-05 04:20" +%s)"
REPOSITORY_COMMIT="$(git -C "$REPO_ROOT" rev-parse HEAD)"
reject_git_credentials
require_disk_backed "/home/gki"
require_disk_backed "$REPO_ROOT"
[[ -d "$OUTPUT_DIR" && ! -L "$OUTPUT_DIR" ]] || { echo "ERROR: unsafe output directory" >&2; exit 1; }
require_disk_backed "$OUTPUT_DIR"
[[ ! -L "$LOCK_DIR" && ! -L "$LOCK_FILE" && ! -L "$BAZEL_CACHE" ]] || { echo "ERROR: symlinked lock/cache path rejected" >&2; exit 1; }
install -d -m 700 "$LOCK_DIR" "$BAZEL_CACHE"
[[ -d "$LOCK_DIR" && -O "$LOCK_DIR" && -d "$BAZEL_CACHE" && -O "$BAZEL_CACHE" ]] || { echo "ERROR: lock/cache ownership check failed" >&2; exit 1; }
require_disk_backed "$BAZEL_CACHE"
df -hT /home/gki "$BAZEL_CACHE"
require_free_space "/home/gki" 125829120

exec 9>> "$LOCK_FILE"
flock -n 9 || { echo "ERROR: Android15 GKI 6.6 build lock is already held" >&2; exit 1; }

[[ ! -e "$BUILD_ROOT" && ! -L "$BUILD_ROOT" ]] || { echo "ERROR: unowned build root already exists: $BUILD_ROOT" >&2; exit 1; }
mkdir -m 700 "$BUILD_ROOT"
BUILD_OWNED=1
trap cleanup EXIT
mkdir -p "$KERNEL_DIR" "$BUILD_ROOT/tmp" "$BUILD_ROOT/bin"
require_disk_backed "$BUILD_ROOT"
export TMPDIR="$BUILD_ROOT/tmp"
freshness pre_build

REPO_LAUNCHER="$BUILD_ROOT/bin/repo"
download_repo_launcher
export PATH="$BUILD_ROOT/bin:$PATH"
require_command repo
repo version | grep 'repo launcher version 2.54' >/dev/null || { echo "ERROR: repo launcher is not version 2.54" >&2; exit 1; }

cd "$KERNEL_DIR"
retry_network "kernel manifest init" repo_init_once
if [[ -d "$KERNEL_CACHE/.repo" && -f "$KERNEL_CACHE/.repo/manifests/default.xml" ]]; then
  echo "CACHE_SEED: seeding kernel tree from persistent cache $KERNEL_CACHE"
  rsync -a --delete "$KERNEL_CACHE/" "$KERNEL_DIR/"
fi
# Cache seeding may carry the prior target's manifest; restore this snapshot's
# manifest after the copy and before any checkout verification or sync.
python3 "$REPO_ROOT/tools/verify_manifest_source.py" \
  "$PINNED_MANIFEST" "$KERNEL_DIR" "$MANIFEST_PROJECT_COUNT" --safety-only
install_pinned_manifest
if verify_resolved_manifest; then
  echo "SYNC_SKIPPED: all $MANIFEST_PROJECT_COUNT pinned projects already at manifest revisions"
else
  echo "SYNC_REQUIRED: tree differs from pinned manifest; running repo sync"
  RETRY_ATTEMPTS="$MAX_SYNC_ATTEMPTS" retry_network "kernel source sync" \
    env GIT_CONFIG_PARAMETERS="${GIT_CONFIG_PARAMETERS:+$GIT_CONFIG_PARAMETERS }'http.lowSpeedLimit=1024' 'http.lowSpeedTime=60'" \
    timeout 50m repo sync --fail-fast --force-sync --no-clone-bundle --no-tags -j8 < /dev/null
  verify_resolved_manifest
fi
[[ "$(git -C "$COMMON_DIR" rev-parse HEAD)" == "$COMMON_COMMIT" ]] || {
  echo "ERROR: synced kernel/common does not equal the snapshot commit" >&2
  exit 1
}
prepare_frozen_llvm_toolchain
grep -q '^VERSION = 6$' "$COMMON_DIR/Makefile" || { echo "ERROR: kernel/common is not VERSION 6" >&2; exit 1; }
grep -q '^PATCHLEVEL = 6$' "$COMMON_DIR/Makefile" || { echo "ERROR: kernel/common is not PATCHLEVEL 6" >&2; exit 1; }
grep -q "^SUBLEVEL = ${KERNEL_SUBLEVEL}$" "$COMMON_DIR/Makefile" || { echo "ERROR: kernel/common is not SUBLEVEL $KERNEL_SUBLEVEL" >&2; exit 1; }

clone_exact https://github.com/WildKernels/kernel_patches.git "$KERNEL_PATCHES_COMMIT" "$BUILD_ROOT/kernel_patches"
clone_exact https://github.com/WildKernels/AnyKernel3.git "$ANYKERNEL_COMMIT" "$ANYKERNEL_DIR"
for root_directory in KernelSU KernelSU-Next BakaSU SukiSU-Ultra KowSU; do
  [[ ! -e "$KERNEL_DIR/$root_directory" && ! -L "$KERNEL_DIR/$root_directory" ]] || {
    echo "ERROR: refusing an existing root checkout: $root_directory" >&2; exit 1;
  }
done
[[ ! -e "$COMMON_DIR/drivers/kernelsu" && ! -L "$COMMON_DIR/drivers/kernelsu" ]] || {
  echo "ERROR: refusing an existing kernelsu integration" >&2; exit 1;
}
clone_exact_full "$BAKASU_REPOSITORY" "$BAKASU_COMMIT" "$KERNEL_DIR/BakaSU"
retry_network "BakaSU tag fetch" timeout 10m git -C "$KERNEL_DIR/BakaSU" fetch -q --tags origin < /dev/null
clone_exact https://gitlab.com/simonpunk/susfs4ksu.git "$SUSFS_COMMIT" "$BUILD_ROOT/susfs4ksu"
SUSFS_VERSION="$(python3 - "$BUILD_ROOT/susfs4ksu/kernel_patches/include/linux/susfs.h" <<'PY'
import pathlib, re, sys
text = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
versions = re.findall(r'^#define SUSFS_VERSION "([^"]+)"$', text, re.MULTILINE)
if len(versions) != 1:
    raise SystemExit("SUSFS_VERSION is absent or ambiguous")
print(versions[0])
PY
)"
clone_exact_full https://github.com/vc-teahouse/Baseband-guard.git "$BBG_COMMIT" "$KERNEL_DIR/Baseband-guard"
clone_exact https://github.com/ravindu644/Droidspaces-OSS.git "$DROIDSPACES_COMMIT" "$DROIDSPACES_DIR"

# BakaSU: freeze its Git-derived version in Kbuild; the build has no Git access to it.
# A separate assignment: eval "$(...)" would hide a failing tool from set -e.
BAKASU_IDENTITY="$(python3 "$REPO_ROOT/tools/bakasu_identity.py" "$KERNEL_DIR/BakaSU")"; eval "$BAKASU_IDENTITY"
ln -sfn "$(realpath --relative-to="$COMMON_DIR/drivers" "$KERNEL_DIR/BakaSU/kernel")" "$COMMON_DIR/drivers/kernelsu"
ksu_make_line="obj-\$(CONFIG_KSU) += kernelsu/"
grep -Fq "$ksu_make_line" "$COMMON_DIR/drivers/Makefile" || printf '\n%s\n' "$ksu_make_line" >> "$COMMON_DIR/drivers/Makefile"
grep -q 'source "drivers/kernelsu/Kconfig"' "$COMMON_DIR/drivers/Kconfig" || sed -i '/endmenu/i source "drivers/kernelsu/Kconfig"' "$COMMON_DIR/drivers/Kconfig"
set_config CONFIG_KSU y
set_config CONFIG_KSU_MULTI_MANAGER_SUPPORT n

# BakaSU consumes the retained simonpunk SUSFS source without Next-only patches.
cp "$BUILD_ROOT/susfs4ksu/kernel_patches/fs/"* "$COMMON_DIR/fs/"
cp "$BUILD_ROOT/susfs4ksu/kernel_patches/include/linux/"* "$COMMON_DIR/include/linux/"
cp "$BUILD_ROOT/susfs4ksu/kernel_patches/50_add_susfs_in_gki-android15-6.6.patch" "$COMMON_DIR/"
apply_patch_exact "$COMMON_DIR" "$COMMON_DIR/50_add_susfs_in_gki-android15-6.6.patch"
# SUSFS 58c8f25 symbol-hide loop uses p, which 6.6 is_ignored_symbol() never declares.
python3 "$REPO_ROOT/tools/susfs_kallsyms_decl.py" "$COMMON_DIR/scripts/kallsyms.c"
# Local BakaSU/SUSFS ABI and lifetime corrections (read hook, SELinux policy
# wrappers, preinit recovery, priority filter worker, SUNRPC SELinux rule).
apply_repo_patch_exact "$KERNEL_DIR" patches/android15-6.6-bakasu-susfs.patch
[[ -f "$COMMON_DIR/fs/susfs.c" ]] || { echo "ERROR: compiled SUSFS source is absent" >&2; exit 1; }
grep -Fq 'SUSFS_BUILD_IDENTITY=' "$COMMON_DIR/fs/susfs.c" && { echo "ERROR: SUSFS compiled identity marker already exists" >&2; exit 1; }
printf '%s\n' \
  '' \
  '/* Local read-only build identity; no exported symbol or KMI surface. */' \
  'static const char susfs_build_identity[] __attribute__((used)) =' \
  '    "SUSFS_BUILD_IDENTITY=" SUSFS_VERSION;' \
  >> "$COMMON_DIR/fs/susfs.c"
if grep -q 'VMA_PAD_START(' "$COMMON_DIR/fs/proc/task_mmu.c" && ! grep -qE '#include <linux/pgsize_migration(_inline)?\.h>|define VMA_PAD_START' "$COMMON_DIR/fs/proc/task_mmu.c"; then
  sed -i '1a #ifndef VMA_PAD_START\n#define VMA_PAD_START(vma) ((vma)->vm_end)\n#endif' "$COMMON_DIR/fs/proc/task_mmu.c"
fi
if grep -q '__fold_filemap_fixup_entry' "$COMMON_DIR/fs/proc/task_mmu.c" && ! grep -q '#include <linux/page_size_compat.h>' "$COMMON_DIR/fs/proc/task_mmu.c"; then
  sed -i '/#include <linux\/pkeys.h>/a #include <linux/page_size_compat.h>' "$COMMON_DIR/fs/proc/task_mmu.c"
fi
for cfg in \
  CONFIG_KSU_SUSFS CONFIG_KSU_SUSFS_SUS_PATH CONFIG_KSU_SUSFS_SUS_MOUNT \
  CONFIG_KSU_SUSFS_SUS_KSTAT CONFIG_KSU_SUSFS_SPOOF_UNAME CONFIG_KSU_SUSFS_ENABLE_LOG \
  CONFIG_KSU_SUSFS_HIDE_KSU_SUSFS_SYMBOLS CONFIG_KSU_SUSFS_SPOOF_CMDLINE_OR_BOOTCONFIG \
  CONFIG_KSU_SUSFS_OPEN_REDIRECT CONFIG_KSU_SUSFS_SUS_MAP; do set_config "$cfg" y; done

setup_nomount

# Baseband Guard.
ln -sfn "$(realpath --relative-to="$COMMON_DIR/security" "$KERNEL_DIR/Baseband-guard")" "$COMMON_DIR/security/baseband-guard"
bbg_make_line="obj-\$(CONFIG_BBG) += baseband-guard/"
grep -Fq "$bbg_make_line" "$COMMON_DIR/security/Makefile" || printf '\n%s\n' "$bbg_make_line" >> "$COMMON_DIR/security/Makefile"
python3 - "$COMMON_DIR/security/Kconfig" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1]); lines = p.read_text().splitlines()
entry = 'source "security/baseband-guard/Kconfig"'
if entry not in lines:
    indexes = [i for i, line in enumerate(lines) if line.strip() == "endmenu"]
    if indexes: lines.insert(indexes[-1], entry)
    else: lines.append(entry)
    p.write_text("\n".join(lines) + "\n")
PY
sed -i '/^config LSM$/,/^help$/{ /^[[:space:]]*default/ { /baseband_guard/! s/selinux/selinux,baseband_guard/ } }' "$COMMON_DIR/security/Kconfig"
grep -q 'baseband_guard' "$COMMON_DIR/security/Kconfig" || { echo "ERROR: Baseband Guard was not added to security/Kconfig" >&2; exit 1; }
set_config CONFIG_BBG y

# Wild networking profile: config, BBRv3, CIFS and WireGuard.
for setting in \
  'CONFIG_IP_SET=y' 'CONFIG_IP_SET_MAX=65534' 'CONFIG_IP_SET_BITMAP_IP=y' \
  'CONFIG_IP_SET_BITMAP_IPMAC=y' 'CONFIG_IP_SET_BITMAP_PORT=y' 'CONFIG_IP_SET_HASH_IP=y' \
  'CONFIG_IP_SET_HASH_IPMARK=y' 'CONFIG_IP_SET_HASH_IPPORT=y' 'CONFIG_IP_SET_HASH_IPPORTIP=y' \
  'CONFIG_IP_SET_HASH_IPPORTNET=y' 'CONFIG_IP_SET_HASH_IPMAC=y' 'CONFIG_IP_SET_HASH_MAC=y' \
  'CONFIG_IP_SET_HASH_NETPORTNET=y' 'CONFIG_IP_SET_HASH_NET=y' 'CONFIG_IP_SET_HASH_NETNET=y' \
  'CONFIG_IP_SET_HASH_NETPORT=y' 'CONFIG_IP_SET_HASH_NETIFACE=y' 'CONFIG_IP_SET_LIST_SET=y' \
  'CONFIG_NETFILTER_XT_MATCH_ADDRTYPE=y' 'CONFIG_NETFILTER_XT_SET=y' \
  'CONFIG_NETFILTER_XT_TARGET_LOG=y' 'CONFIG_NETFILTER_XT_MATCH_RECENT=y' \
  'CONFIG_IP6_NF_NAT=y' 'CONFIG_IP6_NF_TARGET_MASQUERADE=y' \
  'CONFIG_TCP_CONG_ADVANCED=y' 'CONFIG_TCP_CONG_BBR=y' 'CONFIG_TCP_CONG_CUBIC=y' \
  'CONFIG_TCP_CONG_BIC=y' 'CONFIG_TCP_CONG_WESTWOOD=y' 'CONFIG_TCP_CONG_HTCP=y' \
  'CONFIG_NET_SCH_FQ=y' \
  'CONFIG_NET_SCH_FQ_CODEL=y' 'CONFIG_NET_SCH_CAKE=y' 'CONFIG_NET_ACT_CONNMARK=y' \
  'CONFIG_IP_NF_TARGET_TTL=y' 'CONFIG_IP6_NF_TARGET_HL=y' 'CONFIG_IP6_NF_MATCH_HL=y' \
  'CONFIG_WIREGUARD=y' 'CONFIG_CIFS=y' 'CONFIG_NETWORK_FILESYSTEMS=y' \
  'CONFIG_NETFS_SUPPORT=y' 'CONFIG_KEYS=y' 'CONFIG_CIFS_XATTR=y' 'CONFIG_CIFS_POSIX=y'; do
  set_config "${setting%%=*}" "${setting#*=}"
done
apply_patch_exact "$COMMON_DIR" "$BUILD_ROOT/kernel_patches/common/bbrv3/0001-net-tcp-backport-BBRv3-to-android15-6.6.patch"
# Per-socket BBRv3 ctx ownership and flag-dispatched loss hook.
apply_repo_patch_exact "$COMMON_DIR" patches/android15-6.6-bbr3-ctx-ownership.patch
grep -Fq '#define TCP_CONG_HAS_LOSS_HOOK' "$COMMON_DIR/include/net/tcp.h" || { echo "ERROR: BBRv3 loss-hook flag is absent" >&2; exit 1; }
if grep -Fq 'strncmp(ca_ops->name, "bbr3", 4)' "$COMMON_DIR/net/ipv4/tcp_input.c"; then
  echo "ERROR: BBRv3 name-compare loss hook remains" >&2
  exit 1
fi
set_config CONFIG_TCP_CONG_BBR3 y
disable_config CONFIG_DEFAULT_BBR
# Default cubic: BBR (v1 and v3) locks at the TCP Small Queues floor through
# WireGuard (measured 0.73 MB/s vs cubic 6.7-10 MB/s upload); bbr/bbr3 stay built in.
disable_config CONFIG_DEFAULT_BBR3
set_config CONFIG_DEFAULT_CUBIC y
set_config CONFIG_DEFAULT_TCP_CONG '"cubic"'

# nftables with the stock struct net layout: the generation cursor moves into
# net_generic data. The bridge family stays off because NETFILTER_FAMILY_BRIDGE
# grows struct netns_nf.
apply_repo_patch_exact "$COMMON_DIR" patches/android15-6.6-nf-tables-pernet-gencursor.patch
if grep -Fq 'struct netns_nftables' "$COMMON_DIR/include/net/net_namespace.h"; then
  echo "ERROR: struct net still carries the nf_tables member" >&2
  exit 1
fi
for cfg in \
  CONFIG_NF_TABLES CONFIG_NF_TABLES_INET CONFIG_NF_TABLES_NETDEV CONFIG_NFT_NUMGEN CONFIG_NFT_CT \
  CONFIG_NFT_CONNLIMIT CONFIG_NFT_LOG CONFIG_NFT_LIMIT CONFIG_NFT_MASQ CONFIG_NFT_REDIR CONFIG_NFT_NAT \
  CONFIG_NFT_TUNNEL CONFIG_NFT_QUOTA CONFIG_NFT_REJECT CONFIG_NFT_COMPAT CONFIG_NFT_HASH \
  CONFIG_NFT_FIB_INET CONFIG_NFT_XFRM CONFIG_NFT_SOCKET CONFIG_NFT_TPROXY CONFIG_NF_TABLES_IPV4 \
  CONFIG_NFT_DUP_IPV4 CONFIG_NFT_FIB_IPV4 CONFIG_NF_TABLES_ARP CONFIG_NF_TABLES_IPV6 \
  CONFIG_NFT_DUP_IPV6 CONFIG_NFT_FIB_IPV6; do set_config "$cfg" y; done
for cfg in \
  CONFIG_NFT_QUEUE CONFIG_NFT_OSF CONFIG_NFT_SYNPROXY CONFIG_NF_DUP_NETDEV CONFIG_NFT_DUP_NETDEV \
  CONFIG_NFT_FWD_NETDEV CONFIG_NFT_FIB_NETDEV CONFIG_NFT_REJECT_NETDEV CONFIG_NF_FLOW_TABLE \
  CONFIG_NF_TABLES_BRIDGE; do disable_config "$cfg"; done

# AmneziaWG built in next to WireGuard, from the reviewed in-tree import.
[[ ! -e "$COMMON_DIR/drivers/net/amneziawg" ]] || { echo "ERROR: refusing an existing AmneziaWG tree" >&2; exit 1; }
apply_repo_patch_exact "$COMMON_DIR" patches/amneziawg-v3.1.20260906-in-tree.patch
python3 - "$COMMON_DIR" <<'PY'
import pathlib, sys
root = pathlib.Path(sys.argv[1])
for name, anchor, entry, before in (
        ("drivers/net/Kconfig", "config EQUALIZER\n", 'source "drivers/net/amneziawg/Kconfig"\n\n', True),
        ("drivers/net/Makefile", "obj-$(CONFIG_WIREGUARD) += wireguard/\n", "obj-$(CONFIG_AMNEZIAWG) += amneziawg/\n", False)):
    path = root / name
    text = path.read_text()
    if text.count(anchor) != 1 or entry in text:
        raise SystemExit("AmneziaWG anchor changed: " + name)
    path.write_text(text.replace(anchor, entry + anchor if before else anchor + entry, 1))
PY
set_config CONFIG_AMNEZIAWG y
disable_config CONFIG_AMNEZIAWG_DEBUG

# PIE/FQ-PIE queue disciplines and the NFSv4 client (4.0, 4.1, 4.2 only).
for cfg in CONFIG_NET_SCH_PIE CONFIG_NET_SCH_FQ_PIE CONFIG_NFS_FS CONFIG_NFS_V4 CONFIG_NFS_V4_1 \
  CONFIG_NFS_V4_2 CONFIG_NFS_USE_KERNEL_DNS CONFIG_NFS_DISABLE_UDP_SUPPORT; do set_config "$cfg" y; done
for cfg in CONFIG_NFS_V2 CONFIG_NFS_V3 CONFIG_NFS_SWAP CONFIG_NFS_V4_1_MIGRATION CONFIG_NFS_USE_LEGACY_DNS \
  CONFIG_NFS_V4_2_READ_PLUS CONFIG_NFSD; do disable_config "$cfg"; done

# DroidSpaces KMI-generation 6/7/8 compatibility path.
apply_patch_exact "$COMMON_DIR" "$DROIDSPACES_DIR/Documentation/resources/kernel-patches/GKI/below-kernel-6.12/001.GKI-below-6.12-fix_sysvipc_kabi_6_7_8.patch"
# Creating a user namespace requires CAP_SYS_ADMIN in the caller's namespace.
apply_repo_patch_exact "$COMMON_DIR" patches/android15-6.6-userns-require-cap-sys-admin.patch
# DroidSpaces GKI required, then optional recommended configs.
for cfg in \
  CONFIG_DEVTMPFS CONFIG_IPC_NS CONFIG_NETFILTER_XT_MATCH_ADDRTYPE CONFIG_PID_NS CONFIG_POSIX_MQUEUE \
  CONFIG_SYSVIPC CONFIG_IP6_NF_NAT CONFIG_IP6_NF_TARGET_MASQUERADE CONFIG_IP6_NF_TARGET_REJECT \
  CONFIG_IP_NF_TARGET_REJECT CONFIG_IP_SET CONFIG_IP_SET_HASH_IP CONFIG_IP_SET_HASH_NET CONFIG_MACVLAN \
  CONFIG_NETFILTER_XT_MATCH_RECENT CONFIG_NETFILTER_XT_SET CONFIG_NETFILTER_XT_TARGET_LOG \
  CONFIG_TMPFS_POSIX_ACL CONFIG_TMPFS_XATTR CONFIG_USER_NS; do set_config "$cfg" y; done
for cfg in CONFIG_BINFMT_MISC CONFIG_BINFMT_SCRIPT CONFIG_BINFMT_ELF; do set_config "$cfg" y; done

# DroidSpaces optional CPU/process limits (not upstream requirements).
for cfg in CONFIG_CGROUPS CONFIG_CGROUP_SCHED CONFIG_FAIR_GROUP_SCHED; do
  set_config "$cfg" y
done

# Upstream warns both resource-limit options break stock module kABI.
set_config CONFIG_CFS_BANDWIDTH n
set_config CONFIG_CGROUP_PIDS n

# NTSync and Unicode paths from the pinned Wild kernel-patches snapshot.
apply_patch_exact "$COMMON_DIR" "$BUILD_ROOT/kernel_patches/common/ntsync/ntsync_compat_android15-6.6.patch"
apply_patch_exact "$COMMON_DIR" "$BUILD_ROOT/kernel_patches/common/ntsync/ntsync_base.patch"
# Retry the /dev/ntsync permission pass until ueventd creates the node.
apply_repo_patch_exact "$COMMON_DIR" patches/ntsync-dev-node-permission-retry.patch
grep -Fq 'NTSYNC_PERM_TRIES' "$COMMON_DIR/drivers/misc/ntsync.c" || { echo "ERROR: NTSync permission retry is absent" >&2; exit 1; }
set_config CONFIG_NTSYNC y
apply_patch_exact "$COMMON_DIR" "$BUILD_ROOT/kernel_patches/common/unicode_bypass_fix_6.1+.patch"

# Explicit two-patch ARM64 performance experiment carried over from the accepted 5.10 build.
PREFETCH_PATCH="$BUILD_ROOT/kernel_patches/common/mem_opt_prefetch.patch"
ALIGN_PATCH="$BUILD_ROOT/kernel_patches/common/clear_page_16bytes_align.patch"
apply_patch_exact "$COMMON_DIR" "$PREFETCH_PATCH"
apply_clear_page_alignment_port "$COMMON_DIR" "$ALIGN_PATCH"
grep -Fq 'prfm    pldl1strm, [src, #(1*L1_CACHE_BYTES)]' "$COMMON_DIR/arch/arm64/lib/copy_template.S" || { echo "ERROR: first copy prefetch marker missing" >&2; exit 1; }
grep -Fq 'prfm    pldl1strm, [src, #(4*L1_CACHE_BYTES)]' "$COMMON_DIR/arch/arm64/lib/copy_template.S" || { echo "ERROR: second copy prefetch marker missing" >&2; exit 1; }
grep -Fq '.p2align 4' "$COMMON_DIR/arch/arm64/lib/clear_page.S" || { echo "ERROR: clear_page alignment marker missing" >&2; exit 1; }

# FUSE-BPF runtime fixes (the same bugs the 5.10 backport fixes).
apply_repo_patch_exact "$COMMON_DIR" patches/android15-6.6-fuse-bpf-fixes.patch

# The phone as USB CD/DVD drive: an image over 2.36 GB is a DVD, not a truncated CD.
apply_repo_patch_exact "$COMMON_DIR" patches/android15-6.6-mass-storage-dvd.patch

# Wild miscellaneous and BTF configs.
for cfg in CONFIG_OVERLAY_FS CONFIG_TMPFS_XATTR CONFIG_TMPFS_POSIX_ACL CONFIG_KALLSYMS CONFIG_KALLSYMS_ALL CONFIG_BPF_EVENTS CONFIG_KPROBE_EVENTS CONFIG_UPROBES CONFIG_UPROBE_EVENTS CONFIG_FUSE_FS CONFIG_FUSE_BPF CONFIG_DEBUG_INFO_BTF; do set_config "$cfg" y; done
set_config CONFIG_BPF_SYSCALL y

# USB serial (ttyUSB, ttyACM) built in: the stock usbserial.ko and cdc-acm.ko do not load since 6.6.160
# (__tty_port_tty_hangup is gone), and the stock set has no CP210x or CH341 driver. ISO images open on the phone.
# BLK_DEV_SR stays off: it selects CDROM, which changes struct gendisk.
for cfg in CONFIG_USB_SERIAL CONFIG_USB_SERIAL_FTDI_SIO CONFIG_USB_SERIAL_CP210X CONFIG_USB_SERIAL_CH341 CONFIG_USB_ACM CONFIG_ISO9660_FS CONFIG_JOLIET CONFIG_UDF_FS; do set_config "$cfg" y; done
for module in drivers/usb/class/cdc-acm.ko drivers/usb/serial/ftdi_sio.ko drivers/usb/serial/usbserial.ko; do
  if [[ "$(grep -cF "\"$module\"," "$COMMON_DIR/modules.bzl")" != 1 ]]; then
    echo "ERROR: $module is not listed exactly once in modules.bzl" >&2
    exit 1
  fi
  sed -i "\|^[[:blank:]]*\"$module\",\$|d" "$COMMON_DIR/modules.bzl"
done

# Bazel protected-export handling from live WildKernels. ABI compare bypass remains disabled.
rm -f "$COMMON_DIR"/android/abi_gki_protected_exports_*
if compgen -G "$COMMON_DIR/android/abi_gki_protected_exports_*" >/dev/null; then
  echo "ERROR: protected export files remain after removal" >&2
  exit 1
fi
if grep -q '"protected_exports_list"[[:space:]]*:[[:space:]]*"android/abi_gki_protected_exports_aarch64"' "$COMMON_DIR/BUILD.bazel"; then
  perl -pi -e 's/^\s*"protected_exports_list"\s*:\s*"android\/abi_gki_protected_exports_aarch64",\s*$//;' "$COMMON_DIR/BUILD.bazel"
fi
if grep -q '"protected_exports_list"[[:space:]]*:[[:space:]]*"android/abi_gki_protected_exports_aarch64"' "$COMMON_DIR/BUILD.bazel"; then
  echo "ERROR: protected_exports_list reference remains in BUILD.bazel" >&2
  exit 1
fi
sed -i 's/^\([[:blank:]]*protected_modules = \)\[.*\]$/\1[]/' "$COMMON_DIR/modules.bzl"
if ! grep -q '^[[:blank:]]*protected_modules = \[\]$' "$COMMON_DIR/modules.bzl"; then
  echo "ERROR: protected_modules was not set to [] in modules.bzl" >&2
  exit 1
fi

if grep -q 'protected_module_names_list' "$COMMON_DIR/BUILD.bazel"; then
  perl -pi -e 's/^\s*protected_module_names_list\s*=\s*":[A-Za-z0-9_]*_protected_module_names",\s*$//;' "$COMMON_DIR/BUILD.bazel"
  if grep -q 'protected_module_names_list' "$COMMON_DIR/BUILD.bazel"; then
    echo "ERROR: protected_module_names_list reference remains in BUILD.bazel" >&2
    exit 1
  fi
fi

# Generic GKI does not include vendor-specific device stubs.
# Install the canonical daily-driver release and suppress dirty suffixes before the source commit.
sed -i '$d' "$COMMON_DIR/scripts/setlocalversion"
printf 'echo "%s"\n' "$KERNEL_RELEASE" >> "$COMMON_DIR/scripts/setlocalversion"
chmod +x "$COMMON_DIR/scripts/setlocalversion"
sed -i '/stable_scmversion_cmd/s/-maybe-dirty//g' "$KERNEL_DIR/build/kernel/kleaf/impl/stamp.bzl"
sed -i 's/-dirty//' "$COMMON_DIR/scripts/setlocalversion"
GKI_BUILD_CONFIG="$COMMON_DIR/build.config.gki.aarch64"
if grep -q '^POST_DEFCONFIG_CMDS=' "$GKI_BUILD_CONFIG"; then
  sed -i 's/^POST_DEFCONFIG_CMDS=.*/POST_DEFCONFIG_CMDS=true/' "$GKI_BUILD_CONFIG"
else
  printf '%s\n' 'POST_DEFCONFIG_CMDS=true' >> "$GKI_BUILD_CONFIG"
fi
grep -q '^POST_DEFCONFIG_CMDS=true$' "$GKI_BUILD_CONFIG" || { echo "ERROR: POST_DEFCONFIG_CMDS was not set to true" >&2; exit 1; }

if [[ "$PHASE" == prepare ]]; then
  # compile sources this file; %q keeps upstream-derived values data.
  for name in SOURCE_DATE_EPOCH REPOSITORY_COMMIT KERNELSU_VERSION KERNELSU_TAG SUSFS_VERSION; do
    printf '%s=%q\n' "$name" "${!name}"
  done > "$BUILD_ROOT/state.env"
  BUILD_OWNED=0
  echo "PREPARED=$BUILD_ROOT"
  exit 0
fi
fi
FIXED_GIT_DATE="$(LC_ALL=C date -u -d "@${SOURCE_DATE_EPOCH}" '+%Y-%m-%dT%H:%M:%SZ')"
export SOURCE_DATE_EPOCH
export GIT_AUTHOR_DATE="$FIXED_GIT_DATE"
export GIT_COMMITTER_DATE="$FIXED_GIT_DATE"
export KBUILD_BUILD_USER=kleaf KBUILD_BUILD_HOST=build-host
export KBUILD_BUILD_TIMESTAMP="$(LC_ALL=C date -u -d "@${SOURCE_DATE_EPOCH}" '+%a %b %d %T UTC %Y')"
prepare_run_signing_key
git -C "$COMMON_DIR" add -A
git -C "$COMMON_DIR" -c user.name='Ivan Angelov' -c user.email='ivangotoy@gmail.com' commit -m 'Wild: GKI 6.6 exact GKI candidate'

cd "$KERNEL_DIR"
# Batch mode keeps the JVM and compiler descendants owned by the foreground
# guard; a shared persistent Bazel server would escape its resource boundary.
python3 "$REPO_ROOT/tools/resource_guard.py" --report "$BUILD_ROOT/resource-guard.json" -- \
  tools/bazel --batch build --config=fast --config=stamp --lto="$LTO_MODE" --disk_cache="$BAZEL_CACHE" //common:kernel_aarch64/Image
NORMAL_SOURCE="$KERNEL_DIR/bazel-bin/common/kernel_aarch64/Image"
[[ -s "$NORMAL_SOURCE" ]] || { echo "ERROR: normal Bazel Image missing" >&2; exit 1; }
find "$ANYKERNEL_DIR" -maxdepth 1 -type f -name 'Image*' -delete
cp "$NORMAL_SOURCE" "$ANYKERNEL_DIR/Image"

rm -rf "$ANYKERNEL_DIR/.git" "$ANYKERNEL_DIR/.github"

python3 "$REPO_ROOT/tools/verify_image.py" --family "$FAMILY" --image "$ANYKERNEL_DIR/Image" \
  --kernel-release "$KERNEL_RELEASE" --clang-version "$TOOLCHAIN_CLANG_VERSION" \
  --kernelsu-full-version "${KERNELSU_TAG}-${BAKASU_COMMIT:0:8}" --susfs-version "$SUSFS_VERSION" \
  --build-epoch "$SOURCE_DATE_EPOCH" --output "$BUILD_ROOT/image-inventory.json"
freshness post_compile
freshness pre_package

BAZEL_VERSION="$(cd "$KERNEL_DIR" && tools/bazel --batch version 2>/dev/null | sed -n 's/^Build label: //p')"
python3 "$REPO_ROOT/tools/provenance.py" image --family "$FAMILY" --artifact "$ARTIFACT" \
  --workspace "$REPO_ROOT" --inventory "$BUILD_ROOT/image-inventory.json" \
  --repository-commit "$REPOSITORY_COMMIT" \
  --field "build_epoch=$SOURCE_DATE_EPOCH" --field "lto=$LTO_MODE" \
  --field "build_system=Kleaf/Bazel $BAZEL_VERSION" --field "target_toolchain=$TOOLCHAIN_NAME" \
  --field "clang_version=$TOOLCHAIN_CLANG_VERSION" --field "lld_version=$TOOLCHAIN_LLD_VERSION" \
  --field "kernelsu_version=$KERNELSU_VERSION" --field "kernelsu_tag=$KERNELSU_TAG" \
  --field "susfs_version=$SUSFS_VERSION" \
  --output "$ANYKERNEL_DIR/gki-provenance.json"
chmod 0644 "$ANYKERNEL_DIR/gki-provenance.json"
# Written next to the output and renamed only when complete: a failed write never leaves a final-named ZIP.
export OUTPUT_ZIP_PARTIAL="$OUTPUT_ZIP.partial"
[[ ! -e "$OUTPUT_ZIP" ]] || { echo "ERROR: refusing to overwrite existing output: $OUTPUT_ZIP" >&2; exit 1; }
if ! python3 - "$ANYKERNEL_DIR" <<'PY'
import binascii, os, pathlib, struct, time, zlib

ZIP_METHOD_DEFLATED = 8
ZIP_COMPRESSION_LEVEL = 9
UTF8_FLAG = 0x0800
VERSION_NEEDED = 20
VERSION_MADE_BY_UNIX = 0x0314
root = pathlib.Path(os.sys.argv[1]).resolve()
out = pathlib.Path(os.environ["OUTPUT_ZIP_PARTIAL"])
date_time = time.gmtime(int(os.environ["SOURCE_DATE_EPOCH"]))[:6]
year, month, day, hour, minute, second = date_time
dos_time = (hour << 11) | (minute << 5) | (second // 2)
dos_date = ((year - 1980) << 9) | (month << 5) | day

def canonical_mode(relative):
    executable = relative == "anykernel.sh" or relative == "META-INF/com/google/android/update-binary" or relative.startswith("tools/")
    return 0o100755 if executable else 0o100644

files = sorted((p for p in root.rglob("*") if p.is_file() or p.is_symlink()), key=lambda p: p.relative_to(root).as_posix().encode())
central = []
with out.open("wb") as archive:
    for path in files:
        relative = path.relative_to(root).as_posix()
        source = path.resolve() if path.is_symlink() else path
        try:
            source.relative_to(root)
        except ValueError:
            raise SystemExit(f"symlink escapes package root: {relative}")
        data = source.read_bytes()
        name = relative.encode("utf-8")
        crc = binascii.crc32(data) & 0xFFFFFFFF
        # ZIP method 8 carries a raw RFC 1951 stream, without a zlib wrapper.
        deflater = zlib.compressobj(ZIP_COMPRESSION_LEVEL, zlib.DEFLATED, -15)
        compressed = deflater.compress(data) + deflater.flush()
        compressed_size = len(compressed)
        uncompressed_size = len(data)
        offset = archive.tell()
        archive.write(struct.pack(
            "<IHHHHHIIIHH",
            0x04034B50, VERSION_NEEDED, UTF8_FLAG, ZIP_METHOD_DEFLATED,
            dos_time, dos_date, crc, compressed_size, uncompressed_size, len(name), 0,
        ))
        archive.write(name)
        archive.write(compressed)
        central.append((name, crc, compressed_size, uncompressed_size, canonical_mode(relative), offset))
    central_offset = archive.tell()
    for name, crc, compressed_size, uncompressed_size, mode, offset in central:
        archive.write(struct.pack(
            "<IHHHHHHIIIHHHHHII",
            0x02014B50, VERSION_MADE_BY_UNIX, VERSION_NEEDED, UTF8_FLAG,
            ZIP_METHOD_DEFLATED, dos_time, dos_date, crc, compressed_size, uncompressed_size,
            len(name), 0, 0, 0, 0, mode << 16, offset,
        ))
        archive.write(name)
    central_size = archive.tell() - central_offset
    archive.write(struct.pack(
        "<IHHHHIIH",
        0x06054B50, 0, 0, len(central), len(central),
        central_size, central_offset, 0,
    ))
PY
then
  rm -f -- "$OUTPUT_ZIP_PARTIAL"
  echo "ERROR: AnyKernel ZIP write failed" >&2
  exit 1
fi
mv -f -- "$OUTPUT_ZIP_PARTIAL" "$OUTPUT_ZIP"

cd "$REPO_ROOT"
unzip -t "$OUTPUT_ZIP"
python3 - "$OUTPUT_ZIP" <<'PY'
import pathlib, stat, sys, zipfile
path = pathlib.Path(sys.argv[1])
with zipfile.ZipFile(path) as z:
    names = z.namelist()
    if len(names) != len(set(names)):
        raise SystemExit("duplicate ZIP entries")
    required = {"Image", "anykernel.sh", "tools/ak3-core.sh", "META-INF/com/google/android/update-binary"}
    missing = sorted(required - set(names))
    if missing:
        raise SystemExit(f"package entries missing: {missing}")
    image_payloads = sorted(name for name in names if "Image" in pathlib.PurePosixPath(name).name)
    if image_payloads != ["Image"]:
        raise SystemExit(f"package payload contract is not exactly one Image: {image_payloads}")
    patch_residue = sorted(name for name in names if pathlib.PurePosixPath(name).suffix == ".patch")
    if patch_residue:
        raise SystemExit(f"patch residue is forbidden: {patch_residue}")
    for info in z.infolist():
        p = pathlib.PurePosixPath(info.filename)
        if p.is_absolute() or ".." in p.parts:
            raise SystemExit(f"unsafe ZIP path: {info.filename}")
        file_type = (info.external_attr >> 16) & 0o170000
        if file_type not in (0, stat.S_IFREG):
            raise SystemExit(f"special ZIP entry rejected: {info.filename}")
        if info.compress_type != zipfile.ZIP_DEFLATED:
            raise SystemExit(f"unexpected ZIP compression method: {info.filename}")
        expected_mode = 0o755 if info.filename == "anykernel.sh" or info.filename == "META-INF/com/google/android/update-binary" or info.filename.startswith("tools/") else 0o644
        actual_mode = (info.external_attr >> 16) & 0o777
        if actual_mode != expected_mode:
            raise SystemExit(f"non-canonical ZIP mode: {info.filename}: {actual_mode:o} != {expected_mode:o}")
PY

python3 "$REPO_ROOT/tools/provenance.py" package --record "$ANYKERNEL_DIR/gki-provenance.json" \
  --zip "$OUTPUT_ZIP" --output "$OUTPUT_PROVENANCE"
reject_git_credentials
sha256sum "$OUTPUT_ZIP" "$OUTPUT_PROVENANCE"
echo "GKI_6_6_CANDIDATE_READY=$OUTPUT_ZIP"
