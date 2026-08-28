#!/usr/bin/env python3
"""Verify one bounded Android 15/6.6 live LTS branch-head response."""

import argparse
import re
import sys


HEX40 = re.compile(r"^[0-9a-f]{40}$")
LTS_BRANCH_REF = "refs/heads/android15-6.6-lts"


def parse_exact_branch_head(payload: str, expected_ref: str) -> str:
    """Parse bounded ``git ls-remote --refs <url> <branch-ref>`` output."""
    if expected_ref != LTS_BRANCH_REF:
        raise SystemExit(f"malformed live LTS branch ref: {expected_ref}")
    lines = payload.splitlines()
    if len(lines) != 1:
        raise SystemExit("live LTS branch response is absent or ambiguous")
    fields = lines[0].split()
    if (len(fields) != 2 or fields[1] != expected_ref
            or HEX40.fullmatch(fields[0]) is None):
        raise SystemExit("malformed or out-of-bounds live LTS branch response")
    return fields[0]


def assert_exact_branch_head(payload: str, expected_ref: str,
                             expected_head: str) -> None:
    if HEX40.fullmatch(expected_head) is None:
        raise SystemExit("malformed expected live LTS head")
    actual = parse_exact_branch_head(payload, expected_ref)
    if actual != expected_head:
        raise SystemExit("selected live LTS branch head advanced or changed")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-branch-ref", required=True)
    parser.add_argument("--expected-head", required=True)
    args = parser.parse_args()
    assert_exact_branch_head(sys.stdin.read(), args.expected_branch_ref,
                             args.expected_head)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
