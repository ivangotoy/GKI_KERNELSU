#!/usr/bin/env bash
set -Eeuo pipefail

real_compiler="${GKI_REAL_COMPILER:?GKI_REAL_COMPILER is required}"
ccache_binary="${GKI_CCACHE_BINARY:-/usr/bin/ccache}"
[[ -x "$real_compiler" ]] || { printf 'ERROR: real compiler is unavailable\n' >&2; exit 1; }

compile=false
for arg in "$@"; do
  if [[ "$arg" == -c ]]; then
    compile=true
    break
  fi
done

if [[ "$compile" == true ]]; then
  [[ -x "$ccache_binary" ]] || { printf 'ERROR: ccache is unavailable; refusing fallback\n' >&2; exit 1; }
  exec "$ccache_binary" "$real_compiler" "$@"
fi

# Link and all non-compilation invocations bypass ccache explicitly.
exec "$real_compiler" "$@"
