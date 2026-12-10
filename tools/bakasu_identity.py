#!/usr/bin/env python3
"""Freeze the BakaSU version identity in its Kbuild so the build needs no Git access.

Reads the commit count and nearest tag from a full-history BakaSU checkout with
tags, replaces the Git-querying identity block of kernel/Kbuild with fixed
values, turns the submodule-copy guard into a warning and drops the trailing
"wait for susfs" error of kernel/tools/susfs_compat.mk when present. Prints the
identity as shell assignments. Fails if an anchor is missing.
"""
import pathlib
import re
import subprocess
import sys

VERSION_OFFSET = 30700
# The tag lands in eval'd shell output, Kbuild and the kernel version string.
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+/-]{0,127}")
GUARD = "$(error You should use $(REPO_NAME) as a git submodule instead of copying code directly)"
START = "$(shell cd $(KSU_SRC); [ -f ../.git/shallow ] && $(GIT_BIN) fetch --unshallow)\n"
END = "# call subst to process placeholders\n"
TAIL = ("$(info -- $(REPO_NAME): susfs has NOT update with latest KernelSU source)\n"
        "$(info -- $(REPO_NAME): Please wait simonpunk update)\n"
        "$(error Please wait susfs update.)")


def git(checkout, *args):
    return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()


def main():
    checkout = pathlib.Path(sys.argv[1])
    commit = git(checkout, "rev-parse", "HEAD")
    if git(checkout, "rev-parse", "--is-shallow-repository") != "false":
        raise SystemExit("ERROR: BakaSU version needs complete Git history")
    count = int(git(checkout, "rev-list", "--count", "HEAD"))
    tag = git(checkout, "describe", "--tags", "--abbrev=0", "HEAD")
    if not TAG.fullmatch(tag):
        raise SystemExit(f"ERROR: BakaSU tag is not a plain version name: {tag!r}")
    kbuild_path = checkout / "kernel/Kbuild"
    kbuild = kbuild_path.read_text()
    if kbuild.count(GUARD) != 1 or kbuild.count(START) != 1 or kbuild.count(END) != 1:
        raise SystemExit("ERROR: BakaSU Kbuild identity anchors changed")
    first, last = kbuild.index(START), kbuild.index(END)
    if first >= last:
        raise SystemExit("ERROR: BakaSU Kbuild identity block order changed")
    identity = ("# Pinned upstream identity; no build-time Git/network access.\n"
                f"KSU_LOCAL_VERSION := {count}\n"
                "KSU_VERSION := $(shell expr 30000 + $(KSU_LOCAL_VERSION) + 700)\n"
                f"KSU_TAG_NAME := {tag}\n"
                f"KSU_COMMIT_SHA := {commit[:8]}\n"
                "KSU_BRANCH_NAME :=\n\n")
    kbuild = kbuild[:first] + identity + kbuild[last:]
    kbuild_path.write_text(kbuild.replace(GUARD, GUARD.replace("$(error ", "$(warning "), 1))
    compat_path = checkout / "kernel/tools/susfs_compat.mk"
    compat = compat_path.read_text()
    if compat.endswith(TAIL):
        compat_path.write_text(compat[:-len(TAIL)])
    print(f"KERNELSU_VERSION={count + VERSION_OFFSET}")
    print(f"KERNELSU_TAG={tag}")
    print(f"KERNELSU_COMMIT_COUNT={count}")


if __name__ == "__main__":
    main()
