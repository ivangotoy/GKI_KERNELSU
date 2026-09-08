#!/usr/bin/env python3
"""The ccache operations and evidence formats consumed by the Android12 build."""

import os
import pathlib
import subprocess
import sys


def ccache_output(binary, operation):
    return subprocess.run([binary, operation], check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def executable_version(binary):
    lines = ccache_output(binary, "--version").splitlines()
    prefix = "ccache version "
    if not lines or not lines[0].startswith(prefix) or not lines[0][len(prefix):].strip():
        raise ValueError("ccache version report is malformed")
    return lines[0][len(prefix):].strip()


def parse_evidence(stats_text, config_text, cache_dir, temp_dir):
    stats = {}
    for line in stats_text.splitlines():
        key, value = line.split("\t", 1)
        if not key or key in stats or not value.isascii() or not value.isdecimal():
            raise ValueError("ccache stats are malformed")
        stats[key] = int(value)
    if not {"cache_miss", "direct_cache_hit", "preprocessed_cache_hit"} <= stats.keys():
        raise ValueError("ccache required stats are missing")
    config = {}
    for line in config_text.splitlines():
        origin_key, value = line.split(" = ", 1)
        key = origin_key.split(") ", 1)[-1]
        if not key or key in config:
            raise ValueError("ccache config is malformed")
        config[key] = value
    expected = {"cache_dir": cache_dir, "temporary_dir": temp_dir,
                "base_dir": os.environ.get("CCACHE_BASEDIR", os.environ["HOME"]), "compiler_check": "content", "hash_dir": "false"}
    if any(config.get(key) != value for key, value in expected.items()):
        raise ValueError("ccache required config is missing or mismatched")
    return stats, config


def preflight(binary):
    # Callers select and check disk-backed paths *before* invoking ccache.
    cache_dir, temp_dir = os.environ["CCACHE_DIR"], os.environ["CCACHE_TEMPDIR"]
    if not all(pathlib.Path(p).is_absolute() and pathlib.Path(p).is_dir()
               for p in (cache_dir, temp_dir)):
        raise ValueError("ccache preflight requires explicit existing cache paths")
    version = executable_version(binary)
    ccache_output(binary, "--zero-stats")
    parse_evidence(ccache_output(binary, "--print-stats"),
                   ccache_output(binary, "--show-config"), cache_dir, temp_dir)
    return version


if __name__ == "__main__":
    try:
        print(preflight(sys.argv[1]))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError):
        # Raw tool output/config may contain private paths or other ambient data.
        raise SystemExit("ccache required-interface preflight failed")
