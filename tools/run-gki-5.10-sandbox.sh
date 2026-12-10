#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

usage() {
  printf '%s\n' \
    'Usage: tools/run-gki-5.10-sandbox.sh' \
    '       tools/run-gki-5.10-sandbox.sh --help' \
    'Run from the repository root. Runs ./build-gki-5.10.sh in a disk-isolated bubblewrap sandbox.' \
    'Requirements and environment variables: BUILDING.md.'
}
case "$#:${1:-}" in
  0:) ;;
  1:--help|1:-h) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

WORKSPACE="${GITHUB_WORKSPACE:-$(pwd -P)}"
readonly WORKSPACE
readonly HOST_HOME="${HOME:?HOME must be set}"
readonly HOST_CACHE_ROOT="${XDG_CACHE_HOME:-${HOST_HOME}/.cache}"
readonly KERNEL_CACHE="${GKI_KERNEL_CACHE_DIR:-${HOST_CACHE_ROOT}/gki/kernel-5.10}"
readonly TOOLCHAIN_CACHE="${GKI_TOOLCHAIN_CACHE_DIR:-${HOST_CACHE_ROOT}/gki/toolchain/zyc17}"
readonly SANDBOX_ROOT="${GKI_SANDBOX_ROOT:-${HOST_CACHE_ROOT}/gki/sandbox-5.10-${GITHUB_RUN_ID:-0}-${GITHUB_RUN_ATTEMPT:-1}-$$}"
readonly SANDBOX_HOMES="${SANDBOX_ROOT}/homes"
readonly SANDBOX_HOME="${SANDBOX_HOMES}/gki"
readonly SANDBOX_TMP="${SANDBOX_ROOT}/tmp"
readonly SANDBOX_TOOLCHAIN_UPPER="${SANDBOX_ROOT}/toolchain-upper"
readonly SANDBOX_TOOLCHAIN_WORK="${SANDBOX_ROOT}/toolchain-work"
readonly TRUST_ROOT="${SANDBOX_ROOT}/trust"
readonly BOUND_PLAN_COPY="${TRUST_ROOT}/refresh-plan.json"
readonly SANDBOX_PLAN="/review/refresh-plan.json"
readonly SANDBOX_RESULT_DIR="/review/output"
readonly PATCH_REJECTS_ROOT="${GKI_PATCH_REJECTS_ROOT:-}"
readonly SANDBOX_PATCH_REJECTS="/review/patch-rejects"

fail() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

reject_ram_backed() {
  local path="$1"
  local fs_type
  fs_type="$(findmnt -n -o FSTYPE --target "$path")" ||
    fail "cannot determine filesystem for $path"
  case "$fs_type" in
    ''|tmpfs|ramfs|devtmpfs)
      fail "sandbox path is RAM-backed or unknown: $path ($fs_type)"
      ;;
  esac
}

reject_credentials() {
  local name output scope status
  for name in GIT_ASKPASS SSH_ASKPASS GIT_CONFIG GIT_CONFIG_GLOBAL GIT_CONFIG_SYSTEM \
              GIT_CONFIG_COUNT CURL_HOME NETRC; do
    [[ -z "${!name:-}" ]] || fail "ambient credential-capable environment rejected: $name"
  done
  for scope in --local --system; do
    set +e
    output="$(HOME="$SANDBOX_HOME" XDG_CONFIG_HOME="$SANDBOX_HOME/.config" \
      git -C "$WORKSPACE" config "$scope" --show-origin --get-regexp \
      '(^credential\..*helper$|^http\..*extraheader$|^includeif\.)' </dev/null)"
    status=$?
    set -e
    (( status == 0 || status == 1 )) || fail "unable to inspect Git $scope configuration"
    [[ -z "$output" ]] || fail "credential/http.extraheader/includeif rejected"
  done
}

