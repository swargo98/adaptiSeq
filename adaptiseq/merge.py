"""FASTQ merging — after iseq's ``mergeSRArun`` / ``mergeGSArun``.

File names and the general scheme are iseq's (Section 3.7): one Run is "renamed" with
symlinks (so the original is not re-downloaded), several Runs are concatenated in the
order of the metadata table, and a finished merge is not repeated.

What differs from iseq is which files take part. iseq looks at the first Run only and
derives every name from it. Here the files of *every* Run are looked up first:

* IDs are compared as whole IDs (``SRX100001`` does not collect ``SRX1000012``'s Runs);
* unpaired reads (``<Run>.fastq``, next to ``_1``/``_2``) go to ``<ID>.fastq``, and single-
  and paired-end Runs of one Sample or Study are kept apart the same way;
* if a Run is missing or incomplete, its Experiment is not merged at all. The others are,
  and a :class:`MergeError` that names what was left out is raised at the end;
* a merge that stopped half way is completed by the next one.
"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from . import commit, integrity
from .accession import _uniq_adjacent, csv_fields, has_id, read_table, rows_with
from .console import bright_yellow, green
from .errors import MergeError
from .options import RunContext
from .outputs import gsa_save_name

_RE_SRX = re.compile(r"[EDS]RX[0-9]+")
_RE_SAM = re.compile(r"SAM[EDN][A-Z]*[0-9]+")
_RE_PRJ = re.compile(r"PRJ[EDN][A-Z][0-9]+")
_RE_CRX = re.compile(r"CRX[0-9]+")
_RE_SAMC = re.compile(r"SAMC[0-9]+")
_RE_PRJC = re.compile(r"PRJC[A-Z][0-9]+")
_RE_FQGZ = re.compile(r"[fastq|fq].gz")  # deliberately loose character class


def _sorted_uniq(values: List[str]) -> List[str]:
    return sorted(set(values))


def _ln_s(ctx: RunContext, src: str, dst: str) -> None:
    """``ln -s src dst`` in the working directory (no-op if dst already exists)."""
    try:
        os.symlink(src, ctx.path(dst))
    except FileExistsError:
        pass


def _cat(ctx: RunContext, inputs: List[str], output: str) -> None:
    """``cat inputs > output`` (binary concatenation in order).

    Written to a temporary name and renamed when complete: an existing merged
    file counts as "already merged", so a merge cut short (a kill, a full disk)
    must never leave one behind under the final name. The temporary name is this
    process's own: two processes that wrote into one file could leave zeros in it.
    """
    final = ctx.path(output)
    tmp = final.with_name(f".{final.name}.{uuid.uuid4().hex[:8]}.merging")
    try:
        with open(tmp, "wb") as out:
            for name in inputs:
                with open(ctx.path(name), "rb") as fh:
                    while True:
                        chunk = fh.read(1 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, final)
    except BaseException:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise


def _is_rename_link(path: Path, inputs: List[str]) -> bool:
    """True when ``path`` is the link that "renamed" one of ``inputs``, from the time the
    Experiment had a single Run."""
    return path.is_symlink() and os.readlink(path) in inputs


def _join(ctx: RunContext, experiment: str, targets: Dict[str, List[str]], note) -> None:
    """Concatenate each target's inputs; skip the targets that are there already. One
    process at a time: a second one waits, and then finds the work done."""
    with commit.run_lock(ctx.workdir, f"merge-{experiment}") as alone:
        for t in targets if alone else ():
            for old in ctx.workdir.glob(f".{t}.*merging"):      # left by a killed merge
                old.unlink(missing_ok=True)
        _join_locked(ctx, experiment, targets, note)


def _join_locked(ctx: RunContext, experiment: str, targets: Dict[str, List[str]],
                 note) -> None:
    present = [t for t, files in targets.items()
               if ctx.path(t).is_file() and not _is_rename_link(ctx.path(t), files)]
    wrong_size = [t for t in present if ctx.path(t).stat().st_size
                  != sum(ctx.path(f).stat().st_size for f in targets[t])]
    if len(present) == len(targets):
        ctx.reporter.info(f"{green('Note')}: {experiment} has been merged, skip")
        for t in wrong_size:
            ctx.reporter.info(
                f"{bright_yellow('Note')}: the size of {t} is not the sum of its "
                f"{len(targets[t])} file(s), so it holds something else. It is kept as it "
                "is; to merge again, delete it and repeat the command"
            )
        return
    # Some are there and some are not: an earlier merge was cut short. Keep the
    # finished ones and make the rest.
    for t, files in targets.items():
        if t in present and t not in wrong_size:
            continue
        note(ctx.reporter, files, t)
        _cat(ctx, files, t)


def _raise_problems(problems: List[str]) -> None:
    if problems:
        raise MergeError(
            "Not merged: " + "; ".join(problems),
            "Run the same command again to fetch what is missing; what is merged already "
            "is skipped",
        )


# ================================ mergeSRArun ===================================

_RE_RUN_FASTQ = re.compile(r"^([EDS]RR[0-9]+)((?:_[A-Za-z0-9]+)?)(\.fastq(?:\.gz)?)$")


def _fastq_on_disk(ctx: RunContext) -> Dict[Tuple[str, str], Dict[str, str]]:
    """``{(Run, extension): {suffix: file name}}``; the suffix is "", "_1", "_2" ..."""
    found: Dict[Tuple[str, str], Dict[str, str]] = {}
    for entry in sorted(p.name for p in ctx.workdir.iterdir() if p.is_file()):
        m = _RE_RUN_FASTQ.match(entry)
        if m:
            found.setdefault((m.group(1), m.group(3)), {})[m.group(2)] = entry
    return found


def _incomplete(ctx: RunContext, run: str, row: str, have: Dict[str, str], ext: str) -> str:
    """Why ``run``'s files cannot be merged; "" when they can."""
    if run in ctx.failed_ids:
        return f"{run} failed"
    if not have:
        return f"{run}{ext} can't be found"
    outputs = (commit.read_manifest(ctx.workdir, run) or {}).get("outputs")
    names = [str(o.get("name", "")) for o in outputs if isinstance(o, dict)] \
        if isinstance(outputs, list) else []
    names = [n for n in names if n.endswith(ext)]
    if not names and ext == ".fastq.gz" and ctx.database != "sra":
        names = integrity._gzip_fastq_files(ctx, run)        # ENA's own files
    lost = [n for n in names if n not in have.values()]
    if not names and "PAIRED" in row and len({"_1", "_2"} & set(have)) == 1:
        lost = [f"{run}{s}{ext}" for s in ("_1", "_2") if s not in have]
    return f"{', '.join(lost)} can't be found" if lost else ""


