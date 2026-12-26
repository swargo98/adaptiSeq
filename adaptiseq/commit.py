"""Run-level commit: staging, the per-Run manifest, and the per-Run lock.

A converted Run used to count as done when any of its ``.fastq.gz`` files existed,
and it was written to ``success.log`` before conversion even started. Now:

1. The converter writes into ``<outdir>/.adaptiseq/staging/<Run>.<attempt>/``, on
   the same filesystem as ``<outdir>``.
2. When every check has passed, each file is fsynced and renamed into ``<outdir>``.
3. ``<outdir>/.adaptiseq/runs/<Run>.json`` is written (temp file, fsync, rename,
   fsync of the directory). **This write is the commit.**
4. Only then is the Run appended to ``success.log``.

A Run is done only if its manifest exists, was written for the same output
request (the "contract"), and every file it lists exists with the recorded size.
Final-named files without a manifest are leftovers of a crash between steps 2
and 3, or output of adaptiSeq 0.1.15 and earlier. They are adopted (a manifest is
written for them, :func:`adopt`) only when :func:`adaptiseq.convert.check_legacy`
finds them complete; otherwise the Run is converted again and they are replaced.

The file names in ``<outdir>`` and the two logs stay as they were, so output
directories look the same as before apart from the hidden ``.adaptiseq`` folder.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import shutil
import socket
import time
import uuid
from pathlib import Path
from typing import Dict, Iterator, List, Optional

log = logging.getLogger("adaptiseq.commit")

STATE_DIR = ".adaptiseq"
MANIFEST_VERSION = 1


def state_dir(workdir: Path) -> Path:
    return Path(workdir) / STATE_DIR


def manifest_path(workdir: Path, run: str) -> Path:
    return state_dir(workdir) / "runs" / f"{run}.json"


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _fsync_file(path: Path) -> None:
    with open(path, "rb") as fh:
        os.fsync(fh.fileno())


# ---------------------------------------------------------------- lock + staging

def flock(fd: int) -> bool:
    """Lock an open file for this process, waiting until it is free (released when the file
    is closed). False where the file system has no locks (Lustre mounted without ``flock``,
    some network drives): going on without one is right there, since the lock only matters
    when two adaptiSeq processes share a folder."""
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return True
    except OSError as exc:
        log.debug("no file locks here: %s", exc)
        return False


@contextlib.contextmanager
def run_lock(workdir: Path, run: str) -> Iterator[bool]:
    """Hold an exclusive lock on ``run`` for this process (blocks until free). Yields
    False when the file system has no locks (see :func:`flock`).

    Two adaptiSeq processes writing into one output directory would otherwise
    convert the same Run at the same time and delete each other's staging.
    """
    locks = state_dir(workdir) / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    with open(locks / f"{run}.lock", "a") as fh:
        yield flock(fh.fileno())      # closing the file releases the lock


def new_staging(workdir: Path, run: str, alone: bool = True) -> Path:
    """Create a fresh, empty staging directory for one attempt at ``run``.

    Call under :func:`run_lock`: staging left by earlier attempts at the same Run
    (a crash, a kill) is removed first, since no one else can be using it. That is not
    known when the lock could not be had (``alone=False``); it is then left.
    """
    # Absolute: tools run with the staging directory as their working directory,
    # and the CLI passes ``-o`` through as given (often a relative path).
    root = state_dir(Path(workdir).resolve()) / "staging"
    root.mkdir(parents=True, exist_ok=True)
    for old in root.glob(f"{run}.*") if alone else ():
        if old.is_dir() and old.name.split(".", 1)[0] == run:
            shutil.rmtree(old, ignore_errors=True)
    path = root / f"{run}.{uuid.uuid4().hex[:12]}"
    path.mkdir()
    return path


def clean_staging(workdir: Path) -> None:
    """Delete the half-converted files of killed runs. :func:`new_staging` does it when the
    same Run is converted again, which need not happen: its FASTQ may come from ENA the next
    time, and tens of gigabytes stayed in a hidden folder. A Run whose lock is taken is being
    converted right now and is left alone."""
    root = state_dir(workdir) / "staging"
    for old in (sorted(root.iterdir()) if root.is_dir() else ()):
        lock = state_dir(workdir) / "locks" / f"{old.name.split('.', 1)[0]}.lock"
        try:
            with open(lock, "a") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.rmtree(old, ignore_errors=True)
        except OSError:        # taken, or no locks on this file system
            continue


def remove_staging(path: Optional[Path]) -> None:
    if path is not None:
        shutil.rmtree(path, ignore_errors=True)


# ---------------------------------------------------------------- commit / check

def _write_manifest(workdir: Path, run: str, outputs: List[Dict], record: Dict) -> Path:
    """Atomically write ``run``'s manifest: temp file, fsync, rename, fsync of the
    directory. This write is the commit."""
    data = dict(record)
    data.update(
        version=MANIFEST_VERSION,
        run=run,
        outputs=outputs,
        committed_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        host=socket.gethostname(),
    )
    mpath = manifest_path(workdir, run)
    mpath.parent.mkdir(parents=True, exist_ok=True)
    tmp = mpath.with_name(f".{mpath.name}.{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp, "w") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, mpath)
    _fsync_dir(mpath.parent)
    return mpath


def commit(
    workdir: Path,
    run: str,
    staging: Path,
    files: List[str],
    record: Dict,
) -> Path:
    """Move ``files`` from ``staging`` into ``workdir`` and write the manifest.

    ``record`` is stored in the manifest as is (contract, tool, arguments ...);
    the outputs and their sizes are added here. Returns the manifest path.
    """
    workdir = Path(workdir)
    outputs = []
    for name in files:
        src = staging / name
        _fsync_file(src)
        outputs.append({"name": name, "size": src.stat().st_size})
    for name in files:
        os.replace(staging / name, workdir / name)
    _fsync_dir(workdir)
    return _write_manifest(workdir, run, outputs, record)


def adopt(workdir: Path, run: str, files: List[str], record: Dict) -> Path:
    """Write a manifest for files that are already in ``workdir`` and nothing
    else: output of adaptiSeq 0.1.15 and earlier that passed
    :func:`adaptiseq.convert.check_legacy`. No file is moved."""
    workdir = Path(workdir)
    outputs = []
    for name in files:
        _fsync_file(workdir / name)
        outputs.append({"name": name, "size": (workdir / name).stat().st_size})
    return _write_manifest(workdir, run, outputs, record)


def read_manifest(workdir: Path, run: str) -> Optional[Dict]:
    try:
        with open(manifest_path(workdir, run)) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def is_committed(workdir: Path, run: str, contract: Dict) -> bool:
    """True when ``run`` was committed for ``contract`` and its files are intact
    (present, with the sizes the manifest recorded)."""
    data = read_manifest(workdir, run)
    if not data or data.get("contract") != contract:
        return False
    outputs = data.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        return False
    for out in outputs:
        try:
            if (Path(workdir) / out["name"]).stat().st_size != out["size"]:
                return False
        except (OSError, KeyError, TypeError):
            return False
    return True


def forget(workdir: Path, run: str) -> None:
    """Drop ``run``'s manifest (its outputs no longer match a commit)."""
    try:
        manifest_path(workdir, run).unlink()
    except FileNotFoundError:
        pass
