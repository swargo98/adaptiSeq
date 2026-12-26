"""Thin ``wget`` wrappers used for all metadata / discovery network I/O.

Every metadata file, GEO lookup, GSA search, key file, and md5 list in iseq is
fetched by shelling to ``wget`` with specific flags, user-agents, and POST
bodies. To guarantee byte-for-byte parity (acceptance criterion 3) adaptiSeq
issues the *same* ``wget`` invocations rather than reimplementing the HTTP. This
keeps ``requests`` out of the hard dependency set as the spec allows.

Sequence-data bytes do **not** go through here — those go through the engine
seam (``engine/classic.py``), which is the single place Part 2 replaces.
"""

from __future__ import annotations

import os
import subprocess
import uuid
from pathlib import Path
from typing import List, Optional

USER_AGENT_MOZILLA = "Mozilla/5.0"
# wget by itself waits 15 minutes for a silent server and tries 20 times, about five hours
# per question. A healthy ENA portal has taken up to 45 s to start answering.
READ_TIMEOUT_S = 180
TRIES = 3


def _limits(read_s: int, tries: int) -> List[str]:
    return ["--dns-timeout=30", "--connect-timeout=30", f"--read-timeout={read_s}",
            f"--tries={tries}"]


def _run(cmd: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


def _throttle(url: str) -> None:
    """Consult the per-endpoint resolution rate limiters (no-op unless active)."""
    try:
        from . import ratelimits

        ratelimits.throttle(url)
    except Exception:
        pass


def wget_to_file(
    url: str,
    out_path,
    *,
    user_agent: Optional[str] = None,
    post_data: Optional[str] = None,
    cont: bool = False,
    quiet: bool = True,
    tries: int = TRIES,
) -> int:
    """Download ``url`` to ``out_path``.

    ``--quiet`` is the norm for metadata. Returns wget's exit code (the caller
    decides what an empty file means, inspecting the file afterwards rather than
    relying on wget's status). ``tries=1`` is for callers that retry themselves.
    """
    _throttle(url)
    cmd = ["wget"] + _limits(READ_TIMEOUT_S, tries)
    if cont:
        cmd.append("-c")
    if user_agent:
        cmd.append(f"--user-agent={user_agent}")
    if post_data is not None:
        cmd.append(f"--post-data={post_data}")
    if quiet:
        cmd.append("--quiet")
    cmd += [url, "-O", str(out_path)]
    return _run(cmd).returncode


def fetch_whole(fetch, url: str, out_path, **kw) -> bool:
    """``fetch(url, file, **kw)`` (a :func:`wget_to_file`) that leaves ``out_path`` either
    complete or untouched. ``wget -O`` makes the file before it has any data, so a failed
    request left an empty or cut file, which later runs took for the real one."""
    out = Path(out_path)
    tmp = out.with_name(f".{out.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        rc = fetch(url, tmp, **kw)
        if rc or not tmp.is_file() or tmp.stat().st_size == 0:
            return False
        os.replace(tmp, out)
        return True
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def wget_capture(url: str, *, user_agent: Optional[str] = None) -> str:
    """Equivalent of ``wget -qO- URL`` — return the body as text."""
    _throttle(url)
    cmd = ["wget"] + _limits(READ_TIMEOUT_S, TRIES) + ["-qO-"]
    if user_agent:
        cmd.append(f"--user-agent={user_agent}")
    cmd.append(url)
    return _run(cmd).stdout


def wget_spider_size(url: str, *, ftp: bool, user_agent: Optional[str] = None) -> str:
    """Reproduce iseq's ``File size:`` probe.

    iseq runs, verbatim::

        wget [--user-agent=..] --spider URL 2>&1 | grep Length \\
            | awk '{printf "%.2fG", ($2/1024/1024/1024)}'   # https
        wget [--user-agent=..] --spider URL 2>&1 | grep SIZE  \\
            | awk '{printf "%.2fG", ($5/1024/1024/1024)}'    # ftp

    We run the same pipeline, so the string is the same. It is only shown to the user, so
    it must not hold up the download (one try, short timeouts), and the URL, which comes
    from the archive's table, is handed to the shell as an argument (``"$@"``), never as
    part of the command.
    """
    word, field = ("SIZE", 5) if ftp else ("Length", 2)
    pipeline = (
        f"wget \"$@\" 2>&1 | grep {word} "
        f"| awk '{{printf \"%.2fG\", (${field}/1024/1024/1024)}}'"
    )
    args = _limits(20, 1)
    if user_agent:
        args.append(f"--user-agent={user_agent}")
    result = subprocess.run(["bash", "-c", pipeline, "wget", *args, "--spider", url],
                            capture_output=True, text=True)
    return result.stdout.strip()


def file_nonempty(path) -> bool:
    try:
        return Path(path).stat().st_size > 0
    except OSError:
        return False