def _streams(have: Dict[str, Dict[str, str]]) -> Optional[Dict[str, List[str]]]:
    """Which files are joined with which: ``{suffix: [file of each Run]}``.

    Mates go with mates. Reads without a mate (the only file of a single-end Run, or the
    unpaired reads of a paired one) go to the output without a suffix. ``None`` when Runs
    are split differently (2 files and 3 files): ``_1`` need not mean the same there."""
    split = {tuple(s for s in files if s) for files in have.values()}
    if len(split) > 1:
        # A single-end Run's only file may be called <Run>_1; it is not a mate.
        split = {s for s in split if len(s) > 1}
        if len(split) > 1:
            return None
        have = {run: {"": next(iter(files.values()))} if len(files) == 1 else files
                for run, files in have.items()}
        if any(len([s for s in files if s]) == 1 for files in have.values()):
            return None              # <Run> and <Run>_1 next to a paired Run
    out: Dict[str, List[str]] = {}
    for files in have.values():
        for suffix, name in files.items():
            out.setdefault(suffix, []).append(name)
    return dict(sorted(out.items()))


def merge_sra_run(ctx: RunContext, metadata_path: Path) -> None:
    """``mergeSRArun``: merge an SRA Experiment/Sample/Study's Runs."""
    opts = ctx.options
    reporter = ctx.reporter
    text = read_table(metadata_path)
    body = "\n".join(text.splitlines()[1:])
    pattern = {"ex": _RE_SRX, "sa": _RE_SAM}.get(opts.merge, _RE_PRJ)
    on_disk = _fastq_on_disk(ctx)
    problems: List[str] = []

    for experiment in _sorted_uniq(pattern.findall(text)):
        rows: Dict[str, str] = {}
        for ln in rows_with(body, experiment):
            rows.setdefault(ln.split("\t")[0], ln)
        rows.pop("", None)
        if not rows:
            continue

        ext = ".fastq"
        if opts.gzip and (any((r, ".fastq.gz") in on_disk for r in rows)
                          or not any((r, ".fastq") in on_disk for r in rows)):
            ext = ".fastq.gz"
        have = {r: on_disk.get((r, ext), {}) for r in rows}

        lost = [why for r, row in rows.items()
                if (why := _incomplete(ctx, r, row, have[r], ext))]
        streams = None if lost else _streams(have)
        if streams is None:
            done = ctx.path(f"{experiment}{ext}").is_file() or all(
                ctx.path(f"{experiment}{s}{ext}").is_file() for s in ("_1", "_2"))
            if done:         # the Runs may have been removed after the merge
                reporter.info(f"{green('Note')}: {experiment} has been merged, skip")
                continue
            why = "; ".join(lost) or "its Runs are split into different numbers of files"
            reporter.info(f"{bright_yellow('Note')}: {experiment} is not merged: {why}")
            problems.append(f"{experiment} ({why})")
        elif len(rows) == 1:
            _rename_single(ctx, experiment, next(iter(rows)), streams, ext)
        else:
            _join(ctx, experiment, {f"{experiment}{s}{ext}": f for s, f in streams.items()},
                  _note_merge)
    _raise_problems(problems)


