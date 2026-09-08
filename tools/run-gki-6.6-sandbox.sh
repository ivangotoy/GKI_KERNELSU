#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

WORKSPACE="${GITHUB_WORKSPACE:-$(pwd -P)}"
readonly WORKSPACE
readonly HOST_HOME="${HOME:?HOME must be set}"
readonly HOST_CACHE_ROOT="${XDG_CACHE_HOME:-${HOST_HOME}/.cache}"
readonly SANDBOX_ROOT="${GKI_SANDBOX_ROOT:-${HOST_CACHE_ROOT}/gki/sandbox-6.6-${GITHUB_RUN_ID:-0}-${GITHUB_RUN_ATTEMPT:-1}-$$}"
readonly SANDBOX_KERNEL_CACHE="/home/gki/.cache/gki/kernel-6.6"
readonly ZYC_TOOLCHAIN_CACHE="${GKI_TOOLCHAIN_CACHE_DIR:-${HOST_CACHE_ROOT}/gki/toolchain/zyc-clang-18.0.0git-20240124}"
readonly ZYC_CLANG_SHA256="b5503efa7d5a738eb95af3a60bfd59b580eb1a5324d721f8e064c40d11783697"
readonly ZYC_LLD_SHA256="744f3e46fe02a0ff882d9a69f1b20d67ee2d217df38070f018dd7b7c9d23d0b2"
readonly ZYC_CLANG_VERSION="ZyC clang version 18.0.0git (https://github.com/llvm/llvm-project 3dea0aa8f4607888d0c32cd7a691d8090b1b73c7)"
readonly ZYC_LLD_VERSION="LLD 18.0.0 (compatible with GNU linkers)"
readonly SANDBOX_HOMES="$SANDBOX_ROOT/homes"
readonly SANDBOX_HOME="$SANDBOX_HOMES/gki"
readonly SANDBOX_TMP="$SANDBOX_ROOT/tmp"
readonly BUILD_OUTPUT_DIR="${GKI_BUILD_OUTPUT_DIR:-$SANDBOX_ROOT-output}"
readonly TRUST_ROOT="$SANDBOX_ROOT/trust"
readonly BOUND_PLAN_COPY="$TRUST_ROOT/refresh-plan.json"
readonly SANDBOX_PLAN="/review/refresh-plan.json"
readonly SANDBOX_RESULT="/review/output/calibration.json"
readonly PATCH_REJECTS_ROOT="${GKI_PATCH_REJECTS_ROOT:-}"
readonly SANDBOX_PATCH_REJECTS="/review/patch-rejects"

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