[[ -n "${GKI_CCACHE_DIR:-}" ]] || fail "compiler cache is required; refusing uncached fallback"
[[ "$GKI_CCACHE_DIR" = /* && -d "$GKI_CCACHE_DIR" && ! -L "$GKI_CCACHE_DIR" && -O "$GKI_CCACHE_DIR" ]] ||
  fail "compiler cache directory is missing or unsafe"
[[ "${GKI_CCACHE_EXPECT_EMPTY:-}" == true || "${GKI_CCACHE_EXPECT_EMPTY:-}" == false ]] ||
  fail "compiler cache initial-state contract is missing"
command -v bwrap >/dev/null || fail "bubblewrap is required"
command -v findmnt >/dev/null || fail "findmnt is required"
[[ "$(git -C "$WORKSPACE" rev-parse --show-toplevel)" == "$WORKSPACE" ]] ||
  fail "GITHUB_WORKSPACE is not the exact repository root"
[[ -f "$WORKSPACE/build-gki-5.10.sh" && ! -L "$WORKSPACE/build-gki-5.10.sh" ]] ||
  fail "build-gki-5.10.sh is missing or unsafe"
[[ -d "$WORKSPACE/.git" && ! -L "$WORKSPACE/.git" ]] ||
  fail "workspace git metadata is missing or unsafe"
[[ -d "$KERNEL_CACHE" && ! -L "$KERNEL_CACHE" ]] ||
  fail "kernel cache is missing or unsafe"
[[ -d "$TOOLCHAIN_CACHE" && ! -L "$TOOLCHAIN_CACHE" ]] ||
  fail "toolchain cache is missing or unsafe"
reject_ram_backed "$WORKSPACE"
reject_ram_backed "$KERNEL_CACHE"
reject_ram_backed "$TOOLCHAIN_CACHE"
reject_ram_backed "$HOST_HOME"

# Explicit public-API credential: expose only this file, never its directory.
GITHUB_CREDENTIAL_ARGS=()
GITHUB_CREDENTIAL_ENV_ARGS=()
if [[ "${GKI_GITHUB_TOKEN_FILE+x}" ]]; then
  [[ "$GKI_GITHUB_TOKEN_FILE" = /* && -f "$GKI_GITHUB_TOKEN_FILE" && ! -L "$GKI_GITHUB_TOKEN_FILE" \
     && -O "$GKI_GITHUB_TOKEN_FILE" && -r "$GKI_GITHUB_TOKEN_FILE" ]] ||
    fail "NoMount explicit GitHub credential file is invalid"
  credential_mode="$(stat -c %a -- "$GKI_GITHUB_TOKEN_FILE" 2>/dev/null)" ||
    fail "NoMount explicit GitHub credential file is invalid"
  (( (8#$credential_mode & 077) == 0 && (8#$credential_mode & 0400) != 0 )) ||
    fail "NoMount explicit GitHub credential file is invalid"
  GITHUB_CREDENTIAL_ARGS=(--ro-bind "$GKI_GITHUB_TOKEN_FILE" /run/gki-github-token)
  GITHUB_CREDENTIAL_ENV_ARGS=(--setenv GKI_GITHUB_TOKEN_FILE /run/gki-github-token)
fi

PATCH_REJECT_ARGS=()
PATCH_REJECT_ENV_ARGS=()
if [[ -n "$PATCH_REJECTS_ROOT" ]]; then
  [[ "$PATCH_REJECTS_ROOT" = /* && ! -L "$PATCH_REJECTS_ROOT" ]] ||
    fail "patch-reject staging path is unsafe"
  case "$PATCH_REJECTS_ROOT/" in
    "$SANDBOX_ROOT/"*) fail "patch-reject staging cannot be inside the disposable sandbox" ;;
  esac
  install -d -m 700 -- "$PATCH_REJECTS_ROOT"
  [[ -d "$PATCH_REJECTS_ROOT" && -O "$PATCH_REJECTS_ROOT" ]] ||
    fail "patch-reject staging directory is unsafe"
  [[ -z "$(find "$PATCH_REJECTS_ROOT" -mindepth 1 -print -quit)" ]] ||
    fail "patch-reject staging directory is not empty"
  reject_ram_backed "$PATCH_REJECTS_ROOT"
  PATCH_REJECT_ARGS=("--bind" "$PATCH_REJECTS_ROOT" "$SANDBOX_PATCH_REJECTS")
  PATCH_REJECT_ENV_ARGS=(--setenv GKI_PATCH_REJECTS_DIR "$SANDBOX_PATCH_REJECTS")
fi

cleanup() {
  rm -rf -- "$SANDBOX_ROOT"
}
mkdir -- "$SANDBOX_ROOT" || fail "sandbox root already exists or cannot be acquired"
trap cleanup EXIT

mkdir -p -- \
  "$SANDBOX_HOME/Downloads/$(basename "$WORKSPACE")" \
  "$SANDBOX_HOME/Downloads/GKI-toolchain-cache" \
  "$SANDBOX_HOME/gki-kernel-cache" \
  "$SANDBOX_TMP" \
  "$SANDBOX_TOOLCHAIN_UPPER" \
  "$SANDBOX_TOOLCHAIN_WORK" \
  "$TRUST_ROOT"
chmod 0700 "$SANDBOX_ROOT" "$SANDBOX_HOMES" "$SANDBOX_HOME" \
  "$SANDBOX_TMP" "$SANDBOX_TOOLCHAIN_UPPER" "$SANDBOX_TOOLCHAIN_WORK" "$TRUST_ROOT"
reject_ram_backed "$SANDBOX_ROOT"
reject_ram_backed "$SANDBOX_TMP"
reject_credentials

BEFORE_TREE="$(git -C "$WORKSPACE" rev-parse 'HEAD^{tree}')"
BEFORE_HEAD="$(git -C "$WORKSPACE" rev-parse HEAD)"

PLAN_BIND_ARGS=()
CALIBRATION_ENV_ARGS=()
RESULT_BIND_ARGS=()
if [[ -n "${GKI_CALIBRATION_RESULT_FILE:-}" ]]; then
  [[ "${GKI_REFRESH_PLAN_SHA256:-}" =~ ^[0-9a-f]{64}$ ]] ||
    fail "refresh-plan hash is missing or malformed"
  [[ -n "${GKI_REFRESH_PLAN_FILE:-}" && -f "$GKI_REFRESH_PLAN_FILE" && ! -L "$GKI_REFRESH_PLAN_FILE" ]] ||
    fail "refresh plan is missing or unsafe"
  [[ "$GKI_CALIBRATION_RESULT_FILE" = /* && ! -e "$GKI_CALIBRATION_RESULT_FILE" ]] ||
    fail "calibration result path is unsafe"
  RESULT_DIR="$(dirname "$GKI_CALIBRATION_RESULT_FILE")"
  [[ -d "$RESULT_DIR" && ! -L "$RESULT_DIR" ]] ||
    fail "calibration result directory is missing or unsafe"
  reject_ram_backed "$GKI_REFRESH_PLAN_FILE"
  reject_ram_backed "$RESULT_DIR"
  install -m 0400 -- "$GKI_REFRESH_PLAN_FILE" "$BOUND_PLAN_COPY"
  printf '%s  %s\n' "$GKI_REFRESH_PLAN_SHA256" "$BOUND_PLAN_COPY" |
    sha256sum --check - >/dev/null
  PLAN_BIND_ARGS=("--ro-bind" "$BOUND_PLAN_COPY" "$SANDBOX_PLAN")
  RESULT_BIND_ARGS=("--bind" "$RESULT_DIR" "$SANDBOX_RESULT_DIR")
  CALIBRATION_ENV_ARGS=(
    --setenv GKI_CALIBRATION_RESULT_FILE "$SANDBOX_RESULT_DIR/${GKI_CALIBRATION_RESULT_FILE##*/}"
    --setenv GKI_REFRESH_PLAN_FILE "$SANDBOX_PLAN"
    --setenv GKI_REFRESH_PLAN_SHA256 "$GKI_REFRESH_PLAN_SHA256"
  )