def _rename_single(ctx: RunContext, experiment: str, run: str,
                   streams: Dict[str, List[str]], ext: str) -> None:
    """An Experiment with one Run: link ``<Experiment>…`` to each file the Run has."""
    for s in ("", "_1", "_2"):
        # Links to files the Run does not have, made by earlier versions.
        old = ctx.path(f"{experiment}{s}{ext}")
        if s not in streams and old.is_symlink() and not old.exists():
            old.unlink(missing_ok=True)
    links = {f"{experiment}{s}{ext}": files[0] for s, files in streams.items()}
    if all(ctx.path(t).exists() for t in links):
        ctx.reporter.info(f"{green('Note')}: {experiment} has been merged, skip")
        return
    ctx.reporter.info(
        f"{green('Note')}: {experiment} only has one run, rename {run} to "
        f"{' and '.join(links)}"
    )
    for target, name in links.items():
        _ln_s(ctx, name, target)


def _note_merge(reporter, files: List[str], output: str) -> None:
    listing = "\n".join(files)
    reporter.info(
        f"{green('Note')}: Those runs: \n{listing} \nwill be merged into "
        f"{output}, may take a while"
    )


# ================================ mergeGSArun ===================================

def merge_gsa_run(ctx: RunContext, metadata_path: Path) -> None:
    """``mergeGSArun``: merge a GSA Experiment/Sample/Study's Runs."""
    opts = ctx.options
    text = read_table(metadata_path)
    lines = text.splitlines()[1:]
    pattern = {"ex": _RE_CRX, "sa": _RE_SAMC}.get(opts.merge, _RE_PRJC)
    problems: List[str] = []

    for experiment in _sorted_uniq(pattern.findall(text)):
        matched = [ln for ln in lines if experiment in csv_fields(ln)] \
            or [ln for ln in lines if has_id(ln, experiment)]
        # {Run: {GSA's file name: name on disk}}
        runs: Dict[str, Dict[str, str]] = {}
        for ln in matched:
            crr = _field(ln, 1)
            for entry in _field(ln, 7).split("|"):
                name = _basename(entry)
                if crr and name:
                    runs.setdefault(crr, {})[name] = gsa_save_name(ctx.workdir, crr, name)
        if not runs:
            continue
        if len(runs) == 1:
            (crr, files), = runs.items()
            why = _merge_gsa_single(ctx, crr, files, experiment)
        else:
            why = _merge_gsa_multi(ctx, runs, experiment)
        if why:
            ctx.reporter.info(
                f"{bright_yellow('Note')}: {experiment} is not merged: {why}")
            problems.append(f"{experiment} ({why})")
    _raise_problems(problems)


def _field(line: str, n: int) -> str:
    """Field ``n`` (1-indexed) of a CSV line."""
    parts = csv_fields(line)
    return parts[n - 1] if len(parts) >= n else ""


