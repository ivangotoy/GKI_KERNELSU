#!/usr/bin/env bash
set -Eeuo pipefail

REPO_ROOT="${GITHUB_WORKSPACE:-$(pwd -P)}"
HOST_HOME="${HOME:?HOME must be set}"
HOST_CACHE_ROOT="${XDG_CACHE_HOME:-${HOST_HOME}/.cache}"
TARGET_CONFIG="$REPO_ROOT/.github/config/android15-6.6.json"
NOMOUNT_CONTRACT="$REPO_ROOT/.github/config/nomount.json"
NOMOUNT_CONTRACT_TOOL="$REPO_ROOT/tools/nomount_contract.py"
readarray -t CONFIG_IDENTITY < <(python3 - "$TARGET_CONFIG" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
print(data["selected_head_commit"][:7])
print(data["kernel_version"])
print(data["resolved_manifest"]["path"])
PY
)
CONFIG_SOURCE_SHORT="${CONFIG_IDENTITY[0]}"
CONFIG_KERNEL_VERSION="${CONFIG_IDENTITY[1]}"
CONFIG_MANIFEST_RELATIVE="${CONFIG_IDENTITY[2]}"
[[ "$CONFIG_SOURCE_SHORT" =~ ^[0-9a-f]{7}$ \
   && "$CONFIG_KERNEL_VERSION" =~ ^6\.6\.[0-9]+$ \
   && "$CONFIG_MANIFEST_RELATIVE" == ".github/config/manifests/android15-${CONFIG_KERNEL_VERSION}-lts-head.xml" ]] || {
  echo "ERROR: malformed selected source/version/manifest identity" >&2
  exit 1
}
PINNED_MANIFEST="$REPO_ROOT/$CONFIG_MANIFEST_RELATIVE"
BUILD_ROOT="${GKI_BUILD_ROOT:-${HOST_CACHE_ROOT}/gki/gki-build-${CONFIG_KERNEL_VERSION}-lts-head-${CONFIG_SOURCE_SHORT}-zyc18-fulllto}"
LOCK_DIR="${GKI_LOCK_DIR:-${HOST_CACHE_ROOT}/gki/locks}"
LOCK_FILE="$LOCK_DIR/gki-android15-${CONFIG_KERNEL_VERSION}-lts-head-${CONFIG_SOURCE_SHORT}-zyc-clang-18.0.0git-20240124-fulllto.lock"
BAZEL_CACHE="${GKI_BAZEL_CACHE_DIR:-${HOST_CACHE_ROOT}/gki/bazel-android15-${CONFIG_KERNEL_VERSION}-lts-head-${CONFIG_SOURCE_SHORT}-zyc-clang-18.0.0git-20240124-fulllto}"
SIGNING_KEY_CACHE="$BAZEL_CACHE/.gki-run-signing-key.pem"
SIGNING_KEY_SHA256=""
KERNEL_DIR="$BUILD_ROOT/kernel"
KERNEL_CACHE="$(python3 "$REPO_ROOT/tools/resolve_android15_source_cache.py")"
COMMON_DIR="$KERNEL_DIR/common"
ANYKERNEL_DIR="$BUILD_ROOT/AnyKernel3"
NOMOUNT_DIR="$BUILD_ROOT/NoMount"
OUTPUT_DIR="${GKI_OUTPUT_DIR:-$REPO_ROOT}"
BUILD_OWNED=0
readonly ZYC_TOOLCHAIN_ROOT="${GKI_TOOLCHAIN_CACHE_DIR:-${HOST_CACHE_ROOT}/gki/toolchain/zyc-clang-18.0.0git-20240124}"

case "$BUILD_ROOT" in
  /*/gki-build-"${CONFIG_KERNEL_VERSION}"-lts-head-"${CONFIG_SOURCE_SHORT}"-zyc18-fulllto) ;;
  *)
    echo "ERROR: GKI_BUILD_ROOT must be absolute and retain the canonical build basename" >&2
    exit 1
    ;;
esac

cleanup() {
  local rc=$?
  local reject_count
  if [[ "$rc" -ne 0 && "$BUILD_OWNED" == 1 \
        && -n "${GKI_PATCH_REJECTS_DIR:-}" && -d "$BUILD_ROOT" ]]; then
    if reject_count="$(bash "$REPO_ROOT/.github/actions/scan-patch-rejects/scan.sh" \
        "$BUILD_ROOT" "$GKI_PATCH_REJECTS_DIR")"; then
      printf 'Preserved %s reject file(s) before build cleanup\n' "$reject_count" >&2
    else
      printf 'ERROR: failed to preserve reject files before build cleanup\n' >&2
    fi
  fi
  if [[ "$BUILD_OWNED" == 1 && -n "${BUILD_ROOT:-}" && "$BUILD_ROOT" == */gki-build-"${CONFIG_KERNEL_VERSION}"-lts-head-"${CONFIG_SOURCE_SHORT}"-zyc18-fulllto && -d "$BUILD_ROOT" && ! -L "$BUILD_ROOT" ]]; then
    rm -rf -- "$BUILD_ROOT"
  fi
  return "$rc"
}

json_value() {
  python3 - "$TARGET_CONFIG" "$1" <<'PY'
import json, sys
value = json.load(open(sys.argv[1], encoding="utf-8"))
for part in sys.argv[2].split("."):
    value = value[int(part)] if isinstance(value, list) else value[part]
print(value)
PY
}

json_value_from_file() {
  python3 - "$1" "$2" <<'PY'
import json, sys
value = json.load(open(sys.argv[1], encoding="utf-8"))
for part in sys.argv[2].split("."):
    value = value[int(part)] if isinstance(value, list) else value[part]
print(value)
PY
}

