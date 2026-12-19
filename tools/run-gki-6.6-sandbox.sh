#!/usr/bin/env bash
# Run one phase of build-gki-6.6.sh (prepare|compile) in a bubblewrap sandbox:
# read-only workspace, private HOME, no host credentials, own network namespace. The sandbox root
# persists from prepare to compile and is removed after compile or any failure.
# The workspace is the current directory (the candidate checkout).
set -Eeuo pipefail
umask 077

readonly PHASE="${1:?usage: $0 prepare|compile}"
WORKSPACE="$(pwd -P)"
readonly WORKSPACE
readonly SANDBOX_ROOT="${GKI_SANDBOX_ROOT:?GKI_SANDBOX_ROOT is required}"
readonly KERNEL_CACHE="${GKI_KERNEL_CACHE:-/home/gki/gki-kernel-cache-np3/kernel}"
readonly SANDBOX_KERNEL_CACHE="/home/gki/gki-kernel-cache-6.6/kernel"
readonly LLVM_TOOLCHAIN_CACHE="/home/gki/.cache/kernel-org-llvm-18.1.8/llvm-18.1.8-x86_64"
readonly BAZEL_CACHE="${GKI_BAZEL_CACHE:-/home/gki/.cache/gki-bazel-android15-6.6}"
readonly OUTPUT_DIR="${GKI_BUILD_OUTPUT_DIR:?GKI_BUILD_OUTPUT_DIR is required}"

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
disk() {
  case "$(findmnt -n -o FSTYPE --target "$1")" in ext4|xfs) ;; *) fail "not disk-backed: $1";; esac
}

case "$PHASE" in
  prepare)
    [[ ! -e "$SANDBOX_ROOT" ]] || fail "sandbox root already exists"
    [[ -d "$KERNEL_CACHE/.repo" ]] || fail "kernel source cache is missing: $KERNEL_CACHE"
    python3 "$WORKSPACE/tools/llvm_toolchain.py" verify-cache "$LLVM_TOOLCHAIN_CACHE"
    ;;
  compile) [[ -d "$SANDBOX_ROOT/homes" ]] || fail "sandbox root is not prepared" ;;
  *) fail "unknown phase: $PHASE" ;;
esac
# The root is this run's from here on: any failure before or inside bwrap removes it.
trap '[[ $? -eq 0 ]] || rm -rf -- "$SANDBOX_ROOT"' EXIT
if [[ "$PHASE" == prepare ]]; then
  install -d -m 700 "$SANDBOX_ROOT/homes/gki/gki-kernel-cache-6.6/kernel" "$SANDBOX_ROOT/tmp" "$SANDBOX_ROOT/trust"
  printf 'gki-sandbox-disk-v1\n' > "$SANDBOX_ROOT/trust/disk-attestation"
fi
install -d -m 700 "$OUTPUT_DIR" "$BAZEL_CACHE"
for path in "$WORKSPACE" "$SANDBOX_ROOT" "$OUTPUT_DIR" "$BAZEL_CACHE" "$KERNEL_CACHE" "$LLVM_TOOLCHAIN_CACHE"; do disk "$path"; done
for command in bwrap pasta findmnt git python3; do command -v "$command" >/dev/null || fail "$command is required"; done

ETC_ARGS=(--dir /etc)
for path in /etc/ssl /etc/ca-certificates /etc/pki /etc/resolv.conf /etc/hosts /etc/nsswitch.conf /etc/passwd /etc/group /etc/localtime; do
  [[ -e "$path" ]] && ETC_ARGS+=(--ro-bind "$path" "$path")
done

# pasta runs its command as uid 0 of a new user namespace: keep the build at the caller's ids
# with no capabilities, as without pasta.
HOST_UID="$(id -u)"
HOST_GID="$(id -g)"
set +e
# pasta gives the sandbox its own network namespace with outbound NAT only: no host
# loopback services, host abstract sockets or port forwards are reachable from it.
pasta --config-net --quiet --no-map-gw -t none -u none -T none -U none -- \
bwrap --die-with-parent --new-session --unshare-all --share-net --uid "$HOST_UID" --gid "$HOST_GID" --cap-drop ALL \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
  "${ETC_ARGS[@]}" --dir /run --dir /review \
  --bind "$SANDBOX_ROOT/homes" /home \
  --ro-bind "$WORKSPACE" "$WORKSPACE" \
  --bind "$OUTPUT_DIR" /review/build-output \
  --bind "$BAZEL_CACHE" /review/bazel-cache \
  --ro-bind "$SANDBOX_ROOT/trust/disk-attestation" /review/disk-attestation \
  --ro-bind "$KERNEL_CACHE" "$SANDBOX_KERNEL_CACHE" \
  --ro-bind "$LLVM_TOOLCHAIN_CACHE" /review/llvm-toolchain \
  --bind "$SANDBOX_ROOT/tmp" /tmp --proc /proc --dev /dev \
  --clearenv --setenv HOME /home/gki --setenv TMPDIR /tmp \
  --setenv PATH /usr/local/sbin:/usr/local/bin:/usr/bin:/bin \
  --setenv LANG C.UTF-8 --setenv LC_ALL C.UTF-8 --setenv USER gki --setenv LOGNAME gki \
  --setenv PYTHONDONTWRITEBYTECODE 1 --setenv GITHUB_WORKSPACE "$WORKSPACE" \
  --setenv GKI_KERNEL_CACHE "$SANDBOX_KERNEL_CACHE" --setenv GKI_OUTPUT_DIR /review/build-output \
  --setenv GKI_BAZEL_CACHE /review/bazel-cache --setenv GKI_DISK_ATTESTATION_FILE /review/disk-attestation \
  --chdir "$WORKSPACE" /usr/bin/bash ./build-gki-6.6.sh "$PHASE"
STATUS=$?
set -e
if [[ "$STATUS" -ne 0 || "$PHASE" == compile ]]; then
  rm -rf -- "$SANDBOX_ROOT"
fi
exit "$STATUS"