def _basename(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def _prefix(name: str) -> str:
    """``awk -F'[._]' '{print $1}'`` — token before the first '.' or '_'."""
    return re.split(r"[._]", name)[0]


def _gsa_lost(ctx: RunContext, crr: str, files: Iterable[str]) -> List[str]:
    """Why files (names on disk) of ``crr`` cannot be used."""
    if crr in ctx.failed_ids:
        return [f"{crr} failed"]
    return [f"{f} failed" if f in ctx.failed_ids else f"{f} can't be found"
            for f in files if f in ctx.failed_ids or not ctx.path(f).is_file()]


def _merge_gsa_single(ctx: RunContext, crr: str, files: Dict[str, str],
                      experiment: str) -> str:
    """One Run: link each file under the Experiment's name. Returns what went wrong."""
    reporter = ctx.reporter
    prefixes = _uniq_adjacent([_prefix(f) for f in files])
    own = prefixes[0] == crr
    if not own:
        reporter.info(
            f"{green('Note')}: {experiment} only has one run ({crr}), however, the "
            f"prefix ({' '.join(prefixes)}) of the files are different, rename them:"
        )
    lost: List[str] = []
    for name, saved in files.items():
        renamed = f"{experiment}_{name}"
        if own and _prefix(name) == crr:
            renamed = name.replace(crr, experiment, 1)
        target = ctx.path(renamed)
        if target.is_symlink() and not target.exists():
            target.unlink(missing_ok=True)     # made for a file that never arrived
        problem = _gsa_lost(ctx, crr, [saved])
        if target.is_file() and not ctx.path(saved).is_file():
            reporter.info(
                f"{green('Note')}: {renamed} has been merged (here renamed), skip"
            )
        elif problem:
            lost.extend(problem)
        else:
            reporter.info(
                f"{green('Note')}: {experiment} only has one run {crr}, rename "
                f"{saved} to {renamed}" if own else
                f"{green('Note')}: Rename {saved} to {renamed}"
            )
            _ln_s(ctx, saved, renamed)
    return "; ".join(dict.fromkeys(lost))


def _merge_gsa_multi(ctx: RunContext, runs: Dict[str, Dict[str, str]],
                     experiment: str) -> str:
    """Several Runs: join their ``.fastq.gz``/``.fq.gz`` files. Returns what went wrong."""
    other = [saved for files in runs.values() for name, saved in files.items()
             if not _RE_FQGZ.search(name)]
    if other:
        listing = "\n".join(other)
        ctx.reporter.info(
            f"{bright_yellow('Note')}: Those files: \n{listing} \nwill not be "
            "merged, as they are not end with [fastq|fq].gz"
        )
    runs = {crr: fq for crr, files in runs.items()
            if (fq := {n: s for n, s in files.items() if _RE_FQGZ.search(n)})}
    if not runs:
        return ""
    targets = _gsa_targets(runs, experiment)
    if targets is None:
        counts = ", ".join(f"{crr}: {len(files)}" for crr, files in runs.items())
        return f"its Runs have different numbers of files ({counts})"
    lost = [why for crr, files in runs.items() for why in _gsa_lost(ctx, crr, files.values())]
    if lost:
        if all(ctx.path(t).is_file() for t in targets):
            ctx.reporter.info(f"{green('Note')}: {experiment} has been merged, skip")
            return ""
        return "; ".join(dict.fromkeys(lost))
    _join(ctx, experiment, targets, _note_merge_files)
    return ""


_RE_MATE = (re.compile(r"[._-](?:[RrFf]|read)([12])(?=[._-])"),    # _R1.  _f1.  _read2_
            re.compile(r"[._-]([12])(?=[._-])"))                    # _1.


def _mates_in_order(files: Dict[str, str]) -> Dict[str, str]:
    """The two files of a paired Run with mate 1 first, when their names say which is which;
    otherwise as GSA lists them."""
    if len(files) == 2:
        for pattern in _RE_MATE:
            mate = {(pattern.findall(name) or [""])[-1]: name for name in files}
            if set(mate) == {"1", "2"}:
                return {name: files[name] for name in (mate["1"], mate["2"])}
    return files


def _gsa_targets(runs: Dict[str, Dict[str, str]],
                 experiment: str) -> Optional[Dict[str, List[str]]]:
    """``{output name: [files on disk, one per Run]}``, or ``None`` when it cannot be told
    which files belong together."""
    # Names such as CRR123_f1.fastq.gz say which mate they are.
    if all(_prefix(n) == crr for crr, files in runs.items() for n in files):
        parts = {crr: {n[len(crr):]: s for n, s in files.items()}
                 for crr, files in runs.items()}
        paired = {tuple(sorted(p)) for p in parts.values() if len(p) > 1}
        single = {tuple(p) for p in parts.values() if len(p) == 1}
        clash = {s for p in paired for s in p} & {s for p in single for s in p}
        if len(paired) <= 1 and len(single) <= 1 and not clash:
            out: Dict[str, List[str]] = {}
            for p in parts.values():
                for suffix, saved in p.items():
                    out.setdefault(f"{experiment}{suffix}", []).append(saved)
            return out
    # Free names: the first file of each Run, then the second, as iseq does. GSA does not
    # always list mate 1 first, so the names decide where they can.
    if len({len(files) for files in runs.values()}) != 1:
        return None
    runs = {crr: _mates_in_order(files) for crr, files in runs.items()}
    first = next(iter(runs))
    out = {}
    for column in zip(*(files.items() for files in runs.values())):
        example = column[0][0]
        target = (example.replace(first, experiment, 1) if _prefix(example) == first
                  else f"{experiment}_{example}")
        out[target] = [saved for _, saved in column]
    return out


def _note_merge_files(reporter, files: List[str], output: str) -> None:
    listing = "\n".join(files)
    reporter.info(
        f"{green('Note')}: Those files: \n{listing} \nwill be merged into "
        f"{output}, may take a while"
    )