resolve_zyc_tool() {
  local cache="$1" tool="$2" cache_real tool_real
  [[ -d "$cache" && ! -L "$cache" ]] || fail "frozen ZyC toolchain cache is missing or symlinked"
  cache_real="$(realpath -e -- "$cache")" || fail "frozen ZyC toolchain cache is unresolved"
  [[ -f "$tool" ]] || fail "frozen ZyC tool is missing"
  tool_real="$(realpath -e -- "$tool")" || fail "frozen ZyC tool is unresolved"
  case "$tool_real" in
    "$cache_real"/*) ;;
    *) fail "frozen ZyC tool resolves outside cache" ;;
  esac
  printf '%s\n' "$tool_real"
}

disk() {
  local fs source source_real
  fs="$(findmnt -n -o FSTYPE --target "$1")"
  case "$fs" in ext4|xfs) ;; *) fail "non-disk-backed path rejected: $1 ($fs)";; esac
  source="$(findmnt -n -o SOURCE --target "$1")"
  source="${source%%\[*}"
  source_real="$(realpath -e -- "$source" 2>/dev/null)" || fail "unresolved disk source rejected: $1 ($source)"
  case "$source_real" in
    /dev/nvme[0-9]*n[0-9]*p[0-9]*|/dev/sd[a-z][0-9]*|/dev/vd[a-z][0-9]*|/dev/mmcblk[0-9]*p[0-9]*) ;;
    *) fail "unsupported disk source rejected: $1 ($source_real)" ;;
  esac
}

reject_credentials() {
  local output scope status
  for name in GIT_ASKPASS SSH_ASKPASS GIT_CONFIG GIT_CONFIG_GLOBAL GIT_CONFIG_SYSTEM \
              GIT_CONFIG_COUNT CURL_HOME NETRC; do
    [[ -z "${!name:-}" ]] || fail "ambient credential-capable environment rejected: $name"
  done
  # The host-global config is deliberately outside the sandbox HOME. Inspect
  # the repository-local and system scopes that remain effective inside it.
  for scope in --local --system; do
    set +e
    output="$(HOME="$SANDBOX_HOME" XDG_CONFIG_HOME="$SANDBOX_HOME/.config" \
      git -C "$WORKSPACE" config "$scope" --show-origin --get-regexp \
      '(^credential\..*helper$|^http\..*extraheader$|^includeif\.)' </dev/null)"
    status=$?
    set -e
    (( status == 0 || status == 1 )) || fail "unable to inspect Git $scope configuration"
    [[ -z "$output" ]] || { printf '%s\n' "$output" >&2; fail "credential/http.extraheader/includeif rejected"; }
  done
}

for command in bwrap findmnt git install python3 realpath sha256sum; do command -v "$command" >/dev/null || fail "$command is required"; done
[[ "$(git -C "$WORKSPACE" rev-parse --show-toplevel)" == "$WORKSPACE" ]] || fail "workspace is not exact repository root"
[[ -f "$WORKSPACE/build-gki-6.6.sh" && ! -L "$WORKSPACE/build-gki-6.6.sh" ]] || fail "unsafe build entry point"
[[ -d "$WORKSPACE/.git" && ! -L "$WORKSPACE/.git" ]] || fail "unsafe workspace git metadata"
[[ -f "$WORKSPACE/tools/resolve_android15_source_cache.py" && ! -L "$WORKSPACE/tools/resolve_android15_source_cache.py" ]] || fail "unsafe source cache resolver"
KERNEL_CACHE="$(python3 "$WORKSPACE/tools/resolve_android15_source_cache.py")"
readonly KERNEL_CACHE
[[ -d "$KERNEL_CACHE" && ! -L "$KERNEL_CACHE" ]] || fail "unsafe kernel cache"
[[ -d "$KERNEL_CACHE/.repo" && ! -L "$KERNEL_CACHE/.repo" ]] || fail "kernel cache missing .repo"
[[ -d "$ZYC_TOOLCHAIN_CACHE" && ! -L "$ZYC_TOOLCHAIN_CACHE" ]] ||
  fail "frozen ZyC toolchain cache is missing or symlinked"
ZYC_CLANG_TARGET="$(resolve_zyc_tool "$ZYC_TOOLCHAIN_CACHE" "$ZYC_TOOLCHAIN_CACHE/bin/clang")"
ZYC_LLD_TARGET="$(resolve_zyc_tool "$ZYC_TOOLCHAIN_CACHE" "$ZYC_TOOLCHAIN_CACHE/bin/ld.lld")"
readonly ZYC_CLANG_TARGET ZYC_LLD_TARGET
printf '%s  %s\n' "$ZYC_CLANG_SHA256" "$ZYC_CLANG_TARGET" | sha256sum --check --status ||
  fail "frozen ZyC clang cache hash mismatch"
printf '%s  %s\n' "$ZYC_LLD_SHA256" "$ZYC_LLD_TARGET" | sha256sum --check --status ||
  fail "frozen ZyC LLD cache hash mismatch"
[[ "$("$ZYC_TOOLCHAIN_CACHE/bin/clang" --version | sed -n '1p')" == "$ZYC_CLANG_VERSION" ]] ||
  fail "frozen ZyC clang cache version mismatch"
[[ "$("$ZYC_TOOLCHAIN_CACHE/bin/ld.lld" --version | sed -n '1p')" == "$ZYC_LLD_VERSION" ]] ||
  fail "frozen ZyC LLD cache version mismatch"
[[ ! -e "$SANDBOX_ROOT" && ! -L "$SANDBOX_ROOT" ]] || fail "sandbox root already exists"
[[ ! -L "$BUILD_OUTPUT_DIR" ]] || fail "symlinked build output rejected"
install -d -m 700 "$BUILD_OUTPUT_DIR"
[[ -d "$BUILD_OUTPUT_DIR" && -O "$BUILD_OUTPUT_DIR" ]] || fail "unsafe build output"
disk "$WORKSPACE"; disk "$(dirname "$SANDBOX_ROOT")"; disk "$BUILD_OUTPUT_DIR"
disk "$KERNEL_CACHE"
disk "$ZYC_TOOLCHAIN_CACHE"

PATCH_REJECT_ARGS=()
PATCH_REJECT_ENV_ARGS=()
if [[ -n "$PATCH_REJECTS_ROOT" ]]; then
  [[ "$PATCH_REJECTS_ROOT" = /* && ! -L "$PATCH_REJECTS_ROOT" ]] || fail "patch-reject staging path is unsafe"
  case "$PATCH_REJECTS_ROOT/" in
    "$SANDBOX_ROOT/"*) fail "patch-reject staging cannot be inside the disposable sandbox" ;;
  esac
  install -d -m 700 -- "$PATCH_REJECTS_ROOT"
  [[ -d "$PATCH_REJECTS_ROOT" && -O "$PATCH_REJECTS_ROOT" ]] || fail "patch-reject staging directory is unsafe"
  [[ -z "$(find "$PATCH_REJECTS_ROOT" -mindepth 1 -print -quit)" ]] || fail "patch-reject staging directory is not empty"
  disk "$PATCH_REJECTS_ROOT"
  PATCH_REJECT_ARGS=(--bind "$PATCH_REJECTS_ROOT" "$SANDBOX_PATCH_REJECTS")
  PATCH_REJECT_ENV_ARGS=(--setenv GKI_PATCH_REJECTS_DIR "$SANDBOX_PATCH_REJECTS")
fi
mkdir -- "$SANDBOX_ROOT" || fail "sandbox root already exists or cannot be acquired"
cleanup() { rm -rf -- "$SANDBOX_ROOT"; }
trap cleanup EXIT
install -d -m 700 "$SANDBOX_HOME/Downloads" "$SANDBOX_HOME/.cache" "$SANDBOX_TMP" \
  "$TRUST_ROOT" \
  "$SANDBOX_HOME/gki-kernel-cache-6.6/kernel"
printf 'gki-sandbox-disk-v1\n' > "$TRUST_ROOT/disk-attestation"
chmod 0700 "$SANDBOX_ROOT" "$SANDBOX_HOMES" "$SANDBOX_HOME" "$SANDBOX_TMP" \
  "$TRUST_ROOT"
disk "$SANDBOX_ROOT"; disk "$SANDBOX_TMP"
reject_credentials

BEFORE_TREE="$(git -C "$WORKSPACE" rev-parse 'HEAD^{tree}')"
BEFORE_HEAD="$(git -C "$WORKSPACE" rev-parse HEAD)"

PLAN_ARGS=()
CALIBRATION_ARGS=()
RESULT_ARGS=()
HOST_RESULT=""
if [[ -n "${GKI_CALIBRATION_RESULT_FILE:-}" ]]; then
  [[ "${GKI_REFRESH_PLAN_SHA256:-}" =~ ^[0-9a-f]{64}$ ]] || fail "refresh plan hash malformed"
  [[ -n "${GKI_REFRESH_PLAN_FILE:-}" && -f "$GKI_REFRESH_PLAN_FILE" && ! -L "$GKI_REFRESH_PLAN_FILE" ]] || fail "refresh plan missing or unsafe"
  [[ "$GKI_CALIBRATION_RESULT_FILE" = /* && ! -e "$GKI_CALIBRATION_RESULT_FILE" ]] || fail "calibration result path unsafe"
  HOST_RESULT="$GKI_CALIBRATION_RESULT_FILE"
  RESULT_DIR="$(dirname "$HOST_RESULT")"
  [[ -d "$RESULT_DIR" && ! -L "$RESULT_DIR" ]] || fail "calibration result directory unsafe"
  disk "$GKI_REFRESH_PLAN_FILE"; disk "$RESULT_DIR"
  install -m 0400 -- "$GKI_REFRESH_PLAN_FILE" "$BOUND_PLAN_COPY"
  printf '%s  %s\n' "$GKI_REFRESH_PLAN_SHA256" "$BOUND_PLAN_COPY" | sha256sum --check - >/dev/null
  PLAN_ARGS=(--ro-bind "$BOUND_PLAN_COPY" "$SANDBOX_PLAN")
  RESULT_ARGS=(--bind "$RESULT_DIR" /review/output)
  CALIBRATION_ARGS=(--setenv GKI_CALIBRATION_RESULT_FILE "$SANDBOX_RESULT"
                    --setenv GKI_REFRESH_PLAN_FILE "$SANDBOX_PLAN"
                    --setenv GKI_REFRESH_PLAN_SHA256 "$GKI_REFRESH_PLAN_SHA256")
else
  [[ -z "${GKI_REFRESH_PLAN_SHA256:-}${GKI_REFRESH_PLAN_FILE:-}" ]] || fail "plan inputs invalid outside calibration"
fi

CACHE_ARGS=()
CACHE_ENV_ARGS=()
if [[ -n "${GKI_CACHE_REFERENCE_SNAPSHOT:-}" ]]; then
  [[ "$GKI_CACHE_REFERENCE_SNAPSHOT" = /* \
        && -f "$GKI_CACHE_REFERENCE_SNAPSHOT" \
        && ! -L "$GKI_CACHE_REFERENCE_SNAPSHOT" ]] ||
    fail "cache reference snapshot is missing or unsafe"
  disk "$GKI_CACHE_REFERENCE_SNAPSHOT"
  install -m 0400 -- "$GKI_CACHE_REFERENCE_SNAPSHOT" \
    "$TRUST_ROOT/cache-reference.json"
  CACHE_ARGS+=(--ro-bind "$TRUST_ROOT/cache-reference.json" /review/cache-reference.json)
  CACHE_ENV_ARGS+=(--setenv GKI_CACHE_REFERENCE_SNAPSHOT /review/cache-reference.json)
fi
if [[ -n "${GKI_BAZEL_CACHE_DIR:-}" ]]; then
  [[ "$GKI_BAZEL_CACHE_DIR" = /* && ! -L "$GKI_BAZEL_CACHE_DIR" ]] ||
    fail "Bazel parity cache path is unsafe"
  install -d -m 700 -- "$GKI_BAZEL_CACHE_DIR"
  disk "$GKI_BAZEL_CACHE_DIR"
  CACHE_ARGS+=(--bind "$GKI_BAZEL_CACHE_DIR" /review/bazel-cache)
  CACHE_ENV_ARGS+=(--setenv GKI_BAZEL_CACHE_DIR /review/bazel-cache)
fi

ETC_ARGS=(--dir /etc)
for path in /etc/ssl /etc/ca-certificates /etc/pki /etc/resolv.conf /etc/hosts /etc/nsswitch.conf /etc/passwd /etc/group /etc/localtime; do
  [[ -e "$path" ]] && ETC_ARGS+=(--ro-bind "$path" "$path")
done

set +e
# The final program is intentionally evaluated inside the sandbox.
# shellcheck disable=SC2016
NOMOUNT_CACHE="$(python3 "$WORKSPACE/tools/nomount_contract.py" cache-dir "$WORKSPACE/.github/config/nomount.json")" || exit 1
bwrap --die-with-parent --new-session --unshare-all --share-net \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
  "${ETC_ARGS[@]}" --dir /run --dir /run/user --dir /review \
  --bind "$SANDBOX_HOMES" /home \
  --ro-bind "$WORKSPACE" "$WORKSPACE" \
  --bind "$BUILD_OUTPUT_DIR" /review/build-output \
  --ro-bind "$TRUST_ROOT/disk-attestation" /review/disk-attestation \
  "${PLAN_ARGS[@]}" "${RESULT_ARGS[@]}" "${CACHE_ARGS[@]}" \
  "${PATCH_REJECT_ARGS[@]}" \
  --ro-bind "$KERNEL_CACHE" "$SANDBOX_KERNEL_CACHE" \
  --ro-bind "$ZYC_TOOLCHAIN_CACHE" /review/zyc-toolchain \
  --bind "$SANDBOX_TMP" /tmp --proc /proc --dev /dev \
  --ro-bind "$NOMOUNT_CACHE" /review/nomount-cache \
  --clearenv --setenv HOME /home/gki --setenv TMPDIR /tmp \
  --setenv PATH /usr/local/sbin:/usr/local/bin:/usr/bin:/bin \
  --setenv LANG C.UTF-8 --setenv LC_ALL C.UTF-8 --setenv USER gki --setenv LOGNAME gki \
  --setenv CI true --setenv PYTHONDONTWRITEBYTECODE 1 \
  --setenv GITHUB_WORKSPACE "$WORKSPACE" \
  --setenv GITHUB_RUN_ID "${GITHUB_RUN_ID:-0}" --setenv GITHUB_RUN_ATTEMPT "${GITHUB_RUN_ATTEMPT:-1}" \
  --setenv GKI_NOMOUNT_CACHE_DIR /review/nomount-cache \
  --setenv GITHUB_TOKEN "" --setenv FORGEJO_TOKEN "" \
  --setenv GKI_KERNEL_CACHE_DIR "$SANDBOX_KERNEL_CACHE" \
  --setenv GKI_TOOLCHAIN_CACHE_DIR /review/zyc-toolchain \
  --setenv GKI_OUTPUT_DIR /review/build-output \
  --setenv GKI_DISK_ATTESTATION_FILE /review/disk-attestation \
  "${PATCH_REJECT_ENV_ARGS[@]}" "${CALIBRATION_ARGS[@]}" \
  "${CACHE_ENV_ARGS[@]}" --chdir "$WORKSPACE" \
  /usr/bin/bash -c 'set -Euo pipefail; reject(){ ! git config --show-origin --get-regexp "(^credential\\..*helper$|^http\\..*extraheader$|^includeif\\.)" </dev/null | grep .; }; reject || exit 97; /usr/bin/bash ./build-gki-6.6.sh; rc=$?; reject || exit 98; exit "$rc"'
STATUS=$?
set -e
reject_credentials
[[ "$(git -C "$WORKSPACE" rev-parse HEAD)" == "$BEFORE_HEAD" ]] || fail "workspace HEAD changed during sandbox"
[[ "$(git -C "$WORKSPACE" rev-parse 'HEAD^{tree}')" == "$BEFORE_TREE" ]] || fail "workspace tracked tree changed during sandbox"
git -C "$WORKSPACE" diff --quiet && git -C "$WORKSPACE" diff --cached --quiet || fail "workspace diff changed during sandbox"
if [[ -n "$HOST_RESULT" && "$STATUS" -eq 86 ]]; then
  [[ -s "$HOST_RESULT" && ! -L "$HOST_RESULT" ]] || fail "calibration result missing or unsafe"
fi
exit "$STATUS"