resolve_zyc_tool() {
  local root="$1" tool="$2" root_real tool_real
  [[ -d "$root" && ! -L "$root" ]] || { echo "ERROR: frozen ZyC toolchain root is missing or symlinked" >&2; return 1; }
  root_real="$(realpath -e -- "$root")" || { echo "ERROR: frozen ZyC toolchain root is unresolved" >&2; return 1; }
  [[ -f "$tool" ]] || { echo "ERROR: frozen ZyC tool is missing" >&2; return 1; }
  tool_real="$(realpath -e -- "$tool")" || { echo "ERROR: frozen ZyC tool is unresolved" >&2; return 1; }
  case "$tool_real" in
    "$root_real"/*) ;;
    *) echo "ERROR: frozen ZyC tool resolves outside root" >&2; return 1 ;;
  esac
  printf '%s\n' "$tool_real"
}

require_disk_backed() {
  local path="$1" parent source fs fs_findmnt source_real attested=false
  parent="$path"
  while [[ ! -e "$parent" ]]; do parent="${parent%/*}"; done
  fs="$(df -P -T "$parent" | awk 'NR == 2 {print $2}')"
  read -r source fs_findmnt < <(findmnt -no SOURCE,FSTYPE --target "$parent")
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

prepare_run_signing_key() {
  local target="$COMMON_DIR/certs/run_signing_key.pem"
  local candidate="${SIGNING_KEY_CACHE}.new"
  local kleaf="$KERNEL_DIR/build/kernel/kleaf/common_kernels.bzl"
  local git_dir expected_git_dir git_info git_exclude
  local key_public cert_public
  [[ -d "$BAZEL_CACHE" && ! -L "$BAZEL_CACHE" && -O "$BAZEL_CACHE" ]] || {
    echo "ERROR: run signing-key cache directory is unsafe" >&2
    exit 1
  }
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
  SIGNING_KEY_SHA256="$(sha256sum "$SIGNING_KEY_CACHE" | awk '{print $1}')"
  [[ "$SIGNING_KEY_SHA256" =~ ^[0-9a-f]{64}$ ]] || {
    echo "ERROR: run-scoped kernel signing-key identity is malformed" >&2
    exit 1
  }
}

reject_git_credentials() {
  local output status
  set +e
  output="$(git config --show-origin --get-regexp '(^credential\..*helper$|^http\..*extraheader$|^includeif\.)' </dev/null)"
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

ls_remote_with_retry() {
  local url="$1" ref="$2"
  local attempt=1 output status
  while true; do
    set +e
    output="$(timeout 90s git -c credential.helper= -c http.extraheader= ls-remote --refs "$url" "$ref" < /dev/null)"
    status=$?
    set -e
    if (( status == 0 )); then
      printf "%s\n" "$output"
      return 0
    fi
    test "$attempt" -lt 5 || return "$status"
    sleep 30
    attempt=$((attempt + 1))
  done
}

verify_component_freshness() {
  python3 "$REPO_ROOT/tools/susfs_patch_contract.py" freshness "$REPO_ROOT" >/dev/null
  local phase="$1" spec url ref expected actual kernel_patches_live=""
  while IFS='|' read -r url ref expected; do
    [[ -n "$url" ]] || continue
    spec="$(ls_remote_with_retry "$url" "$ref")"
    actual="$(awk -v ref="$ref" '$2 == ref {print $1}' <<<"$spec")"
    [[ "$spec" == "$actual"$'\t'"$ref" ]] || {
      echo "ERROR: component freshness failed at $phase: $ref" >&2; exit 1;
    }
    if [[ "$url" == "https://github.com/WildKernels/kernel_patches.git" ]]; then
      kernel_patches_live="$actual"
    elif [[ "$url" == "https://github.com/pershoot/KernelSU-Next.git" &&
            ( "$ref" == "refs/heads/dev-susfs" || "$ref" == "refs/heads/dev" ) &&
            "$actual" != "$expected" ]]; then
      echo "ERROR: KernelSU refs moved; run the component refresh workflow" >&2
      exit 1
    elif [[ "$actual" != "$expected" ]]; then
      echo "ERROR: component freshness failed at $phase: $ref" >&2; exit 1
    fi
  done <<EOF
https://github.com/pershoot/KernelSU-Next.git|refs/heads/dev-susfs|$KSUN_COMMIT
https://github.com/pershoot/KernelSU-Next.git|refs/heads/dev|$KSUN_BASE_COMMIT
$KSUN_OFFICIAL_REPOSITORY|refs/heads/$KSUN_OFFICIAL_BRANCH|$KSUN_OFFICIAL_SYNC_COMMIT
$KSUN_OFFICIAL_REPOSITORY|refs/tags/$KSUN_TAG|$KSUN_TAG_OBJECT
https://gitlab.com/simonpunk/susfs4ksu.git|refs/heads/gki-android15-6.6|$SUSFS_COMMIT
https://github.com/WildKernels/kernel_patches.git|refs/heads/main|$KERNEL_PATCHES_COMMIT
https://github.com/WildKernels/AnyKernel3.git|refs/heads/gki-2.0|$ANYKERNEL_COMMIT
https://github.com/vc-teahouse/Baseband-guard.git|refs/heads/main|$BBG_COMMIT
https://github.com/ravindu644/Droidspaces-OSS.git|refs/heads/main|$DROIDSPACES_COMMIT
$NOMOUNT_REPOSITORY|$NOMOUNT_SOURCE_REF|$NOMOUNT_COMMIT
EOF
  if [[ "$kernel_patches_live" != "$KERNEL_PATCHES_COMMIT" ]]; then
    python3 "$REPO_ROOT/tools/kernel_patches_semantic_freshness.py" \
      --repository https://github.com/WildKernels/kernel_patches.git \
      --live "$kernel_patches_live" --workspace "$REPO_ROOT" || {
        echo "ERROR: kernel_patches semantic freshness failed at $phase" >&2
        exit 1
      }
  fi
  verify_selected_lts_head || {
        echo "ERROR: selected live LTS head freshness failed at $phase" >&2
        exit 1
      }
}

clone_exact() {
  local url="$1" commit="$2" destination="$3"
  rm -rf -- "$destination"
  git init -q "$destination"
  git -C "$destination" remote add origin "$url"
  timeout 10m git -C "$destination" fetch --depth=1 origin "$commit" < /dev/null
  git -C "$destination" checkout -q --detach FETCH_HEAD
  [[ "$(git -C "$destination" rev-parse HEAD)" == "$commit" ]] || {
    echo "ERROR: exact dependency checkout mismatch: $destination" >&2
    exit 1
  }
}

clone_exact_full() {
  local url="$1" commit="$2" destination="$3"
  rm -rf -- "$destination"
  git init -q "$destination"
  git -C "$destination" remote add origin "$url"
  timeout 10m git -C "$destination" fetch --no-tags origin "$commit" < /dev/null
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
  local config_request='CONFIG_NOMOUNT=y'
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
  set_config "${config_request%%=*}" "${config_request#*=}"
  # WildKernels 29c6aaa7: OPEN_REDIRECT is enabled alongside NoMount.
  set_config CONFIG_KSU_SUSFS_OPEN_REDIRECT y
  python3 "$NOMOUNT_CONTRACT_TOOL" verify-source \
    "$NOMOUNT_CONTRACT" "$NOMOUNT_DIR" "$COMMON_DIR"
}

clone_kernelsu_exact() {
  local destination="$1"
  rm -rf -- "$destination"
  git init -q "$destination"
  git -C "$destination" remote add origin https://github.com/pershoot/KernelSU-Next.git
  git -C "$destination" remote add official "$KSUN_OFFICIAL_REPOSITORY"
  timeout 10m git -C "$destination" fetch --no-tags origin "$KSUN_COMMIT" < /dev/null
  git -C "$destination" checkout -q --detach FETCH_HEAD
  timeout 10m git -C "$destination" fetch --no-tags official \
    "$KSUN_BASE_COMMIT" < /dev/null
  timeout 10m git -C "$destination" fetch --no-tags origin "$KSUN_TAG_OBJECT" < /dev/null
  git -C "$destination" update-ref \
    "refs/remotes/official/${KSUN_OFFICIAL_BRANCH}" "$KSUN_BASE_COMMIT"
  git -C "$destination" update-ref "refs/tags/${KSUN_TAG}" "$KSUN_TAG_OBJECT"
  [[ "$(git -C "$destination" rev-parse HEAD)" == "$KSUN_COMMIT" ]] || {
    echo "ERROR: exact KernelSU source checkout mismatch" >&2
    exit 1
  }
}

derive_kernelsu_official_sync() {
  local repository="$1" sync_commit commits_count tag tag_object tag_commit
  [[ "$(git -C "$repository" remote get-url official)" == "$KSUN_OFFICIAL_REPOSITORY" ]] || {
    echo "ERROR: KernelSU official repository changed" >&2
    exit 1
  }
  sync_commit="$(git -C "$repository" merge-base HEAD \
    "refs/remotes/official/${KSUN_OFFICIAL_BRANCH}")"
  [[ "$sync_commit" == "$KSUN_BASE_COMMIT" && "$sync_commit" == "$KSUN_OFFICIAL_SYNC_COMMIT" ]] || {
    echo "ERROR: KernelSU official sync point mismatch: $sync_commit" >&2
    exit 1
  }
  commits_count="$(git -C "$repository" rev-list --count "$sync_commit")"
  KSUN_DERIVED_VERSION="$((KSUN_VERSION_OFFSET + commits_count))"
  tag="$(git -C "$repository" describe --tags --abbrev=0 "$sync_commit")"
  tag_object="$(git -C "$repository" rev-parse "refs/tags/${tag}")"
  tag_commit="$(git -C "$repository" rev-parse "refs/tags/${tag}^{commit}")"
  [[ "$KSUN_DERIVED_VERSION" == "$KSUN_VERSION" \
     && "$tag" == "$KSUN_TAG" \
     && "$tag_object" == "$KSUN_TAG_OBJECT" \
     && "$tag_commit" == "$KSUN_TAG_COMMIT" ]] || {
    echo "ERROR: KernelSU official-sync version/tag identity mismatch" >&2
    exit 1
  }
}

apply_patch_exact() {
  local directory="$1" patch_file="$2"
  [[ -s "$patch_file" ]] || {
    echo "ERROR: patch is absent or empty: $patch_file" >&2
    exit 1
  }
  patch --batch --forward --no-backup-if-mismatch -d "$directory" -p1 < "$patch_file"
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

verify_selected_lts_head() {
  ls_remote_with_retry https://android.googlesource.com/kernel/common.git "$SOURCE_BRANCH_REF" | \
    python3 "$REPO_ROOT/tools/android15_6_6_release_resolver.py" \
      --expected-branch-ref "$SOURCE_BRANCH_REF" \
      --expected-head "$SELECTED_HEAD_COMMIT"
}

install_pinned_manifest() {
  local expected actual
  expected="$(json_value resolved_manifest.sha256)"
  actual="$(sha256sum "$PINNED_MANIFEST" | awk '{print $1}')"
  [[ "$actual" == "$expected" ]] || { echo "ERROR: pinned manifest hash mismatch" >&2; exit 1; }
  cp "$PINNED_MANIFEST" "$KERNEL_DIR/.repo/manifests/default.xml"
}

verify_resolved_manifest() {
  python3 "$REPO_ROOT/tools/verify_manifest_source.py" \
    "$PINNED_MANIFEST" "$KERNEL_DIR" "$(json_value resolved_manifest.project_count)" || return 1
  cp "$PINNED_MANIFEST" "$OUTPUT_MANIFEST"
}

extract_and_verify_config() {
  local image="$1"
  GKI_EXPECTED_SUSFS_VERSION="$SUSFS_VERSION" \
    python3 "$REPO_ROOT/tools/compiled-config-inventory.py" "$image" "$OUTPUT_CONFIG" "$TARGET_CONFIG" "$REPOSITORY_COMMIT" "$COMMON_DIR"
  python3 - "$image" <<'PY'
import gzip, pathlib, sys
image = pathlib.Path(sys.argv[1]).read_bytes()
start = image.find(b"IKCFG_ST")
end = image.find(b"IKCFG_ED", start + 8)
if start < 0 or end < 0:
    raise SystemExit("embedded IKCONFIG markers are missing")
config = gzip.decompress(image[start + 8:end]).decode("utf-8")
required = (
    "CONFIG_ARM64_PAGE_SHIFT=12",
    "CONFIG_ARM64_4K_PAGES=y",
    "# CONFIG_ARM64_16K_PAGES is not set",
    "CONFIG_KSU=y",
    "CONFIG_NOMOUNT=y",
    "CONFIG_KSU_SUSFS=y",
    "CONFIG_KSU_SUSFS_OPEN_REDIRECT=y",
    "CONFIG_BBG=y",
    "CONFIG_DEBUG_INFO_BTF=y",
    "CONFIG_LTO=y",
    "CONFIG_LTO_CLANG=y",
    "CONFIG_LTO_CLANG_FULL=y",
    "# CONFIG_LTO_CLANG_THIN is not set",
    "# CONFIG_LTO_NONE is not set",
    "CONFIG_NTSYNC=y",
    "CONFIG_BPF_SYSCALL=y",
    "CONFIG_TCP_CONG_BBR=y",
    "CONFIG_TCP_CONG_BBR3=y",
    "# CONFIG_DEFAULT_BBR is not set",
    "CONFIG_DEFAULT_BBR3=y",
    'CONFIG_DEFAULT_TCP_CONG="bbr3"',
    "CONFIG_CIFS_XATTR=y",
    "CONFIG_USER_NS=y",
)
for line in required:
    if line not in config.splitlines():
        raise SystemExit(f"required compiled config is absent: {line}")
forbidden = (
    "CONFIG_LTO_NONE=y",
    "CONFIG_LTO_CLANG_THIN=y",
    "CONFIG_DEFAULT_BBR=y",
    'CONFIG_DEFAULT_TCP_CONG="bbr"',
)
for line in forbidden:
    if line in config.splitlines():
        raise SystemExit(f"forbidden compiled config is present: {line}")
PY
}

prepare_frozen_zyc_toolchain() {
  local toolchain_parent="$KERNEL_DIR/prebuilts/clang/host/linux-x86"
  local toolchain_root="$toolchain_parent/clang-r510928"
  local build_config="$COMMON_DIR/build.config.constants"
  local versions_file="$toolchain_parent/kleaf/versions.bzl"
  local build_metadata_sha256 zyc_clang_target zyc_lld_target

  [[ "$TOOLCHAIN_NAME" == "zyc-clang-18.0.0git-20240124" \
     && "$TOOLCHAIN_SELECTION" == "frozen-overlay-at-common-clang-r510928-path" ]] || {
    echo "ERROR: exact frozen ZyC selection contract changed" >&2
    exit 1
  }
  zyc_clang_target="$(resolve_zyc_tool "$ZYC_TOOLCHAIN_ROOT" "$ZYC_TOOLCHAIN_ROOT/bin/clang")" || exit 1
  zyc_lld_target="$(resolve_zyc_tool "$ZYC_TOOLCHAIN_ROOT" "$ZYC_TOOLCHAIN_ROOT/bin/ld.lld")" || exit 1
  require_disk_backed "$ZYC_TOOLCHAIN_ROOT"
  printf '%s  %s\n' "$TOOLCHAIN_CLANG_SHA256" "$zyc_clang_target" | sha256sum --check --status || { echo "ERROR: frozen ZyC clang identity mismatch" >&2; exit 1; }
  printf '%s  %s\n' "$TOOLCHAIN_LLD_SHA256" "$zyc_lld_target" | sha256sum --check --status || { echo "ERROR: frozen ZyC LLD identity mismatch" >&2; exit 1; }
  [[ "$("$ZYC_TOOLCHAIN_ROOT/bin/clang" --version | sed -n '1p')" == "$TOOLCHAIN_CLANG_VERSION" ]] || { echo "ERROR: frozen ZyC clang version mismatch" >&2; exit 1; }
  [[ "$("$ZYC_TOOLCHAIN_ROOT/bin/ld.lld" --version | sed -n '1p')" == "$TOOLCHAIN_LLD_VERSION" ]] || { echo "ERROR: frozen ZyC LLD version mismatch" >&2; exit 1; }
  [[ -d "$toolchain_root" && ! -L "$toolchain_root" && -f "$toolchain_root/BUILD.bazel" && ! -L "$toolchain_root/BUILD.bazel" ]] || { echo "ERROR: Kleaf toolchain destination is unsafe" >&2; exit 1; }
  build_metadata_sha256="$(sha256sum "$toolchain_root/BUILD.bazel" | awk '{print $1}')"
  cp -a "$ZYC_TOOLCHAIN_ROOT/." "$toolchain_root/"
  [[ "$(sha256sum "$toolchain_root/BUILD.bazel" | awk '{print $1}')" == "$build_metadata_sha256" ]] || { echo "ERROR: ZyC overlay changed Kleaf metadata" >&2; exit 1; }
  grep -qxF "CLANG_VERSION=r510928" "$build_config" || { echo "ERROR: clang-r510928 overlay selector is absent" >&2; exit 1; }
  grep -qxF '    "r510928",' "$versions_file" || { echo "ERROR: Kleaf clang-r510928 registration is absent" >&2; exit 1; }
  printf '%s  %s\n' "$TOOLCHAIN_CLANG_SHA256" "$toolchain_root/bin/clang" | sha256sum --check --status || { echo "ERROR: staged ZyC clang identity mismatch" >&2; exit 1; }
  printf '%s  %s\n' "$TOOLCHAIN_LLD_SHA256" "$toolchain_root/bin/ld.lld" | sha256sum --check --status || { echo "ERROR: staged ZyC LLD identity mismatch" >&2; exit 1; }
}

for tool in awk base64 chmod cmp cp curl df findmnt flock git grep install ln mkdir mv openssl patch perl python3 realpath rm sed sha256sum stat timeout unzip; do
  require_command "$tool"
done
[[ -f "$TARGET_CONFIG" && -f "$PINNED_MANIFEST" ]] || { echo "ERROR: missing target config or pinned manifest" >&2; exit 1; }
[[ -f "$NOMOUNT_CONTRACT" && -f "$NOMOUNT_CONTRACT_TOOL" ]] || { echo "ERROR: missing NoMount contract or validator" >&2; exit 1; }
[[ -x "$REPO_ROOT/tools/selinux_hide_compat.py" ]] || { echo "ERROR: missing selinux_hide compatibility tool" >&2; exit 1; }
[[ -z "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=all)" ]] || { echo "ERROR: repository worktree is not clean" >&2; exit 1; }
reject_git_credentials
python3 "$REPO_ROOT/tools/gki_6_6_contract.py" validate "$TARGET_CONFIG"
CALIBRATION_STATE="$(python3 "$REPO_ROOT/tools/refresh_android15_6_6_components.py" calibration-state)"
case "$CALIBRATION_STATE" in
  stale)
    echo "ERROR: build contract calibration is stale; run the Android15 refresh workflow" >&2
    exit 1
    ;;
  pending|frozen) ;;
  *) echo "ERROR: unknown Android15 calibration state" >&2; exit 1;;
esac
python3 "$NOMOUNT_CONTRACT_TOOL" validate "$NOMOUNT_CONTRACT"
REPOSITORY_COMMIT="$(git -C "$REPO_ROOT" rev-parse HEAD)"
ARTIFACT="$(json_value build_identity.artifact_stem)"
BUILD_IDENTITY_PROFILE="$(json_value build_identity.profile)"
BUILD_IDENTITY_LABEL="$(json_value build_identity.label)"
BUILD_IDENTITY_SOURCE_SHORT="$(json_value build_identity.source_short)"
KERNEL_RELEASE="$(json_value build_identity.kernel_release)"
OUTPUT_ZIP="$OUTPUT_DIR/$ARTIFACT.zip"
OUTPUT_PROVENANCE="$OUTPUT_DIR/$ARTIFACT.provenance.json"
OUTPUT_CONFIG="$OUTPUT_DIR/$ARTIFACT.compiled-config.json"
OUTPUT_MANIFEST="$OUTPUT_DIR/$ARTIFACT.resolved-manifest.xml"
CACHE_CORRECTNESS_OUTPUT="$OUTPUT_DIR/$ARTIFACT.cache-correctness.json"
CACHE_CORRECTNESS_TOOL="$REPO_ROOT/tools/cache-correctness-audit.py"
RUNTIME_VALIDATION_TEMPLATE="$OUTPUT_DIR/$ARTIFACT.runtime-validation-template.json"
RUNTIME_VALIDATION_TOOL="$REPO_ROOT/tools/runtime-kernelsu-susfs-validation.py"
PSTORE_AUDIT_TEMPLATE="$OUTPUT_DIR/$ARTIFACT.pstore-audit-template.json"
PSTORE_AUDIT_TOOL="$REPO_ROOT/tools/pstore-audit.py"
BBG_SOURCE_CONTRACT="$OUTPUT_DIR/$ARTIFACT.bbg-source-contract.json"
BBG_RUNTIME_TEMPLATE="$OUTPUT_DIR/$ARTIFACT.bbg-runtime-template.json"
BBG_CONTRACT_TOOL="$REPO_ROOT/tools/baseband-guard-contract.py"

SOURCE_MODE="$(json_value source_mode)"
SOURCE_BRANCH_REF="$(json_value source_branch_ref)"
SELECTED_HEAD_COMMIT="$(json_value selected_head_commit)"
SELECTED_SOURCE_DATE_EPOCH="$(json_value source_date_epoch)"
SELECTED_SOURCE_DATE_ISO8601="$(json_value source_date_iso8601)"
PATCHLEVEL_BASELINE_TAG="$(json_value patchlevel_baseline.tag)"
PATCHLEVEL_BASELINE_TAG_REF="$(json_value patchlevel_baseline.tag_ref)"
PATCHLEVEL_BASELINE_TAG_OBJECT="$(json_value patchlevel_baseline.tag_object)"
PATCHLEVEL_BASELINE_PEELED_COMMIT="$(json_value patchlevel_baseline.peeled_commit)"
MANIFEST_BRANCH="$(json_value manifest_branch)"
MANIFEST_HEAD="$(json_value manifest_head)"
KERNEL_VERSION="$(json_value kernel_version)"
KERNEL_SUBLEVEL="$(json_value sublevel)"
KMI_GENERATION="$(json_value kmi_generation)"
PAGE_SIZE_KIB="$(json_value page_size_kib)"
EXPECTED_CONFIG_SHA256="$(json_value candidate_calibration.expected_compiled_config_sha256)"
OBSERVED_NORMAL_IMAGE_SHA256="$(json_value candidate_calibration.observed_normal_image_sha256)"
CONFIG_CALIBRATION_SOURCE="$(json_value candidate_calibration.source)"
LTO_MODE="$(json_value build_profile.lto_mode)"
COMPONENT_PIN_POLICY="$(json_value build_profile.component_pin_policy)"
TOOLCHAIN_NAME="$(json_value official_toolchain.name)"
TOOLCHAIN_SELECTION="$(json_value official_toolchain.selection)"
TOOLCHAIN_SOURCE_COMMIT="$(json_value official_toolchain.source_repository_commit)"
TOOLCHAIN_LLVM_COMMIT="$(json_value official_toolchain.llvm_commit)"
TOOLCHAIN_ASSET_SHA256="$(json_value official_toolchain.asset_sha256)"
TOOLCHAIN_CLANG_SHA256="$(json_value official_toolchain.clang_sha256)"
TOOLCHAIN_LLD_SHA256="$(json_value official_toolchain.lld_sha256)"
TOOLCHAIN_CLANG_VERSION="$(json_value official_toolchain.clang_version)"
TOOLCHAIN_LLD_VERSION="$(json_value official_toolchain.lld_version)"
KERNEL_PATCHES_COMMIT="$(json_value dependencies.kernel_patches)"
ANYKERNEL_COMMIT="$(json_value dependencies.anykernel3)"
KSUN_COMMIT="$(json_value dependencies.kernelsu_next)"
KSUN_BASE_COMMIT="$(json_value dependencies.kernelsu_base)"
SUSFS_COMMIT="$(json_value dependencies.susfs)"
BBG_COMMIT="$(json_value dependencies.baseband_guard)"
DROIDSPACES_COMMIT="$(json_value dependencies.droidspaces)"
WILD_FEATURE_REFERENCE_COMMIT="$(json_value wild_feature_reference_commit)"
WILD_UPDATES_THROUGH_COMMIT="$(json_value wild_updates_through_commit)"
PREFETCH_PATCH_REL="$(json_value build_profile.performance_patches.0.path)"
PREFETCH_PATCH_SHA256="$(json_value build_profile.performance_patches.0.sha256)"
PREFETCH_PATCH_MODE="$(json_value build_profile.performance_patches.0.application_mode)"
ALIGN_PATCH_REL="$(json_value build_profile.performance_patches.1.path)"
ALIGN_PATCH_SHA256="$(json_value build_profile.performance_patches.1.sha256)"
ALIGN_PATCH_MODE="$(json_value build_profile.performance_patches.1.application_mode)"
REPO_LAUNCHER_COMMIT="$(json_value repo_launcher.commit)"
REPO_LAUNCHER_SHA256="$(json_value repo_launcher.sha256)"
KSUN_VERSION="$(json_value kernelsu_identity.version)"
KSUN_TAG="$(json_value kernelsu_identity.tag)"
KSUN_TAG_OBJECT="$(json_value kernelsu_identity.tag_object)"
KSUN_TAG_COMMIT="$(json_value kernelsu_identity.tag_commit)"
KSUN_OFFICIAL_REPOSITORY="$(json_value kernelsu_official_sync.repository)"
KSUN_OFFICIAL_BRANCH="$(json_value kernelsu_official_sync.branch)"
KSUN_OFFICIAL_SYNC_COMMIT="$(json_value kernelsu_official_sync.commit)"
KSUN_VERSION_OFFSET="$(json_value kernelsu_official_sync.version_offset)"
KSUN_MANAGER_WORKFLOW="$(json_value kernelsu_official_sync.manager_workflow)"
KSUN_MANAGER_RUN_ID="$(json_value kernelsu_official_sync.manager_run_id)"
KSUN_MANAGER_URL="$(json_value kernelsu_official_sync.manager_url)"
NOMOUNT_REPOSITORY="$(json_value_from_file "$NOMOUNT_CONTRACT" repository)"
NOMOUNT_SOURCE_REF="$(json_value_from_file "$NOMOUNT_CONTRACT" source_ref)"
NOMOUNT_COMMIT="$(json_value_from_file "$NOMOUNT_CONTRACT" commit)"
NOMOUNT_KERNEL_SOURCE_TREE="$(json_value_from_file "$NOMOUNT_CONTRACT" kernel_source_tree)"
NOMOUNT_MODULE_ASSET_URL="$(json_value_from_file "$NOMOUNT_CONTRACT" module_asset_url)"
NOMOUNT_MODULE_ASSET_SHA256="$(json_value_from_file "$NOMOUNT_CONTRACT" module_asset_sha256)"

[[ "$SOURCE_MODE" == "pinned-live-lts-head" \
   && "$SOURCE_BRANCH_REF" == "refs/heads/android15-6.6-lts" \
   && "$SELECTED_HEAD_COMMIT" =~ ^[0-9a-f]{40}$ \
   && "$BUILD_IDENTITY_SOURCE_SHORT" == "${SELECTED_HEAD_COMMIT:0:7}" ]] || {
  echo "ERROR: pinned live Android15 LTS head identity changed" >&2
  exit 1
}
[[ "$PATCHLEVEL_BASELINE_TAG" == "android15-6.6.142_r00" \
   && "$PATCHLEVEL_BASELINE_TAG_REF" == "refs/tags/android15-6.6.142_r00" \
   && "$PATCHLEVEL_BASELINE_TAG_OBJECT" == "28753897204dc59c4c79f00e7dfc3f3d5e2068d6" \
   && "$PATCHLEVEL_BASELINE_PEELED_COMMIT" == "1782065b5f3dad41d3785247e50820553c3473e6" ]] || {
  echo "ERROR: Android15 6.6.142 patchlevel baseline identity changed" >&2
  exit 1
}
[[ "$KERNEL_VERSION" =~ ^6\.6\.[0-9]+$ && "$KERNEL_SUBLEVEL" =~ ^[0-9]+$ \
   && "$KERNEL_VERSION" == "6.6.${KERNEL_SUBLEVEL}" && "$KERNEL_SUBLEVEL" -ge 142 \
   && "$KMI_GENERATION" == "8" && "$PAGE_SIZE_KIB" == "4" \
   && "$MANIFEST_BRANCH" == "common-android15-6.6-lts" \
   && "$MANIFEST_HEAD" == "a669ea9178b4538fd7e701fee316c6531e5d6804" \
   && "$(json_value resolved_manifest.path)" == ".github/config/manifests/android15-${KERNEL_VERSION}-lts-head.xml" \
   && "$(json_value resolved_manifest.sha256)" =~ ^[0-9a-f]{64}$ \
   && "$(json_value resolved_manifest.project_count)" == "33" ]] || {
  echo "ERROR: pinned Android15 LTS version/KMI/manifest boundary changed" >&2
  exit 1
}
[[ "$KSUN_OFFICIAL_REPOSITORY" == "https://github.com/KernelSU-Next/KernelSU-Next.git" \
   && "$KSUN_OFFICIAL_BRANCH" == "dev" \
   && "$KSUN_OFFICIAL_SYNC_COMMIT" == "$KSUN_BASE_COMMIT" \
   && "$KSUN_VERSION_OFFSET" == "30000" \
   && "$KSUN_MANAGER_WORKFLOW" == "build-manager-ci.yml" \
   && "$KSUN_MANAGER_RUN_ID" =~ ^[0-9]+$ \
   && "$KSUN_MANAGER_URL" == "https://github.com/KernelSU-Next/KernelSU-Next/actions/runs/${KSUN_MANAGER_RUN_ID}" ]] || {
  echo "ERROR: pinned KernelSU official-sync/manager metadata changed" >&2
  exit 1
}
[[ "$LTO_MODE" == "full" ]] || { echo "ERROR: exact ZyC Clang Full LTO mode must be full" >&2; exit 1; }
[[ "$COMPONENT_PIN_POLICY" == "frozen-immutable-pins" ]] || { echo "ERROR: toolchain comparison must retain immutable component pins" >&2; exit 1; }
verify_component_freshness pre_build

require_disk_backed "$HOST_HOME"
require_disk_backed "$REPO_ROOT"
[[ -d "$OUTPUT_DIR" && ! -L "$OUTPUT_DIR" ]] || { echo "ERROR: unsafe output directory" >&2; exit 1; }
require_disk_backed "$OUTPUT_DIR"
[[ ! -L "$LOCK_DIR" && ! -L "$LOCK_FILE" && ! -L "$BAZEL_CACHE" ]] || { echo "ERROR: symlinked lock/cache path rejected" >&2; exit 1; }
install -d -m 700 "$LOCK_DIR" "$BAZEL_CACHE"
[[ -d "$LOCK_DIR" && -O "$LOCK_DIR" && -d "$BAZEL_CACHE" && -O "$BAZEL_CACHE" ]] || { echo "ERROR: lock/cache ownership check failed" >&2; exit 1; }
if [[ -e "$LOCK_FILE" && ( ! -f "$LOCK_FILE" || ! -O "$LOCK_FILE" ) ]]; then
  echo "ERROR: unsafe existing lock file rejected" >&2
  exit 1
fi
require_disk_backed "$LOCK_DIR"
require_disk_backed "$BAZEL_CACHE"

df -hT "$HOST_HOME" "$REPO_ROOT" "$BAZEL_CACHE"
require_free_space "$HOST_HOME" 125829120
require_free_space "$REPO_ROOT" 125829120
require_free_space "$BAZEL_CACHE" 125829120

exec 9>> "$LOCK_FILE"
flock -n 9 || { echo "ERROR: Generic Android GKI 6.6 build lock is already held" >&2; exit 1; }

[[ ! -e "$BUILD_ROOT" && ! -L "$BUILD_ROOT" ]] || { echo "ERROR: unowned build root already exists: $BUILD_ROOT" >&2; exit 1; }
mkdir -m 700 "$BUILD_ROOT"
BUILD_OWNED=1
trap cleanup EXIT
mkdir -p "$KERNEL_DIR" "$BUILD_ROOT/tmp" "$BUILD_ROOT/bin"
require_disk_backed "$BUILD_ROOT"
export TMPDIR="$BUILD_ROOT/tmp"

rm -f -- "$OUTPUT_ZIP" "$OUTPUT_PROVENANCE" "$OUTPUT_CONFIG" "$OUTPUT_MANIFEST" "$CACHE_CORRECTNESS_OUTPUT" "$RUNTIME_VALIDATION_TEMPLATE" "$PSTORE_AUDIT_TEMPLATE" "$BBG_SOURCE_CONTRACT" "$BBG_RUNTIME_TEMPLATE"
[[ -f "$CACHE_CORRECTNESS_TOOL" && ! -L "$CACHE_CORRECTNESS_TOOL" ]]
[[ -f "$RUNTIME_VALIDATION_TOOL" && ! -L "$RUNTIME_VALIDATION_TOOL" ]]
[[ -f "$PSTORE_AUDIT_TOOL" && ! -L "$PSTORE_AUDIT_TOOL" ]]
[[ -f "$BBG_CONTRACT_TOOL" && ! -L "$BBG_CONTRACT_TOOL" ]]
[[ -f "$REPO_ROOT/tools/verify_manifest_source.py" && ! -L "$REPO_ROOT/tools/verify_manifest_source.py" ]]

REPO_LAUNCHER="$BUILD_ROOT/bin/repo"
timeout 90s curl --fail --silent --show-error --location --retry 3 --retry-delay 3 \
  "https://gerrit.googlesource.com/git-repo/+/${REPO_LAUNCHER_COMMIT}/repo?format=TEXT" | base64 --decode > "$REPO_LAUNCHER"
chmod 700 "$REPO_LAUNCHER"
[[ "$(sha256sum "$REPO_LAUNCHER" | awk '{print $1}')" == "$REPO_LAUNCHER_SHA256" ]] || { echo "ERROR: repo launcher hash mismatch" >&2; exit 1; }
export PATH="$BUILD_ROOT/bin:$PATH"
require_command repo
repo version | grep -q 'repo launcher version 2.54'

cd "$KERNEL_DIR"
timeout 3m repo init \
  -u https://android.googlesource.com/kernel/manifest \
  -b "$MANIFEST_BRANCH" \
  --repo-url=https://gerrit.googlesource.com/git-repo \
  --repo-rev="$REPO_LAUNCHER_COMMIT" \
  --depth=1 --no-clone-bundle --config-name < /dev/null
if [[ -d "$KERNEL_CACHE/.repo" && -f "$KERNEL_CACHE/.repo/manifests/default.xml" ]]; then
  echo "CACHE_SEED: seeding kernel tree from persistent cache $KERNEL_CACHE"
  rsync -a --delete "$KERNEL_CACHE/" "$KERNEL_DIR/"
fi
# Cache seeding may carry the prior target's manifest; restore this candidate's
# immutable manifest after the copy and before any checkout verification or sync.
python3 "$REPO_ROOT/tools/verify_manifest_source.py" \
  "$PINNED_MANIFEST" "$KERNEL_DIR" "$(json_value resolved_manifest.project_count)" --safety-only
install_pinned_manifest
if verify_resolved_manifest; then
  echo "SYNC_SKIPPED: all $(json_value resolved_manifest.project_count) pinned projects already at manifest revisions"
else
  echo "SYNC_REQUIRED: tree differs from pinned manifest; running repo sync"
  timeout 50m repo sync --fail-fast --force-sync --no-clone-bundle --no-tags -j8 < /dev/null
  verify_resolved_manifest
fi
[[ "$(git -C "$COMMON_DIR" rev-parse HEAD)" == "$SELECTED_HEAD_COMMIT" ]] || {
  echo "ERROR: synced kernel/common does not equal the selected live LTS head" >&2
  exit 1
}

grep -q '^VERSION = 6$' "$COMMON_DIR/Makefile"
grep -q '^PATCHLEVEL = 6$' "$COMMON_DIR/Makefile"
grep -q "^SUBLEVEL = ${KERNEL_SUBLEVEL}$" "$COMMON_DIR/Makefile"
python3 "$REPO_ROOT/tools/gki_6_6_contract.py" verify-source "$TARGET_CONFIG" "$COMMON_DIR" >/dev/null

prepare_frozen_zyc_toolchain

clone_exact https://github.com/WildKernels/kernel_patches.git "$KERNEL_PATCHES_COMMIT" "$BUILD_ROOT/kernel_patches"
clone_exact https://github.com/WildKernels/AnyKernel3.git "$ANYKERNEL_COMMIT" "$ANYKERNEL_DIR"
clone_kernelsu_exact "$KERNEL_DIR/KernelSU-Next"
derive_kernelsu_official_sync "$KERNEL_DIR/KernelSU-Next"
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
python3 "$BBG_CONTRACT_TOOL" verify-source \
  "$KERNEL_DIR/Baseband-guard" "$BBG_COMMIT" "$BBG_SOURCE_CONTRACT"
DROIDSPACES_DIR="$BUILD_ROOT/Droidspaces-OSS"
clone_exact https://github.com/ravindu644/Droidspaces-OSS.git "$DROIDSPACES_COMMIT" "$DROIDSPACES_DIR"
python3 "$REPO_ROOT/tools/gki_6_6_contract.py" verify-pinned "$TARGET_CONFIG" "$DROIDSPACES_DIR"
clone_exact https://github.com/WildKernels/GKI_KernelSU_SUSFS.git "$WILD_FEATURE_REFERENCE_COMMIT" "$BUILD_ROOT/WildKernels-reference"

# KernelSU-Next integration, matching the live Wild action without a moving setup script.
python3 - "$KERNEL_DIR/KernelSU-Next/kernel/Kbuild" "$KSUN_DERIVED_VERSION" "$KSUN_TAG" "$KSUN_VERSION_OFFSET" <<'PY'
import pathlib, sys
path = pathlib.Path(sys.argv[1])
version = int(sys.argv[2])
tag = sys.argv[3]
version_offset = int(sys.argv[4])
text = path.read_text()
start_marker = "# Check if this is a git repository\n"
end_marker = "# Calculate version if git version is available\n"
if text.count(start_marker) != 1 or text.count(end_marker) != 1:
    raise SystemExit("KernelSU identity block is not uniquely patchable")
start = text.index(start_marker)
end = text.index(end_marker)
git_count = version - version_offset
replacement = (
    "# Pinned identity: no live fetch, branch, or tag lookup.\n"
    f"KSU_GIT_VERSION := {git_count}\n"
    f"KSU_GIT_TAG := {tag}\n"
    "KSU_GIT_VERSION_VALID := 1\n\n"
)
path.write_text(text[:start] + replacement + text[end:])
PY
grep -q "^KSU_GIT_VERSION := $((KSUN_DERIVED_VERSION - KSUN_VERSION_OFFSET))$" "$KERNEL_DIR/KernelSU-Next/kernel/Kbuild"
grep -q "^KSU_GIT_TAG := ${KSUN_TAG}$" "$KERNEL_DIR/KernelSU-Next/kernel/Kbuild"
if grep -q 'fetch --unshallow' "$KERNEL_DIR/KernelSU-Next/kernel/Kbuild"; then
  echo "ERROR: KernelSU live unshallow fetch remains enabled" >&2
  exit 1
fi
# KernelSU version and tag are derived only from the pinned JSON identity above.
ln -sfn "$(realpath --relative-to="$COMMON_DIR/drivers" "$KERNEL_DIR/KernelSU-Next/kernel")" "$COMMON_DIR/drivers/kernelsu"
ksu_make_line="obj-\$(CONFIG_KSU) += kernelsu/"
grep -Fq "$ksu_make_line" "$COMMON_DIR/drivers/Makefile" || printf '\n%s\n' "$ksu_make_line" >> "$COMMON_DIR/drivers/Makefile"
grep -q 'source "drivers/kernelsu/Kconfig"' "$COMMON_DIR/drivers/Kconfig" || sed -i '/endmenu/i source "drivers/kernelsu/Kconfig"' "$COMMON_DIR/drivers/Kconfig"
apply_patch_exact "$KERNEL_DIR/KernelSU-Next" "$REPO_ROOT/.github/actions/kernelsu/patches/static.patch"
set_config CONFIG_KSU y

# SUSFS integration and pershoot coexistence patches.
python3 "$REPO_ROOT/tools/susfs_patch_contract.py" apply "$REPO_ROOT" "$BUILD_ROOT/susfs4ksu"
cp "$BUILD_ROOT/susfs4ksu/kernel_patches/fs/"* "$COMMON_DIR/fs/"
cp "$BUILD_ROOT/susfs4ksu/kernel_patches/include/linux/"* "$COMMON_DIR/include/linux/"
cp "$BUILD_ROOT/susfs4ksu/kernel_patches/50_add_susfs_in_gki-android15-6.6.patch" "$COMMON_DIR/"
apply_patch_exact "$COMMON_DIR" "$COMMON_DIR/50_add_susfs_in_gki-android15-6.6.patch"
python3 "$REPO_ROOT/tools/selinux_hide_compat.py" \
  "$KERNEL_DIR/KernelSU-Next/kernel/feature/selinux_hide.c"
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

# NoMount uses the exact dev snapshot kernel/src tree bound to the upstream validation prerequisite.
setup_nomount

# Baseband Guard integration pinned to an exact source commit.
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
grep -q 'baseband_guard' "$COMMON_DIR/security/Kconfig"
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
set_config CONFIG_TCP_CONG_BBR3 y
disable_config CONFIG_DEFAULT_BBR
set_config CONFIG_DEFAULT_BBR3 y
set_config CONFIG_DEFAULT_TCP_CONG '"bbr3"'

# DroidSpaces KMI-generation 6/7/8 compatibility path.
DROIDSPACES_KMI_PATCH="$DROIDSPACES_DIR/$(json_value droidspaces_contract.kmi_patch.path)"
apply_patch_exact "$COMMON_DIR" "$DROIDSPACES_KMI_PATCH"
DROIDSPACES_REQUESTS="$(python3 "$REPO_ROOT/tools/gki_6_6_contract.py" requests "$TARGET_CONFIG")"
while IFS=$'\t' read -r group symbol value; do
  [[ -n "$group" && -n "$symbol" && "$value" == y ]] || { echo "ERROR: malformed DroidSpaces config request" >&2; exit 1; }
  set_config "$symbol" "$value"
done <<<"$DROIDSPACES_REQUESTS"
for cfg in CONFIG_BINFMT_MISC CONFIG_BINFMT_SCRIPT CONFIG_BINFMT_ELF; do set_config "$cfg" y; done

# NTSync and Unicode paths from the pinned Wild kernel-patches snapshot.
apply_patch_exact "$COMMON_DIR" "$BUILD_ROOT/kernel_patches/common/ntsync/ntsync_compat_android15-6.6.patch"
apply_patch_exact "$COMMON_DIR" "$BUILD_ROOT/kernel_patches/common/ntsync/ntsync_base.patch"
set_config CONFIG_NTSYNC y
apply_patch_exact "$COMMON_DIR" "$BUILD_ROOT/kernel_patches/common/unicode_bypass_fix_6.1+.patch"

# Explicit two-patch ARM64 performance experiment carried over from the accepted 5.10 build.
PREFETCH_PATCH="$BUILD_ROOT/kernel_patches/$PREFETCH_PATCH_REL"
ALIGN_PATCH="$BUILD_ROOT/kernel_patches/$ALIGN_PATCH_REL"
printf '%s  %s\n' "$PREFETCH_PATCH_SHA256" "$PREFETCH_PATCH" |
  sha256sum --check --status || { echo "ERROR: performance patch identity mismatch: $PREFETCH_PATCH_REL" >&2; exit 1; }
printf '%s  %s\n' "$ALIGN_PATCH_SHA256" "$ALIGN_PATCH" |
  sha256sum --check --status || { echo "ERROR: performance patch identity mismatch: $ALIGN_PATCH_REL" >&2; exit 1; }
apply_patch_exact "$COMMON_DIR" "$PREFETCH_PATCH"
apply_clear_page_alignment_port "$COMMON_DIR" "$ALIGN_PATCH"
grep -Fq 'prfm    pldl1strm, [src, #(1*L1_CACHE_BYTES)]' "$COMMON_DIR/arch/arm64/lib/copy_template.S"
grep -Fq 'prfm    pldl1strm, [src, #(4*L1_CACHE_BYTES)]' "$COMMON_DIR/arch/arm64/lib/copy_template.S"
grep -Fq '.p2align 4' "$COMMON_DIR/arch/arm64/lib/clear_page.S"

# Wild miscellaneous and BTF configs.
for cfg in CONFIG_OVERLAY_FS CONFIG_TMPFS_XATTR CONFIG_TMPFS_POSIX_ACL CONFIG_KALLSYMS CONFIG_KALLSYMS_ALL CONFIG_BPF_EVENTS CONFIG_KPROBE_EVENTS CONFIG_UPROBES CONFIG_UPROBE_EVENTS CONFIG_FUSE_FS CONFIG_FUSE_BPF CONFIG_DEBUG_INFO_BTF; do set_config "$cfg" y; done
set_config CONFIG_BPF_SYSCALL y

# Bazel protected-export handling from live WildKernels. ABI compare bypass remains disabled.
rm -f "$COMMON_DIR"/android/abi_gki_protected_exports_*
if compgen -G "$COMMON_DIR/android/abi_gki_protected_exports_*" >/dev/null; then
  echo "Error: protected export files remain after removal" >&2
  exit 1
fi
if grep -q '"protected_exports_list"[[:space:]]*:[[:space:]]*"android/abi_gki_protected_exports_aarch64"' "$COMMON_DIR/BUILD.bazel"; then
  perl -pi -e 's/^\s*"protected_exports_list"\s*:\s*"android\/abi_gki_protected_exports_aarch64",\s*$//;' "$COMMON_DIR/BUILD.bazel"
fi
if grep -q '"protected_exports_list"[[:space:]]*:[[:space:]]*"android/abi_gki_protected_exports_aarch64"' "$COMMON_DIR/BUILD.bazel"; then
  echo "Error: protected_exports_list reference remains in BUILD.bazel" >&2
  exit 1
fi
sed -i 's/^\([[:blank:]]*protected_modules = \)\[.*\]$/\1[]/' "$COMMON_DIR/modules.bzl"
if ! grep -q '^[[:blank:]]*protected_modules = \[\]$' "$COMMON_DIR/modules.bzl"; then
  echo "Error: protected_modules was not set to [] in modules.bzl" >&2
  exit 1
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
grep -q '^POST_DEFCONFIG_CMDS=true$' "$GKI_BUILD_CONFIG"

SOURCE_DATE_EPOCH="$SELECTED_SOURCE_DATE_EPOCH"
FIXED_GIT_DATE="$(date -u -d "@${SOURCE_DATE_EPOCH}" '+%Y-%m-%dT%H:%M:%SZ')"
[[ "$SOURCE_DATE_EPOCH" =~ ^[1-9][0-9]+$ && "$FIXED_GIT_DATE" == "$SELECTED_SOURCE_DATE_ISO8601" ]] || {
  echo "ERROR: selected source timestamp contract is inconsistent" >&2
  exit 1
}
export SOURCE_DATE_EPOCH
export GIT_AUTHOR_DATE="$FIXED_GIT_DATE"
export GIT_COMMITTER_DATE="$FIXED_GIT_DATE"
export KBUILD_BUILD_TIMESTAMP="$(date -u -d "@${SOURCE_DATE_EPOCH}" '+%a %b %e %T UTC %Y')"
prepare_run_signing_key
git -C "$COMMON_DIR" add -A
git -C "$COMMON_DIR" -c user.name='GKI Builder' -c user.email='gki@localhost' commit -m 'Wild: GKI 6.6 exact GKI candidate'

cd "$KERNEL_DIR"
tools/bazel build --config=fast --config=stamp --lto="$LTO_MODE" --disk_cache="$BAZEL_CACHE" //common:kernel_aarch64/Image
NORMAL_SOURCE="$KERNEL_DIR/bazel-bin/common/kernel_aarch64/Image"
[[ -s "$NORMAL_SOURCE" ]] || { echo "ERROR: normal Bazel Image missing" >&2; exit 1; }
find "$ANYKERNEL_DIR" -maxdepth 1 -type f -name 'Image*' -delete
cp "$NORMAL_SOURCE" "$ANYKERNEL_DIR/Image"

rm -rf "$ANYKERNEL_DIR/.git" "$ANYKERNEL_DIR/.github"

extract_and_verify_config "$ANYKERNEL_DIR/Image"
python3 "$NOMOUNT_CONTRACT_TOOL" verify-source \
  "$NOMOUNT_CONTRACT" "$NOMOUNT_DIR" "$COMMON_DIR"

NORMAL_IMAGE_SHA256="$(sha256sum "$ANYKERNEL_DIR/Image" | awk '{print $1}')"
CONFIG_SHA256="$(python3 - "$OUTPUT_CONFIG" <<'PY'
import json, sys
print(json.load(open(sys.argv[1], encoding="utf-8"))["config_sha256"])
PY
)"
verify_component_freshness post_compile
KERNEL_RELEASE_OBSERVED="$(json_value_from_file "$OUTPUT_CONFIG" kernel_release)"
[[ "$KERNEL_RELEASE_OBSERVED" == "$KERNEL_RELEASE" ]] || { echo "ERROR: embedded kernel release identity mismatch" >&2; exit 1; }
KERNEL_BANNER="$(json_value_from_file "$OUTPUT_CONFIG" kernel_banner)"
[[ "$EXPECTED_CONFIG_SHA256" =~ ^[0-9a-f]{64}$ && "$OBSERVED_NORMAL_IMAGE_SHA256" =~ ^[0-9a-f]{64}$ && -n "$CONFIG_CALIBRATION_SOURCE" ]] || {
  echo "ERROR: invalid official-toolchain candidate calibration contract" >&2
  exit 1
}
ZERO_SHA256="0000000000000000000000000000000000000000000000000000000000000000"
verify_component_freshness pre_package
reject_git_credentials
if [[ "$EXPECTED_CONFIG_SHA256" == "$ZERO_SHA256" ]]; then
  [[ -n "${GKI_CALIBRATION_RESULT_FILE:-}" && "${GKI_REFRESH_PLAN_SHA256:-}" =~ ^[0-9a-f]{64}$ ]] || {
    echo "ERROR: exact ZyC Clang 18 Full LTO calibration required image=$NORMAL_IMAGE_SHA256 config=$CONFIG_SHA256 calibration_source=$CONFIG_CALIBRATION_SOURCE" >&2
    exit 1
  }
  [[ -n "${GKI_REFRESH_PLAN_FILE:-}" && -f "$GKI_REFRESH_PLAN_FILE" && ! -L "$GKI_REFRESH_PLAN_FILE" ]] || { echo "ERROR: read-only calibration plan absent" >&2; exit 1; }
  PLAN_ACTUAL="$(sha256sum "$GKI_REFRESH_PLAN_FILE" | awk '{print $1}')"
  python3 - "$PLAN_ACTUAL" "$GKI_REFRESH_PLAN_SHA256" <<'PY'
import hmac, sys
raise SystemExit(0 if hmac.compare_digest(sys.argv[1], sys.argv[2]) else 1)
PY
  export NORMAL_IMAGE_SHA256 CONFIG_SHA256 GKI_CALIBRATION_RESULT_FILE GKI_REFRESH_PLAN_SHA256
  export KSUN_VERSION KSUN_TAG KSUN_TAG_OBJECT KSUN_TAG_COMMIT TOOLCHAIN_NAME TOOLCHAIN_SOURCE_COMMIT
  export TARGET_CONFIG NOMOUNT_CONTRACT SOURCE_MODE SOURCE_BRANCH_REF SELECTED_HEAD_COMMIT MANIFEST_BRANCH MANIFEST_HEAD
  export PATCHLEVEL_BASELINE_TAG PATCHLEVEL_BASELINE_TAG_REF PATCHLEVEL_BASELINE_TAG_OBJECT PATCHLEVEL_BASELINE_PEELED_COMMIT
  export KSUN_COMMIT KSUN_BASE_COMMIT SUSFS_COMMIT KERNEL_PATCHES_COMMIT ANYKERNEL_COMMIT BBG_COMMIT DROIDSPACES_COMMIT
  python3 - "$GKI_REFRESH_PLAN_FILE" "$REPO_ROOT" <<'PY'
import hashlib, json, os, pathlib, subprocess, sys
plan_path = pathlib.Path(sys.argv[1])
plan = json.loads(plan_path.read_text())
config_path = pathlib.Path(os.environ["TARGET_CONFIG"])
config_bytes = config_path.read_bytes()
config = json.loads(config_bytes)
result = {
  "schema_version": 1, "kind": "android15-6.6-calibration",
  "candidate_repository_commit": subprocess.check_output(
      ["git", "-C", sys.argv[2], "rev-parse", "HEAD"], text=True
  ).strip(),
  "base_repository_commit": plan["base_repository_commit"],
  "candidate_config_sha256": hashlib.sha256(config_bytes).hexdigest(),
  "refresh_plan_sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(),
  "forgejo_run_id": int(os.environ["GITHUB_RUN_ID"]), "forgejo_run_attempt": int(os.environ.get("GITHUB_RUN_ATTEMPT", "1")),
  "freshness": {"pre_build": "passed", "post_compile": "passed", "pre_package": "passed"},
  "components": {
    "kernelsu_next": os.environ["KSUN_COMMIT"], "kernelsu_base": os.environ["KSUN_BASE_COMMIT"],
    "susfs": os.environ["SUSFS_COMMIT"], "kernel_patches": os.environ["KERNEL_PATCHES_COMMIT"],
    "anykernel3": os.environ["ANYKERNEL_COMMIT"], "baseband_guard": os.environ["BBG_COMMIT"],
    "droidspaces": os.environ["DROIDSPACES_COMMIT"],
  },
  "selected_source": {
    "source_mode": os.environ["SOURCE_MODE"], "branch_ref": os.environ["SOURCE_BRANCH_REF"],
    "selected_head_commit": os.environ["SELECTED_HEAD_COMMIT"], "kernel_version": config["kernel_version"],
    "source_date_epoch": config["source_date_epoch"],
    "source_date_iso8601": config["source_date_iso8601"],
    "manifest_branch": os.environ["MANIFEST_BRANCH"], "manifest_head": os.environ["MANIFEST_HEAD"],
    "patchlevel_baseline": {
      "tag": os.environ["PATCHLEVEL_BASELINE_TAG"], "tag_ref": os.environ["PATCHLEVEL_BASELINE_TAG_REF"],
      "tag_object": os.environ["PATCHLEVEL_BASELINE_TAG_OBJECT"],
      "peeled_commit": os.environ["PATCHLEVEL_BASELINE_PEELED_COMMIT"],
    },
  },
  "resolved_manifest": config["resolved_manifest"],
  "droidspaces_contract": config["droidspaces_contract"],
  "build_identity": config["build_identity"],
  "nomount": json.load(open(os.environ["NOMOUNT_CONTRACT"], encoding="utf-8")),
  "susfs_patches": json.loads((pathlib.Path(sys.argv[2]) / ".github/config/susfs-patches.json").read_text()),
  "kernelsu": {"version": int(os.environ["KSUN_VERSION"]), "tag": os.environ["KSUN_TAG"], "tag_object": os.environ["KSUN_TAG_OBJECT"], "tag_commit": os.environ["KSUN_TAG_COMMIT"]},
  "toolchain": config["official_toolchain"],
  "hashes": {"normal_image_sha256": os.environ["NORMAL_IMAGE_SHA256"], "normalized_config_sha256": os.environ["CONFIG_SHA256"]},
  "terminal_reason": "calibration-sentinel", "publishable": False,
}
path = pathlib.Path(os.environ["GKI_CALIBRATION_RESULT_FILE"])
path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
PY
  reject_git_credentials
  echo "ERROR: Android15 calibration sentinel" >&2
  exit 86
fi
if [[ "$CONFIG_SHA256" != "$EXPECTED_CONFIG_SHA256" ]]; then
  echo "ERROR: exact ZyC toolchain candidate calibration mismatch image=$NORMAL_IMAGE_SHA256 expected_config=$EXPECTED_CONFIG_SHA256 actual_config=$CONFIG_SHA256 calibration_source=$CONFIG_CALIBRATION_SOURCE" >&2
  exit 1
fi
export OUTPUT_ZIP SOURCE_DATE_EPOCH
python3 "$REPO_ROOT/tools/gki_archive_provenance.py" \
  --family android15 --workspace "$REPO_ROOT" --image "$ANYKERNEL_DIR/Image" \
  --output "$ANYKERNEL_DIR/gki-provenance.json"
python3 - "$ANYKERNEL_DIR" <<'PY'
import binascii, os, pathlib, struct, time, zlib

ZIP_METHOD_DEFLATED = 8
ZIP_COMPRESSION_LEVEL = 9
UTF8_FLAG = 0x0800
VERSION_NEEDED = 20
VERSION_MADE_BY_UNIX = 0x0314
root = pathlib.Path(os.sys.argv[1]).resolve()
out = pathlib.Path(os.environ["OUTPUT_ZIP"])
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

PACKAGE_SHA256="$(sha256sum "$OUTPUT_ZIP" | awk '{print $1}')"
PACKAGE_SIZE="$(python3 -c 'import os,sys; print(os.path.getsize(sys.argv[1]))' "$OUTPUT_ZIP")"
PINNED_MANIFEST_SHA256="$(sha256sum "$PINNED_MANIFEST" | awk '{print $1}')"
RESOLVED_MANIFEST_SHA256="$(sha256sum "$OUTPUT_MANIFEST" | awk '{print $1}')"
BAZEL_VERSION="$(cd "$KERNEL_DIR" && tools/bazel version 2>&1)"
REFRESH_PLAN_SHA256="$(sha256sum "$REPO_ROOT/reproducibility/android15-6.6-component-refresh.json" | awk '{print $1}')"
REFRESH_APPROVAL_SHA256="$(sha256sum "$REPO_ROOT/reproducibility/android15-6.6-component-refresh-approval.json" | awk '{print $1}')"
CALIBRATION_EVIDENCE_SHA256="$(python3 - "$REPO_ROOT/reproducibility/android15-6.6-component-refresh-approval.json" <<'PY'
import json, sys
print(json.load(open(sys.argv[1])).get("calibration_sha256") or "baseline-not-yet-calibrated")
PY
)"

export OUTPUT_PROVENANCE OUTPUT_CONFIG REPOSITORY_COMMIT SOURCE_MODE SOURCE_BRANCH_REF SELECTED_HEAD_COMMIT SELECTED_SOURCE_DATE_EPOCH SELECTED_SOURCE_DATE_ISO8601 MANIFEST_BRANCH MANIFEST_HEAD KERNEL_VERSION
export PATCHLEVEL_BASELINE_TAG PATCHLEVEL_BASELINE_TAG_REF PATCHLEVEL_BASELINE_TAG_OBJECT PATCHLEVEL_BASELINE_PEELED_COMMIT
export WILD_FEATURE_REFERENCE_COMMIT WILD_UPDATES_THROUGH_COMMIT KERNEL_PATCHES_COMMIT ANYKERNEL_COMMIT KSUN_COMMIT KSUN_BASE_COMMIT SUSFS_COMMIT SUSFS_VERSION BBG_COMMIT DROIDSPACES_COMMIT
export KSUN_TAG_OBJECT KSUN_TAG_COMMIT KSUN_DERIVED_VERSION KSUN_OFFICIAL_REPOSITORY KSUN_OFFICIAL_BRANCH KSUN_OFFICIAL_SYNC_COMMIT
export KSUN_VERSION_OFFSET KSUN_MANAGER_WORKFLOW KSUN_MANAGER_RUN_ID KSUN_MANAGER_URL
export PREFETCH_PATCH_REL PREFETCH_PATCH_SHA256 PREFETCH_PATCH_MODE ALIGN_PATCH_REL ALIGN_PATCH_SHA256 ALIGN_PATCH_MODE
export NORMAL_IMAGE_SHA256 CONFIG_SHA256 KERNEL_BANNER PACKAGE_SHA256 PACKAGE_SIZE
export EXPECTED_CONFIG_SHA256 OBSERVED_NORMAL_IMAGE_SHA256 CONFIG_CALIBRATION_SOURCE LTO_MODE
export TOOLCHAIN_NAME TOOLCHAIN_SELECTION TOOLCHAIN_SOURCE_COMMIT TOOLCHAIN_LLVM_COMMIT TOOLCHAIN_ASSET_SHA256 TOOLCHAIN_CLANG_SHA256 TOOLCHAIN_LLD_SHA256 TOOLCHAIN_CLANG_VERSION TOOLCHAIN_LLD_VERSION
export PINNED_MANIFEST_SHA256 RESOLVED_MANIFEST_SHA256 REPO_LAUNCHER_COMMIT REPO_LAUNCHER_SHA256 BAZEL_VERSION KSUN_VERSION KSUN_TAG
export REFRESH_PLAN_SHA256 REFRESH_APPROVAL_SHA256 CALIBRATION_EVIDENCE_SHA256
NORMAL_IMAGE_SIZE="$(stat -c %s "$ANYKERNEL_DIR/Image")"
export NORMAL_IMAGE_SIZE
python3 - <<'PY'
import json, os, pathlib, zipfile
out = pathlib.Path(os.environ["OUTPUT_PROVENANCE"])
compiled_inventory = json.load(open(os.environ["OUTPUT_CONFIG"], encoding="utf-8"))
with zipfile.ZipFile(os.environ["OUTPUT_ZIP"]) as z:
    inventory = z.namelist()
data = {
    "artifact_status": "experimental-zyc-toolchain-candidate",
    "runtime_validated": False,
    "target": "generic-android-gki-6.6",
    "repository_commit": os.environ["REPOSITORY_COMMIT"],
    "compiler_identity": compiled_inventory["compiler_identity"],
    "feature_audit": compiled_inventory["feature_audit"],
    "susfs_compiled_identity": compiled_inventory["susfs_compiled_identity"],
    "selected_linker": {
        "evidence": "pinned build-tool provenance",
        "version": os.environ["TOOLCHAIN_LLD_VERSION"],
    },
    "nomount": compiled_inventory["nomount_identity"],
    "build_identity": compiled_inventory["build_identity"],
    "droidspaces_contract": compiled_inventory["droidspaces_contract"],
    "observed_compiled_config": compiled_inventory["observed_compiled_config"],
    "observed_source_capabilities": compiled_inventory["observed_source_capabilities"],
    "droidspaces_candidate_policy": {
        "network_and_container_status": "source-and-build-verified candidate",
        "abi_runtime_compatibility_validated": False,
        "promotion_requires": "device boot/vendor-module and droidspaces-check validation",
        "device_runtime_validated": False,
    },
    "refresh_review": {
        "refresh_plan_sha256": os.environ["REFRESH_PLAN_SHA256"],
        "refresh_approval_sha256": os.environ["REFRESH_APPROVAL_SHA256"],
        "calibration_sha256": os.environ["CALIBRATION_EVIDENCE_SHA256"],
    },
    "source": {
        "mode": os.environ["SOURCE_MODE"],
        "branch_ref": os.environ["SOURCE_BRANCH_REF"],
        "selected_head_commit": os.environ["SELECTED_HEAD_COMMIT"],
        "source_date_epoch": int(os.environ["SELECTED_SOURCE_DATE_EPOCH"]),
        "source_date_iso8601": os.environ["SELECTED_SOURCE_DATE_ISO8601"],
        "kernel_version": os.environ["KERNEL_VERSION"],
        "gki_family": "android15-6.6",
        "manifest_branch": os.environ["MANIFEST_BRANCH"],
        "manifest_head": os.environ["MANIFEST_HEAD"],
        "kmi_generation": 8,
        "page_size_kib": 4,
        "patchlevel_baseline": {
            "tag": os.environ["PATCHLEVEL_BASELINE_TAG"],
            "tag_ref": os.environ["PATCHLEVEL_BASELINE_TAG_REF"],
            "tag_object": os.environ["PATCHLEVEL_BASELINE_TAG_OBJECT"],
            "peeled_commit": os.environ["PATCHLEVEL_BASELINE_PEELED_COMMIT"],
        },
    },
    "resolved_manifest": {
        "pinned_sha256": os.environ["PINNED_MANIFEST_SHA256"],
        "resolved_sha256": os.environ["RESOLVED_MANIFEST_SHA256"],
        "project_count": 33,
    },
    "repo_launcher": {
        "commit": os.environ["REPO_LAUNCHER_COMMIT"],
        "sha256": os.environ["REPO_LAUNCHER_SHA256"],
        "version": "2.54",
    },
    "official_toolchain": {
        "name": os.environ["TOOLCHAIN_NAME"],
        "selection": os.environ["TOOLCHAIN_SELECTION"],
        "source_repository_commit": os.environ["TOOLCHAIN_SOURCE_COMMIT"],
        "llvm_commit": os.environ["TOOLCHAIN_LLVM_COMMIT"],
        "asset_sha256": os.environ["TOOLCHAIN_ASSET_SHA256"],
        "clang_sha256": os.environ["TOOLCHAIN_CLANG_SHA256"],
        "lld_sha256": os.environ["TOOLCHAIN_LLD_SHA256"],
        "clang_version": os.environ["TOOLCHAIN_CLANG_VERSION"],
        "lld_version": os.environ["TOOLCHAIN_LLD_VERSION"],
    },
    "wildkernels_review": {
        "feature_reference_commit": os.environ["WILD_FEATURE_REFERENCE_COMMIT"],
        "reviewed_through_commit": os.environ["WILD_UPDATES_THROUGH_COMMIT"],
        "scope": "Generic Android GKI 6.6 Android 15/6.6 current WildKernels changes reviewed through 0807a4255bfb65e95839444777bd2bd51551e20d (2026-09-06); preserved compiler/Full-LTO, device, cache and single-Image exceptions; refreshed artifact/source postconditions and build/runtime evidence remain pending",
    },
    "dependencies": {
        "kernel_patches": os.environ["KERNEL_PATCHES_COMMIT"],
        "anykernel3": os.environ["ANYKERNEL_COMMIT"],
        "kernelsu_next": os.environ["KSUN_COMMIT"],
        "kernelsu_base": os.environ["KSUN_BASE_COMMIT"],
        "kernelsu_version": int(os.environ["KSUN_DERIVED_VERSION"]),
        "kernelsu_tag": os.environ["KSUN_TAG"],
        "kernelsu_tag_object": os.environ["KSUN_TAG_OBJECT"],
        "kernelsu_tag_commit": os.environ["KSUN_TAG_COMMIT"],
        "kernelsu_official_sync": {
            "repository": os.environ["KSUN_OFFICIAL_REPOSITORY"],
            "branch": os.environ["KSUN_OFFICIAL_BRANCH"],
            "commit": os.environ["KSUN_OFFICIAL_SYNC_COMMIT"],
            "version_offset": int(os.environ["KSUN_VERSION_OFFSET"]),
            "manager_workflow": os.environ["KSUN_MANAGER_WORKFLOW"],
            "manager_run_id": int(os.environ["KSUN_MANAGER_RUN_ID"]),
            "manager_url": os.environ["KSUN_MANAGER_URL"],
        },
        "susfs": os.environ["SUSFS_COMMIT"],
        "susfs_version": compiled_inventory["susfs_compiled_identity"]["version"],
        "baseband_guard": os.environ["BBG_COMMIT"],
        "droidspaces": os.environ["DROIDSPACES_COMMIT"],
        "nomount": compiled_inventory["nomount_identity"],
        "susfs_patches": compiled_inventory["susfs_patches"],
    },
    "build": {
        "system": "Kleaf/Bazel",
        "bazel_version": os.environ["BAZEL_VERSION"],
        "target": "//common:kernel_aarch64/Image",
        "lto_mode": os.environ["LTO_MODE"],
        "build_epoch": int(os.environ["SOURCE_DATE_EPOCH"]),
        "image_payloads": ["Image"],
        "performance_patches": [
            {"path": os.environ["PREFETCH_PATCH_REL"], "sha256": os.environ["PREFETCH_PATCH_SHA256"], "application_mode": os.environ["PREFETCH_PATCH_MODE"]},
            {"path": os.environ["ALIGN_PATCH_REL"], "sha256": os.environ["ALIGN_PATCH_SHA256"], "application_mode": os.environ["ALIGN_PATCH_MODE"]},
        ],
        "device_patch_policy": "generic GKI: no device-specific stubs",
        "abi_compare_bypass": False,
        "zip_method": "deflated",
        "zip_compression_level": 9,
        "zip_permission_policy": "0644 files; 0755 anykernel.sh, update-binary, and tools/*",
        "kernel_banner": os.environ["KERNEL_BANNER"],
    },
    "normal_image_sha256": os.environ["NORMAL_IMAGE_SHA256"],
    "normal_image_size": int(os.environ["NORMAL_IMAGE_SIZE"]),
    "compiled_config_sha256": os.environ["CONFIG_SHA256"],
    "compiled_config_calibration": {
        "actual_normal_image_sha256": os.environ["NORMAL_IMAGE_SHA256"],
        "observed_normal_image_sha256": os.environ["OBSERVED_NORMAL_IMAGE_SHA256"],
        "expected_config_sha256": os.environ["EXPECTED_CONFIG_SHA256"],
        "actual_config_sha256": os.environ["CONFIG_SHA256"],
        "source": os.environ["CONFIG_CALIBRATION_SOURCE"],
    },
    "package_sha256": os.environ["PACKAGE_SHA256"],
    "package_size": int(os.environ["PACKAGE_SIZE"]),
    "package_inventory": inventory,
}
out.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
PY

python3 "$CACHE_CORRECTNESS_TOOL" snapshot \
  "$OUTPUT_CONFIG" "$OUTPUT_PROVENANCE" "$OUTPUT_ZIP" \
  "$CACHE_CORRECTNESS_OUTPUT"
if [[ -n "${GKI_CACHE_REFERENCE_SNAPSHOT:-}" ]]; then
  [[ -f "$GKI_CACHE_REFERENCE_SNAPSHOT" && ! -L "$GKI_CACHE_REFERENCE_SNAPSHOT" ]]
  python3 "$CACHE_CORRECTNESS_TOOL" compare \
    "$GKI_CACHE_REFERENCE_SNAPSHOT" "$CACHE_CORRECTNESS_OUTPUT" \
    --output "${CACHE_CORRECTNESS_OUTPUT%.json}.comparison.json"
fi
python3 "$RUNTIME_VALIDATION_TOOL" template \
  "$OUTPUT_CONFIG" "$OUTPUT_PROVENANCE" "$RUNTIME_VALIDATION_TEMPLATE"
python3 "$PSTORE_AUDIT_TOOL" template \
  "$OUTPUT_CONFIG" "$OUTPUT_PROVENANCE" "$PSTORE_AUDIT_TEMPLATE"
python3 "$BBG_CONTRACT_TOOL" runtime-template \
  "$OUTPUT_CONFIG" "$OUTPUT_PROVENANCE" "$BBG_SOURCE_CONTRACT" \
  "$BBG_RUNTIME_TEMPLATE"

reject_git_credentials
sha256sum "$OUTPUT_ZIP" "$OUTPUT_PROVENANCE" "$OUTPUT_CONFIG" "$OUTPUT_MANIFEST" "$CACHE_CORRECTNESS_OUTPUT" "$RUNTIME_VALIDATION_TEMPLATE" "$PSTORE_AUDIT_TEMPLATE" "$BBG_SOURCE_CONTRACT" "$BBG_RUNTIME_TEMPLATE"
echo "GKI_6_6_CANDIDATE_READY=$OUTPUT_ZIP"
