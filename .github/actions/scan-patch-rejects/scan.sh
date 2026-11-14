#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

if [[ "$#" -lt 2 || "$#" -gt 3 ]]; then
  printf 'usage: %s SEARCH_ROOT OUTPUT_DIR [IGNORE_I2C_NOMADIK]\n' "$0" >&2
  exit 2
fi

SEARCH_ROOT="$1"
OUTPUT_DIR="$2"
IGNORE_I2C_NOMADIK="${3:-false}"
[[ "$IGNORE_I2C_NOMADIK" == true || "$IGNORE_I2C_NOMADIK" == false ]] || {
  printf 'ERROR: IGNORE_I2C_NOMADIK must be true or false\n' >&2
  exit 1
}

[[ "$SEARCH_ROOT" = /* && "$OUTPUT_DIR" = /* ]] || {
  printf 'ERROR: patch-reject paths must be absolute\n' >&2
  exit 1
}
[[ ! -L "$SEARCH_ROOT" && ! -L "$OUTPUT_DIR" ]] || {
  printf 'ERROR: symlinked patch-reject path rejected\n' >&2
  exit 1
}
if [[ -e "$OUTPUT_DIR" && ! -d "$OUTPUT_DIR" ]]; then
  printf 'ERROR: patch-reject output is not a directory: %s\n' "$OUTPUT_DIR" >&2
  exit 1
fi
if [[ ! -d "$SEARCH_ROOT" ]]; then
  printf '0\n'
  exit 0
fi

install -d -m 700 -- "$OUTPUT_DIR"
if [[ -n "$(find "$OUTPUT_DIR" -mindepth 1 -print -quit)" ]]; then
  printf 'ERROR: patch-reject output is not empty: %s\n' "$OUTPUT_DIR" >&2
  exit 1
fi


mapfile -d '' -t REJECTS < <(
  find "$SEARCH_ROOT" -type f -name '*.rej' -print0 | sort -z
)
wait "$!" || {
  printf 'ERROR: patch-reject scan failed: %s\n' "$SEARCH_ROOT" >&2
  exit 1
}
if [[ "$IGNORE_I2C_NOMADIK" == true ]]; then
  FILTERED_REJECTS=()
  for reject in "${REJECTS[@]}"; do
    [[ "$(basename "$reject")" == "i2c-nomadik.c.rej" ]] || FILTERED_REJECTS+=("$reject")
  done
  REJECTS=("${FILTERED_REJECTS[@]}")
fi
if [[ "${#REJECTS[@]}" -eq 0 ]]; then
  printf '0\n'
  exit 0
fi
: > "$OUTPUT_DIR/index.txt"

for reject in "${REJECTS[@]}"; do
  relative="${reject#"$SEARCH_ROOT"/}"
  [[ "$relative" != "$reject" && "$relative" != /* && "$relative" != ../* ]] || {
    printf 'ERROR: reject escaped search root: %s\n' "$reject" >&2
    exit 1
  }
  destination="$OUTPUT_DIR/$relative"
  install -d -m 700 -- "$(dirname "$destination")"
  install -m 600 -- "$reject" "$destination"

  source_file="${reject%.rej}"
  if [[ -f "$source_file" && ! -L "$source_file" ]]; then
    source_destination="$OUTPUT_DIR/${relative%.rej}"
    install -d -m 700 -- "$(dirname "$source_destination")"
    install -m 600 -- "$source_file" "$source_destination"
  fi
  printf '%s\n' "$relative" >> "$OUTPUT_DIR/index.txt"
done

printf '%s\n' "${#REJECTS[@]}"