else
  [[ -z "${GKI_REFRESH_PLAN_SHA256:-}${GKI_REFRESH_PLAN_FILE:-}" ]] ||
    fail "refresh plan inputs are invalid outside calibration"
fi

CACHE_REFERENCE_ARGS=()
CACHE_REFERENCE_ENV_ARGS=()
if [[ -n "${GKI_CACHE_REFERENCE_SNAPSHOT:-}" ]]; then
  [[ "$GKI_CACHE_REFERENCE_SNAPSHOT" = /* \
        && -f "$GKI_CACHE_REFERENCE_SNAPSHOT" \
        && ! -L "$GKI_CACHE_REFERENCE_SNAPSHOT" ]] ||
    fail "cache reference snapshot is missing or unsafe"
  reject_ram_backed "$GKI_CACHE_REFERENCE_SNAPSHOT"
  install -m 0400 -- "$GKI_CACHE_REFERENCE_SNAPSHOT" \
    "$TRUST_ROOT/cache-reference.json"
  CACHE_REFERENCE_ARGS=(--ro-bind "$TRUST_ROOT/cache-reference.json" /review/cache-reference.json)
  CACHE_REFERENCE_ENV_ARGS=(--setenv GKI_CACHE_REFERENCE_SNAPSHOT /review/cache-reference.json)
fi

CCACHE_BIND_ARGS=()
CCACHE_ENV_ARGS=()
if [[ -n "${GKI_CCACHE_DIR:-}" ]]; then
  [[ "$GKI_CCACHE_DIR" = /* && -d "$GKI_CCACHE_DIR" && ! -L "$GKI_CCACHE_DIR" && -O "$GKI_CCACHE_DIR" ]] ||
    fail "compiler cache directory is missing or unsafe"
  [[ "${GKI_CCACHE_EXPECT_EMPTY:-}" == true || "${GKI_CCACHE_EXPECT_EMPTY:-}" == false ]] ||
    fail "compiler cache initial-state contract is missing"
  reject_ram_backed "$GKI_CCACHE_DIR"
  if [[ "$GKI_CCACHE_EXPECT_EMPTY" == true ]]; then
    [[ -z "$(find "$GKI_CCACHE_DIR" -mindepth 1 -print -quit)" ]] ||
      fail "first compiler-cache build did not receive an empty cache"
  else
    [[ -n "$(find "$GKI_CCACHE_DIR" -mindepth 1 -print -quit)" ]] ||
      fail "cached compiler build did not reuse a populated cache"
  fi
  # Use disposable disk scratch: the supplied cache must remain empty until
  # setup_compiler_cache checks its initial state inside the sandbox.
  mkdir -p -m 700 -- "$SANDBOX_ROOT/ccache-probe/tmp"
  CCACHE_DIR="$SANDBOX_ROOT/ccache-probe" \
    CCACHE_TEMPDIR="$SANDBOX_ROOT/ccache-probe/tmp" \
    CCACHE_BASEDIR="$HOST_HOME" CCACHE_COMPILERCHECK=content CCACHE_NOHASHDIR=true \
    python3 "$WORKSPACE/tools/ccache_contract.py" /usr/bin/ccache >/dev/null ||
    fail "ccache required-interface preflight failed; refusing uncached fallback"
  CCACHE_BIND_ARGS=("--bind" "$GKI_CCACHE_DIR" "/review/ccache")
  CCACHE_ENV_ARGS=(
    --setenv GKI_CCACHE_DIR /review/ccache
    --setenv GKI_CCACHE_EXPECT_EMPTY "$GKI_CCACHE_EXPECT_EMPTY"
  )
fi

ETC_ARGS=(--dir /etc)
for path in /etc/ssl /etc/ca-certificates /etc/pki /etc/resolv.conf /etc/hosts \
            /etc/nsswitch.conf /etc/passwd /etc/group /etc/localtime; do
  [[ -e "$path" ]] && ETC_ARGS+=(--ro-bind "$path" "$path")
done

NOMOUNT_CACHE="$(python3 "$WORKSPACE/tools/nomount_contract.py" cache-dir "$WORKSPACE/.github/config/nomount.json")"
set +e
bwrap \
  --die-with-parent \
  --new-session \
  --unshare-all \
  --share-net \
  --ro-bind /usr /usr \
  --symlink usr/bin /bin \
  --symlink usr/lib /lib \
  --symlink usr/lib /lib64 \
  "${ETC_ARGS[@]}" \
  --dir /run \
  --dir /run/user \
  --dir /review \
  "--bind" "$SANDBOX_HOMES" "/home" \
  "--bind" "$WORKSPACE" "$WORKSPACE" \
  "--ro-bind" "$WORKSPACE/.git" "$WORKSPACE/.git" \
  "${PLAN_BIND_ARGS[@]}" \
  "${RESULT_BIND_ARGS[@]}" \
  "${CACHE_REFERENCE_ARGS[@]}" \
  "${CCACHE_BIND_ARGS[@]}" \
  "${PATCH_REJECT_ARGS[@]}" \
  "${GITHUB_CREDENTIAL_ARGS[@]}" \
  "--ro-bind" "$KERNEL_CACHE" "/home/gki/.cache/gki/kernel-5.10" \
  "--overlay-src" "$TOOLCHAIN_CACHE" \
  "--overlay" "$SANDBOX_TOOLCHAIN_UPPER" "$SANDBOX_TOOLCHAIN_WORK" "/home/gki/.cache/gki/toolchain/zyc17" \
  "--bind" "$SANDBOX_TMP" "/tmp" \
  --proc /proc \
  --dev /dev \
  --ro-bind "$NOMOUNT_CACHE" /review/nomount-cache \
  --clearenv \
  --setenv HOME /home/gki \
  --setenv TMPDIR /tmp \
  --setenv PATH /usr/local/sbin:/usr/local/bin:/usr/bin:/bin \
  --setenv LANG C.UTF-8 \
  --setenv LC_ALL C.UTF-8 \
  --setenv USER gki \
  --setenv LOGNAME gki \
  --setenv SHELL /bin/bash \
  --setenv CI true \
  --setenv PYTHONDONTWRITEBYTECODE 1 \
  --setenv GKI_NOMOUNT_CACHE_DIR /review/nomount-cache \
  "${GITHUB_CREDENTIAL_ENV_ARGS[@]}" \
  --setenv GITHUB_TOKEN "" \
  --setenv FORGEJO_TOKEN "" \
  --setenv GITHUB_WORKSPACE "$WORKSPACE" \
  --setenv GITHUB_RUN_ID "${GITHUB_RUN_ID:-0}" \
  --setenv GITHUB_RUN_ATTEMPT "${GITHUB_RUN_ATTEMPT:-1}" \
  "${PATCH_REJECT_ENV_ARGS[@]}" \
  "${CALIBRATION_ENV_ARGS[@]}" \
  "${CACHE_REFERENCE_ENV_ARGS[@]}" \
  --setenv GKI_KERNEL_CACHE_DIR /home/gki/.cache/gki/kernel-5.10 \
  --setenv GKI_TOOLCHAIN_CACHE_DIR /home/gki/.cache/gki/toolchain/zyc17 \
  "${CCACHE_ENV_ARGS[@]}" \
  --chdir "$WORKSPACE" \
  /usr/bin/bash -c 'set -Euo pipefail; reject(){ local out rc; out="$(git config --show-origin --name-only --get-regexp "(^credential\\..*helper$|^http\\..*extraheader$|^includeif\\.)" </dev/null)"; rc=$?; [[ -n "$out" ]] && printf "%s\n" "$out"; (( rc <= 1 )) && [[ -z "$out" ]]; }; reject || exit 97; /usr/bin/bash ./build-gki-5.10.sh; rc=$?; reject || exit 98; exit "$rc"'
STATUS=$?
set -e
reject_credentials
[[ "$(git -C "$WORKSPACE" rev-parse HEAD)" == "$BEFORE_HEAD" ]] || fail "workspace HEAD changed during sandbox"
[[ "$(git -C "$WORKSPACE" rev-parse 'HEAD^{tree}')" == "$BEFORE_TREE" ]] || fail "workspace tracked tree changed during sandbox"
if ! git -C "$WORKSPACE" diff --quiet || ! git -C "$WORKSPACE" diff --cached --quiet; then
  fail "workspace diff changed during sandbox"
fi
if [[ -n "${GKI_CALIBRATION_RESULT_FILE:-}" && "$STATUS" -eq 86 ]]; then
  [[ -s "$GKI_CALIBRATION_RESULT_FILE" && ! -L "$GKI_CALIBRATION_RESULT_FILE" ]] ||
    fail "calibration result missing or unsafe"
fi
exit "$STATUS"
