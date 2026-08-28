#!/usr/bin/env python3
"""Apply WildKernels' 6.6+ selinux_hide pointer/function compatibility fix."""

from __future__ import annotations

import fcntl
import os
import pathlib
import re
import stat
import sys


class CompatibilityError(RuntimeError):
    pass


NAMES = ("security_dump_masked_av_fn", "context_struct_compute_av_fn")


def _declaration_form(text: str) -> str:
    pointer = [
        re.search(rf"(?m)^[ \t]*static[ \t]+void[ \t]+\(\*{re.escape(name)}\)\s*\(", text)
        is not None
        for name in NAMES
    ]
    function = [
        re.search(rf"(?m)^[ \t]*extern[ \t]+void[ \t]+{re.escape(name)}\s*\(", text)
        is not None
        for name in NAMES
    ]
    if all(pointer) and not any(function):
        return "pointer"
    if all(function) and not any(pointer):
        return "function"
    raise CompatibilityError("selinux_hide declaration form is missing, mixed, or ambiguous")


def _condition(name: str, expression: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?m)^(?P<indent>[ \t]*)if[ \t]*\([ \t]*{expression}[ \t]*\)(?P<suffix>[^\n]*)$"
    )


def _rewrite_text(text: str, form: str) -> str:
    updated = text
    for name in NAMES:
        escaped = re.escape(name)
        bare = _condition(name, escaped)
        explicit = _condition(name, escaped + r"[ \t]*!=[ \t]*NULL")
        addressed = _condition(name, r"&[ \t]*" + escaped + r"[ \t]*!=[ \t]*NULL")
        if form == "pointer":
            updated, _ = bare.subn(
                rf"\g<indent>if ({name} != NULL)\g<suffix>", updated
            )
            matches = explicit.findall(updated)
        else:
            updated, _ = explicit.subn(
                rf"\g<indent>if (&{name} != NULL)\g<suffix>", updated
            )
            updated, _ = bare.subn(
                rf"\g<indent>if (&{name} != NULL)\g<suffix>", updated
            )
            matches = addressed.findall(updated)
        if len(matches) != 1:
            raise CompatibilityError(f"selinux_hide {name} condition is absent or ambiguous")
    return updated


def rewrite(path: pathlib.Path) -> str:
    supplied = pathlib.Path(path)
    if supplied.is_symlink():
        raise CompatibilityError("selinux_hide source must be a regular non-symlink file")
    absolute = pathlib.Path(os.path.abspath(os.fspath(supplied)))
    flags = os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        fd = os.open(absolute, flags)
    except OSError as error:
        raise CompatibilityError(
            "selinux_hide source must be a regular non-symlink file"
        ) from error
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise CompatibilityError("selinux_hide source must be a regular file")
        chunks = []
        while True:
            chunk = os.read(fd, 131072)
            if not chunk:
                break
            chunks.append(chunk)
        try:
            text = b"".join(chunks).decode("utf-8")
        except UnicodeDecodeError as error:
            raise CompatibilityError("selinux_hide source is not UTF-8") from error
        form = _declaration_form(text)
        updated = _rewrite_text(text, form).encode("utf-8")
        os.lseek(fd, 0, os.SEEK_SET)
        view = memoryview(updated)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise CompatibilityError("selinux_hide source write made no progress")
            view = view[written:]
        os.ftruncate(fd, len(updated))
        os.fsync(fd)
        after = os.lstat(absolute)
        if stat.S_ISLNK(after.st_mode) or (after.st_dev, after.st_ino) != (
            before.st_dev,
            before.st_ino,
        ):
            raise CompatibilityError("selinux_hide source path changed during rewrite")
        return form
    finally:
        os.close(fd)


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} SELINUX_HIDE_C")
    print(rewrite(pathlib.Path(sys.argv[1])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
