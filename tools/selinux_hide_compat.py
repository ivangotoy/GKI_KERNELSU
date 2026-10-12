#!/usr/bin/env python3
"""Apply the Android15 linkage and 6.6+ pointer/function compatibility fixes."""

from __future__ import annotations

import fcntl
import hashlib
import os
import pathlib
import re
import stat
import sys


class CompatibilityError(RuntimeError):
    pass


NAMES = ("security_dump_masked_av_fn", "context_struct_compute_av_fn")

# Deliberately closed to the reviewed pershoot source blobs; see the immutable
# tests/fixtures/selinux-hide-linkage/provenance.json. Full-file identities cover
# every signature, definition, version guard and __nocfi, including ambiguity
# introduced elsewhere in the file. A new upstream source requires review.
LINKAGE_FORMS = {
    # Upstream supplies the versioned ABI wrapper and pre-6.6 fake_state.
    "2014adcc1d315cbe90df085f2d5f4b71c6483dbd00703f8ac461046dcd42e4bc": "upstream-fixed",
    # Rewritten integration requires a six-argument SUSFS ABI adapter.
    "7e7cf2f63d8e8b313b71a88923f98e0598ae04293223bfa65d74a3c6381e2e5b": "conditional-eightarg",
    "389700f0870736d7e18e2773e272a9faa4244b094d9c63dbec02a1e5fd08c9ee": "conditional-sixarg",
    "3d08fa8fc5966cb888d4c873f1dce2b1965978c0fd9f58476d593eace991c078": "legacy",
    "33a3d3aa11ddd327f16667dae1557943881ab1d8460d3aec04de71f960b424db": "conditional",
    "4f2251b2cdd543a70d85fa9c0d324890ab4a817d93504ea6067692e9162b28a1": "legacy-patched",
}


_CONTEXT_SID = "security_context_to_sid_with_policy"
_PRIVATE_CONTEXT_SID = "ksu_security_context_to_sid_with_policy_impl"
_SIXARG_WRAPPER = """#ifdef CONFIG_KSU_SUSFS
int security_context_to_sid_with_policy(struct selinux_policy *policy, const char *scontext, u32 scontext_len,
                                       u32 *sid, u32 def_sid, gfp_t gfp_flags)
{
    return ksu_security_context_to_sid_with_policy_impl(policy, scontext, scontext_len,
                                                        sid, def_sid, gfp_flags, NULL, NULL);
}
#endif

"""


def _adapt_context_sid(text: str) -> str:
    # Only the exact raw blob reaches here. All four internal calls retain eight
    # arguments, including my_setprocattr's non-NULL outputs. This function has
    # no __nocfi; all other annotations and version guards remain untouched.
    if _PRIVATE_CONTEXT_SID in text or text.count(_CONTEXT_SID + "(") != 6:
        raise CompatibilityError("selinux_hide context-to-SID collision or call mismatch")
    updated = text.replace(_CONTEXT_SID + "(", _PRIVATE_CONTEXT_SID + "(")
    updated = updated.replace("SUSFS_EXPORT int " + _PRIVATE_CONTEXT_SID,
                              "static int " + _PRIVATE_CONTEXT_SID)
    # Insert after the private prototype. There is no unused static wrapper or
    # new exported symbol when SUSFS is disabled.
    marker = "SUSFS_EXPORT int security_sid_to_context_with_policy("
    return updated.replace(marker, _SIXARG_WRAPPER + marker, 1)


def _linkage_text(text: str) -> tuple[str, str]:
    form = LINKAGE_FORMS.get(hashlib.sha256(text.encode("utf-8")).hexdigest())
    if form is None:
        raise CompatibilityError("selinux_hide linkage source is unknown, partial, or ambiguous")
    if form == "conditional-eightarg":
        updated = _adapt_context_sid(text)
        if LINKAGE_FORMS.get(hashlib.sha256(updated.encode("utf-8")).hexdigest()) != "conditional-sixarg":
            raise CompatibilityError("selinux_hide six-argument ABI transformation mismatch")
        return form, updated
    if form != "legacy":
        return form, text
    # Exactly the shared static.patch's three declaration changes. Definitions
    # in this legacy pershoot blob already have external linkage.
    updated = text
    for signature, continuation in (
        ("int security_context_to_sid_with_policy", "u32 *sid, u32 def_sid, gfp_t gfp_flags);"),
        ("int security_sid_to_context_with_policy", "u32 *scontext_len);"),
        ("void security_compute_av_user_with_policy", "struct av_decision *avd);"),
    ):
        updated = updated.replace("static " + signature, signature, 1)
        indent = 47 if signature.startswith("int") else 49
        updated = updated.replace(" " * indent + continuation,
                                  " " * (indent - 7) + continuation, 1)
    if LINKAGE_FORMS.get(hashlib.sha256(updated.encode("utf-8")).hexdigest()) != "legacy-patched":
        raise CompatibilityError("selinux_hide legacy linkage transformation mismatch")
    return form, updated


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


def rewrite(path: pathlib.Path, *, linkage: bool = False) -> str:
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
        if linkage:
            form, result = _linkage_text(text)
        else:
            form = _declaration_form(text)
            result = _rewrite_text(text, form)
        updated = result.encode("utf-8")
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
    args = sys.argv[1:]
    linkage = args[:1] == ["--linkage"]
    if linkage:
        args = args[1:]
    if len(args) != 1:
        raise SystemExit(f"usage: {sys.argv[0]} [--linkage] SELINUX_HIDE_C")
    print(rewrite(pathlib.Path(args[0]), linkage=linkage))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
