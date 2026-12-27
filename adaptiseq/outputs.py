"""Which files belong to a Run in the output folder.

Two questions the parallel download phase and the per-Run loop must answer the same way:

* :func:`run_done` -- is a Run that ``success.log`` lists really done for *this* request?
  ``success.log`` has no format column, so a Run fetched with ``-g`` also looked done to a
  later ``-q`` or plain run, which then produced nothing and exited 0.
* :func:`gsa_save_name` -- under which name is a GSA file saved? Submitters choose GSA file
  names, and two Runs may both have an ``S1_R1.fq.gz``.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Callable, Dict, List, Tuple

from . import commit
from .logs import in_success
from .options import Options

_PARTS = ("", "_1", "_2", "_3", "_4")


def wanted_format(options: Options) -> str:
    """What the user asked for: ``fastq.gz`` (-g), ``fastq`` (-q, or -e alone) or ``sra``."""
    if options.gzip:
        return "fastq.gz"
    return "fastq" if options.fastq or options.merge is not None else "sra"


def run_done(workdir: Path, options: Options, run: str,
             listed: Callable[[], List[str]] = list) -> bool:
    """True when ``success.log`` lists ``run`` and nothing on disk contradicts it.

    ``listed()``: the ``.fastq.gz`` names ENA has for the Run (asked only when needed).

    A Run with no file left in the folder counts as done: the user has processed and moved
    the files, and ``success.log`` is there to skip it. It is *not* done when only another
    format is present (``.fastq.gz`` on disk, ``.fastq`` wanted and no ``.sra`` to convert),
    or when some of its FASTQ files are there and others are not.
    """
    if not in_success(workdir, run):
        return False
    workdir = Path(workdir)

    def has(ext: str) -> bool:
        return any((workdir / f"{run}{part}.{ext}").is_file() for part in _PARTS)

    want = wanted_format(options)
    if (workdir / run).is_file():
        return True                     # wanted itself, or converted from here
    if want == "sra":
        return not (has("fastq") or has("fastq.gz"))
    # Converted here: the manifest says which files there were. Fetched from ENA as they
    # are: ENA's table does (also when -g -q is asked for them later).
    outputs = (commit.read_manifest(workdir, run) or {}).get("outputs")
    made = [str(o.get("name")) for o in outputs if isinstance(o, dict)] \
        if isinstance(outputs, list) else []
    made = [n for n in made if n.endswith(f".{want}")]
    direct = options.gzip and not options.fastq and options.database != "sra"
    if want == "fastq.gz" and (direct or not made):
        there = [(workdir / name).is_file() for name in listed()]
        if any(there):
            return all(there)
    if has(want):
        return all((workdir / n).is_file() for n in made)
    return not has("fastq" if want == "fastq.gz" else "fastq.gz")


# ------------------------------------------------------------------ GSA file names

_NAMES = "gsa-names.json"
_names_lock = threading.Lock()
_names_cache: Dict[str, Tuple[int, int, Dict[str, str]]] = {}


def _read_names(path: Path) -> Dict[str, str]:
    try:
        st = path.stat()
        hit = _names_cache.get(str(path))
        if hit is not None and hit[:2] == (st.st_mtime_ns, st.st_size):
            return hit[2]
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    names = data if isinstance(data, dict) else {}
    _names_cache[str(path)] = (st.st_mtime_ns, st.st_size, names)
    return names


def gsa_save_name(workdir: Path, crr: str, name: str) -> str:
    """The name file ``name`` of Run ``crr`` is saved under: its own, unless another Run in
    this folder already uses it; then ``<crr>_<name>``.

    The first Run to use a name keeps it. That choice is recorded in
    ``.adaptiseq/gsa-names.json``, so every phase and every re-run gives the same answer.
    Names that start with their own Run ID cannot clash and are not recorded.
    """
    if not crr or re.match(rf"{re.escape(crr)}(?![0-9])", name):
        return name
    path = commit.state_dir(workdir) / _NAMES
    with _names_lock:
        owner = _read_names(path).get(name)
        if owner is None:
            with commit.run_lock(workdir, "gsa-names"):
                names = dict(_read_names(path))      # another process may have added some
                owner = names.setdefault(name, crr)
                if owner == crr:
                    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
                    tmp.write_text(json.dumps(names, indent=1, sort_keys=True) + "\n")
                    os.replace(tmp, path)
    return name if owner == crr else f"{crr}_{name}"
