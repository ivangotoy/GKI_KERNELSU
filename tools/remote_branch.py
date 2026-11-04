"""Resolve an exact remote Git branch for source review."""
import os
import re
import subprocess

HEX40 = re.compile(r"^[0-9a-f]{40}$")

class RemoteBranchError(RuntimeError):
    pass


def _run(command: list[str], *, timeout: int = 600) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/sbin:/usr/local/bin:/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GITHUB_TOKEN": "",
    }
    try:
        return subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            timeout=timeout,
            env=env,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        stderr = getattr(error, "stderr", b"") or b""
        detail = stderr.decode(errors="replace").strip()
        raise RemoteBranchError(
            f"command failed ({' '.join(command)}): {detail}"
        ) from error


def exact_remote_branch(url: str, ref: str) -> str:
    """Resolve one fully-qualified branch without consulting local Git refs."""
    if re.fullmatch(r"refs/heads/[0-9A-Za-z][0-9A-Za-z._/-]*", ref) is None:
        raise RemoteBranchError(f"remote branch ref is not exact: {ref}")
    response = _run(["git", "ls-remote", "--refs", url, ref]).stdout
    try:
        lines = response.decode("utf-8").splitlines()
    except UnicodeDecodeError as error:
        raise RemoteBranchError(
            f"exact remote branch response is malformed: {ref}"
        ) from error
    if len(lines) != 1:
        raise RemoteBranchError(
            f"exact remote branch response is absent or ambiguous: {ref}"
        )
    fields = lines[0].split()
    if len(fields) != 2 or fields[1] != ref or HEX40.fullmatch(fields[0]) is None:
        raise RemoteBranchError(
            f"exact remote branch response is malformed: {ref}"
        )
    return fields[0]
