"""The per-accession process loop.

This ties the modules together in order: metadata first, then the file-list
preview, then per-Run download + integrity + convert, then merge.
It is shared by the CLI and the library API (:func:`adaptiseq.fetch`). It never
prints colour directly — all output goes through ``ctx.reporter`` — and raises
typed exceptions instead of exiting (Section 6).
"""

from __future__ import annotations

import errno
import logging
import shutil
from pathlib import Path
from typing import List
from urllib.parse import urlsplit

from . import metadata as meta
from . import resolve, commit, integrity, convert, merge
from ._async import run_sync
from .accession import csv_fields, is_gsa, read_table
from .console import bright_red, bright_yellow, green, green_bold, red_bold
from .errors import AdaptiSeqError, MetadataError, PreflightError
from .engine import get_engine
from .logs import ensure_success_log, in_success, remove_from_fail, remove_from_success
from .options import Options, RunContext
from .outputs import gsa_save_name, run_done

log = logging.getLogger("adaptiseq.core")

# The disk, not the program: full, over quota, read-only, not ours to write.
DISK_ERRORS = {errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.EACCES, errno.EPERM}


def disk_message(exc: OSError) -> str:
    return f"{exc.strerror or exc}" + (f": {exc.filename}" if exc.filename else "")


def _check_file(path: Path) -> None:
    """``CheckFile``: error if missing or empty."""
    if not path.is_file():
        raise AdaptiSeqError(
            f"{path.name} is not exist", f"Please check the accession in {path.name}"
        )
    if path.stat().st_size == 0:
        raise AdaptiSeqError(
            f"{path.name} is empty", f"Please check the content in {path.name}"
        )


def process_accession(ctx: RunContext, accession: str) -> None:
    """Process a single accession end-to-end (GSA branch or SRA/ENA branch)."""
    ctx.accession = accession
    ctx.database = ctx.options.database  # reset per accession (ENA→SRA is per-run)
    if is_gsa(accession):
        _process_gsa(ctx, accession)
    else:
        _process_sra(ctx, accession)
    _finished_banner(ctx, accession)


def _report_failure(ctx: RunContext, token: str, exc: Exception, nxt: str) -> None:
    """Report ``exc``, record ``token`` in fail.log, and let the caller go on with the
    next one (``nxt``: "accession" or "Run")."""
    if isinstance(exc, AdaptiSeqError):
        ctx.reporter.error(f"{red_bold('Error')}: {exc.message}")
        if exc.solution:
            ctx.reporter.error(f"{green_bold('How to solve?')} {exc.solution}")
    else:
        # Not one of ours (a full disk, a bug): same rule for the list, but
        # keep the traceback in the log, because this one needs a look.
        log.error("unexpected error for %s", token, exc_info=exc)
        ctx.reporter.error(f"{red_bold('Error')}: {token}: {type(exc).__name__}: {exc}")
    ctx.reporter.info(
        f"{bright_yellow('Note')}: {token} failed, save it in fail.log "
        f"and continue with the next {nxt}"
    )
    ctx.record_failure(token)


def _each_run(ctx: RunContext, runs: List[str], process) -> None:
    """``process(run)`` for every Run of one accession. In a project, a Run that cannot
    be fetched is recorded and the others still get their turn; the error of an accession
    with a single Run, and a missing tool, go to the caller as before."""
    for run in runs:
        try:
            process(run)
        except PreflightError:
            raise
        except Exception as exc:
            if len(runs) == 1:
                raise
            _report_failure(ctx, run, exc, "Run")


# ================================ GSA branch ====================================

def _process_gsa(ctx: RunContext, accession: str) -> None:
    reporter = ctx.reporter
    opts = ctx.options
    csv = ctx.metadata_csv(accession)

    if meta.gsa_csv_has_rows(csv):
        reporter.info(
            f"{green('Note')}: {csv.name} exists, skip downloading metadata "
            f"for {accession}"
        )
    else:
        meta.get_gsa_metadata(ctx, accession)
        _check_file(csv)

    if opts.metadata:
        reporter.info(
            f"{green('Note')}: You choose to skip downloading GSA files (-m used), "
            f"only retrieve the metadata for each accession, see {csv.name}"
        )
        return

    _print_gsa_filelist(ctx, csv)
    reporter.info(
        f"{green('Note')}: Above Run will be downloaded. You can see the details "
        f"in {csv.name}"
    )

    csv_text = read_table(csv)
    csv_lines = csv_text.splitlines()
    crrs = meta.gsa_runs(csv_text)
    cra_list = resolve._uniq_adjacent(resolve._RE_CRA.findall(csv_text))
    if not crrs:
        # Never report "download finished" for an accession that resolved to
        # nothing (iSeq 1.9.9's GSA failure mode: exit 0 with no data).
        raise MetadataError(
            f"No GSA Run found for {accession} in {csv.name}",
            f"Remove {csv.name} and retry; GSA may have answered with a partial table",
        )

    def process(crr: str) -> None:
        ensure_success_log(ctx.workdir)
        ctx.failed_ids.discard(crr)
        filenames: List[str] = []
        for ln in csv_lines[1:]:
            if _csv_field(ln, 1) == crr:
                filenames.extend(
                    gsa_save_name(ctx.workdir, crr, p)
                    for p in _csv_field(ln, 5).split("|") if p
                )
        all_present = all(in_success(ctx.workdir, f) for f in filenames) and filenames
        if all_present:
            reporter.info(
                f"{green('Note')}: {crr} has been downloaded successfully, please "
                "check success.log for details. If you want to download it again, "
                f"please remove it from success.log (sed -i -E '/[[:space:]]{crr}([^A-Za-z0-9]|$)/d' success.log)"
            )
            for f in filenames:
                remove_from_fail(ctx.workdir, f)
        else:
            resolve.download_gsa(ctx, crr)

    _each_run(ctx, crrs, process)

    for cra in cra_list:
        md5 = ctx.path(f"{cra}.md5sum.txt")
        md5.unlink(missing_ok=True)

    if opts.merge is not None:
        reporter.info(
            f"{green('Note')}: All Runs have been downloaded, start to merge them"
        )
        merge.merge_gsa_run(ctx, csv)


# ================================ SRA branch ====================================

def _run_files_present(ctx: RunContext, srr: str) -> bool:
    """True when this run's expected files are already on disk, so Phase B can
    verify them in place instead of re-resolving and re-fetching over the network.

    The gzip/ENA path saves ``SRR[_n].fastq.gz`` parts, so the bare-``SRR`` file
    check only ever matched the ``.sra`` path — leaving batch-prefetched fastq
    runs to pay a full per-accession network resolution they did not need.
    """
    return all(ctx.path(f).is_file() for f in _expected_files(ctx, srr))


def _expected_files(ctx: RunContext, srr: str) -> List[str]:
    """The files ``download_sra`` saves for ``srr`` with these options."""
    opts = ctx.options
    if opts.gzip and not opts.fastq and ctx.database != "sra":
        files = integrity._gzip_fastq_files(ctx, srr)
        if files:
            return files
        # No ENA fastq.gz mirror: the Run was fetched as a .sra (see check_sra).
    return [srr]


def _fetch_unchecked(ctx: RunContext, srr: str) -> bool:
    """``-k``: get the Run's files without checking them. True when they were delivered.

    Without a check this is the only place a failed download can show, so the engine's
    answer counts, and a file already on disk is trusted only when nothing says it may be
    cut short (classic ``wget`` and ``ascp`` write to the final name)."""
    names = _expected_files(ctx, srr)
    trusted = ctx.options.engine != "classic" and not ctx.batch_failed.intersection(names)
    if trusted and _run_files_present(ctx, srr):
        return True
    return resolve.download_sra(ctx, srr) is not False and _run_files_present(ctx, srr)


def _fetch_again(ctx: RunContext, srr: str) -> None:
    """Say that a listed Run is fetched again, and take it off success.log first.

    ``ascp``, ``axel`` and classic ``wget`` write to the final name. If the program was
    killed now, a file cut short would be in the folder under a Run that success.log calls
    done, and the next run would skip it unchecked. Listed again when it is verified."""
    ctx.reporter.info(
        f"{green('Note')}: {srr} is in success.log, but the files asked for now "
        "are not all here (another format was fetched before, or some are gone); "
        "get them"
    )
    remove_from_success(ctx.workdir, srr)


def _fetch_again_listed(ctx: RunContext, tasks) -> None:
    """:func:`_fetch_again` for the Runs of a parallel download, before it starts. (GSA
    lists files, not Runs, and a listed GSA file is never a task.)"""
    for run in sorted({t.run for t in tasks if t.run and not is_gsa(t.accession)}):
        if in_success(ctx.workdir, run):
            _fetch_again(ctx, run)


def _process_run(ctx: RunContext, srr: str, defer: bool) -> None:
    """Fetch, check and convert one Run."""
    reporter = ctx.reporter
    opts = ctx.options
    ensure_success_log(ctx.workdir)
    ctx.failed_ids.discard(srr)      # a new try (the Run may be in two accessions)
    verified = None
    if run_done(ctx.workdir, opts, srr, lambda: integrity._gzip_fastq_files(ctx, srr)):
        reporter.info(
            f"{green('Note')}: {srr} has been downloaded successfully, please "
            "check success.log for details. If you want to download it again, "
            f"please remove it from success.log (sed -i -E '/[[:space:]]{srr}([^A-Za-z0-9]|$)/d' success.log)"
        )
        remove_from_fail(ctx.workdir, srr)
    else:
        if in_success(ctx.workdir, srr):
            _fetch_again(ctx, srr)
        if opts.skip_md5:
            if not _fetch_unchecked(ctx, srr):
                reporter.info(
                    bright_red(f"{srr} could not be downloaded, save Run ID in fail.log")
                )
                ctx.record_failure(srr)
                return
            reporter.info(
                f"{green('Note')}: Skip md5 check for {srr}, as -k option is used"
            )
        else:
            # Files already on disk (pre-fetched by the parallel batch phase, or a
            # resumed run) are verified (md5) without re-resolving/re-downloading;
            # check_sra's retry closure still re-downloads if a present file is bad.
            if not _run_files_present(ctx, srr):
                resolve.download_sra(ctx, srr)
            verified = integrity.check_sra(
                ctx, srr, lambda: resolve.download_sra(ctx, srr),
                defer_success=defer,
            )

    if verified is False:
        return  # already in fail.log; its .sra was removed
    # -k never writes success.log (iseq parity); a Run that was already
    # listed is not listed twice.
    converted = convert.maybe_convert(ctx, srr, record_success=not opts.skip_md5)
    if opts.skip_md5 and converted is not False:
        remove_from_fail(ctx.workdir, srr)   # delivered now; an earlier try may be there


def _process_sra(ctx: RunContext, accession: str) -> None:
    reporter = ctx.reporter
    opts = ctx.options
    tsv = ctx.metadata_tsv(accession)

    if meta.sra_table_usable(tsv, opts.no_sra_fallback):
        reporter.info(
            f"{green('Note')}: {tsv.name} exists, skip downloading metadata "
            f"for {accession}"
        )
    else:
        meta.get_sra_metadata(ctx, accession)
        _check_file(tsv)

    if opts.metadata:
        reporter.info(
            f"{green('Note')}: You choose to skip downloading SRA files (-m used), "
            f"only retrieve the metadata for each accession, see {tsv.name}"
        )
        return

    _print_sra_filelist(ctx, tsv)
    reporter.info(
        f"{green('Note')}: Above Run will be downloaded. You can see the details "
        f"in {tsv.name}"
    )

    srrs = list(dict.fromkeys(meta.table_runs(read_table(tsv)) or []))
    if not srrs:
        # Never report "download finished" for an accession that resolved to nothing.
        raise MetadataError(
            f"No Run found for {accession} in {tsv.name}",
            f"Remove {tsv.name} and retry; the archive may have answered with a "
            "partial table",
        )

    # With -q/-e/-g a verified .sra is converted before the Run counts as done:
    # success.log is then written by the conversion commit, not by the check.
    defer = convert.conversion_requested(ctx)
    _each_run(ctx, srrs, lambda srr: _process_run(ctx, srr, defer))

    if opts.merge is not None:
        reporter.info(
            f"{green('Note')}: All Runs have been downloaded, start to merge them"
        )
        merge.merge_sra_run(ctx, tsv)


# ================================ file-list previews ============================

def _csv_field(line: str, n: int) -> str:
    parts = csv_fields(line)
    return parts[n - 1] if len(parts) >= n else ""


def _to_float(value: str) -> float:
    """awk-style numeric coercion (non-numeric → 0)."""
    try:
        return float(value)
    except (ValueError, TypeError):
        return 0.0


def _print_gsa_filelist(ctx: RunContext, csv: Path) -> None:
    """The GSA file-list preview (field 5 = filenames, field 6 = sizes)."""
    lines = read_table(csv).splitlines()
    for ln in lines[1:]:
        filenames = _csv_field(ln, 5).split("|")
        sizes = _csv_field(ln, 6).split("|")
        out = ""
        for i, fname in enumerate(filenames):
            size = _to_float(sizes[i]) / (1024 * 1024 * 1024) if i < len(sizes) else 0.0
            out += f"      {fname} {size:.2f}G \t "
        ctx.reporter.info(out)


def _print_sra_filelist(ctx: RunContext, tsv: Path) -> None:
    """The SRA file-list preview, including the gzip vs sra column math."""
    opts = ctx.options
    text = read_table(tsv)
    lines = text.splitlines()
    fastq_link_present = bool(
        resolve._RE_FASTQLINK.search(text) and ".fastq.gz" in text
    )
    if opts.gzip and fastq_link_present and not opts.fastq:
        for ln in lines[1:]:
            cols = ln.split("\t")
            filenames = (cols[29] if len(cols) > 29 else "").split(";")
            sizes = (cols[27] if len(cols) > 27 else "").split(";")
            out = ""
            for i, fn in enumerate(filenames):
                ext = fn.split("/")[-1]
                size = _to_float(sizes[i]) / (1024 ** 3) if i < len(sizes) else 0.0
                out += f"      {ext} {size:.2f}G \t "
            ctx.reporter.info(out)
    else:
        for ln in lines[1:]:
            cols = ln.split("\t")
            col1 = cols[0] if cols else ""
            size7 = _to_float(cols[6]) / 1024 if len(cols) > 6 else 0.0
            size8 = _to_float(cols[7]) / 1024 if len(cols) > 7 else 0.0
            size39 = _to_float(cols[38]) / (1024 ** 3) if len(cols) > 38 else 0.0
            if size7 == 0 and size8 != 0:
                if "lite" in ln:
                    ctx.reporter.info(f"      {col1}\t>{size39:.2f}G")
                else:
                    ctx.reporter.info(f"      {col1}\t{size39:.2f}G")
            else:
                ctx.reporter.info(f"      {col1}\t{size8:.2f}G")


def _finished_banner(ctx: RunContext, accession: str) -> None:
    cols = shutil.get_terminal_size((80, 24)).columns
    total = (cols - len(accession) - 22) // 2
    eq = "=" * total if total > 0 else "="
    ctx.reporter.info(f"{eq}{accession} download finished{eq}")


# ================================ batch runner ==================================

def run(
    accessions: List[str],
    options: Options,
    reporter=None,
    workdir: Path = None,
) -> RunContext:
    """Run the full pipeline over a list of accessions. Returns the RunContext
    (``ctx.failed`` indicates whether any Run ultimately failed).

    Part 3: when the segmented engine is in use and we are actually downloading
    (not ``-m``), the SRA/ENA download is routed through the adaptive batch pool
    (parallel resolution + worker pool + gradient controller). Integrity,
    conversion, merge, and logs are then applied by the unchanged per-accession
    Part 1 loop over the already-downloaded files — so adaptivity changes only
    scheduling, never which bytes are written. GSA accessions and the classic
    engine use the sequential path unchanged.
    """
    from .console import NullReporter

    workdir = Path(workdir) if workdir is not None else Path.cwd()
    ctx = RunContext(
        options=options,
        reporter=reporter or NullReporter(),
        workdir=workdir,
    )
    ctx.engine = get_engine(options, workdir, ctx.reporter)
    commit.clean_staging(workdir)

    # A repeated accession (lists concatenated from several projects overlap) is processed once.
    # Resolved in parallel, two copies of the same accession wrote the same metadata file at the
    # same time; the loser read a half-written table and the Run was recorded in fail.log
    # although it had downloaded and verified.
    unique = list(dict.fromkeys(accessions))
    if len(unique) != len(accessions):
        ctx.reporter.info(
            f"{green('Note')}: {len(accessions) - len(unique)} repeated accession(s) in the "
            "list will be processed once"
        )
        accessions = unique

    if options.aspera and not options.metadata:
        # Part 5: parallel adaptive Aspera for ENA/SRA (GSA aspera, with its
        # Huawei-wins rule, stays on the sequential path).
        sra_accs = [a for a in accessions if not is_gsa(a)]
        if sra_accs:
            _aspera_download_phase(ctx, sra_accs)
    elif options.engine == "segmented" and not options.metadata:
        # GSA runs join the same pool (their links come from the run-info
        # table); the per-accession loop below then verifies them in place.
        if accessions:
            _batch_download_phase(ctx, list(accessions))

    for accession in accessions:
        ctx.retry_count = 1
        if len(accessions) == 1:
            process_accession(ctx, accession)
            continue
        # In a list, one accession that cannot be resolved or downloaded must not
        # stop the rest (iSeq runs each accession in a subshell for the same
        # reason). It is reported, recorded in fail.log, and the run exits 1.
        try:
            process_accession(ctx, accession)
        except Exception as exc:
            _report_failure(ctx, accession, exc, "accession")
    return ctx


def _strip_scheme(url: str) -> str:
    for s in ("https://", "http://", "ftp://"):
        if url.startswith(s):
            return url[len(s):]
    return url


def _worker_cap_label(jobs: int, n_tasks: int) -> str:
    """Describe the worker pool the run will actually build, since -j is only a
    ceiling and the pool is capped at one worker per file."""
    effective = min(jobs, n_tasks)
    if effective == jobs:
        return f"{effective} worker(s)"
    return f"{effective} worker(s) (configured max {jobs})"


def _aspera_download_phase(ctx: RunContext, sra_accs: List[str]) -> None:
    """Phase A for ``-a``: parallel-resolve and download ENA/SRA files with the
    adaptive Aspera pool (additive-increase + efficiency hysteresis). Phase B (the
    per-accession loop) then verifies/converts/merges; ``ascp`` resume makes its
    aspera re-touch of completed files a near no-op."""
    import asyncio

    from .aspera import AsperaBatchDownloader
    from .batch import resolve_all

    opts = ctx.options
    reporter = ctx.reporter
    tasks, unresolved = resolve_all(sra_accs, opts, ctx.workdir, meta_jobs=opts.meta_jobs)
    for acc in unresolved:
        reporter.error(f"{green('Note')}: could not resolve {acc} for aspera")
    _fetch_again_listed(ctx, tasks)
    # NCBI has no Aspera server: ascp took such a link for a local path and failed three
    # times per Run. Those files go through the ordinary pool, over HTTPS.
    other = [t for t in tasks if not _is_ena_url(t.url)]
    tasks = [t for t in tasks if _is_ena_url(t.url)]
    if other and opts.engine == "segmented":
        reporter.info(
            f"{bright_yellow('Note')}: SRA database does not support Aspera download, "
            f"switch to https for {len(other)} file(s)"
        )
        _run_pool(ctx, other)
    # Convert resolved URLs into ascp tasks (host/path form + db).
    for t in tasks:
        t.url = _strip_scheme(t.url)
        t.aspera_db = "ENA"
    if not tasks:
        return
    reporter.info(
        f"{green('Note')}: Aspera batch downloading {len(tasks)} file(s) with up to "
        f"{_worker_cap_label(opts.jobs, len(tasks))} "
        f"({'adaptive hysteresis' if opts.adaptive else 'fixed'} concurrency)"
    )

    def download_fn(task):
        return ctx.engine.fetch_aspera(task.url, task.aspera_db or "ENA")

    bd = AsperaBatchDownloader(download_fn, opts, ctx.workdir, reporter)
    ctx.batch_failed.update(run_sync(bd.run(tasks)) or ())
    controller = getattr(bd, "_controller", None)
    if controller is not None and controller.trajectory:
        traj = ", ".join(f"{w}w@{t:.0f}Mbps(eff{e:.2f})"
                         for w, t, e in controller.trajectory)
        reporter.info(f"{green('Note')}: aspera worker trajectory: {traj}")


def _is_ena_url(url: str) -> bool:
    host = urlsplit(url if "://" in url else "//" + url).hostname or ""
    return host.endswith("ebi.ac.uk")


def _non_ena_accessions(tasks) -> List[str]:
    """Accessions with a file resolved to a host outside ENA, i.e. the SRA
    fallback. Their converted FASTQ cannot be checked against ENA's md5."""
    out: List[str] = []
    for t in tasks:
        if is_gsa(t.accession):
            continue          # GSA is its own archive, not an SRA fallback
        if not _is_ena_url(t.url) and t.accession not in out:
            out.append(t.accession)
    return out


def _run_pool(ctx: RunContext, tasks) -> None:
    """Download ``tasks`` with the adaptive HTTP(S)/FTP pool."""
    from .batch import BatchDownloader

    bd = BatchDownloader(ctx.engine, ctx.options, ctx.workdir, ctx.reporter)
    ctx.batch_failed.update(run_sync(bd.run(tasks)) or ())
    ctx.verified_md5.update(getattr(bd, "verified", {}))
    controller = getattr(bd, "_controller", None)
    if controller is not None:
        summary = controller.summary()
        if summary:
            ctx.reporter.info(f"{green('Note')}: adaptive worker summary: {summary}")


def _batch_download_phase(ctx: RunContext, sra_accs: List[str]) -> None:
    """Phase A: parallel-resolve SRA/ENA accessions and adaptively batch-download
    their files. Phase B (integrity/convert/merge/logs) is the normal per-accession
    loop, which finds the files already present."""
    import asyncio

    from .batch import resolve_all

    opts = ctx.options
    reporter = ctx.reporter
    tasks, unresolved = resolve_all(
        sra_accs, opts, ctx.workdir, meta_jobs=opts.meta_jobs
    )
    for acc in unresolved:
        reporter.error(
            f"{green('Note')}: could not resolve {acc}; it will be retried "
            "sequentially"
        )
    if not tasks:
        return
    _fetch_again_listed(ctx, tasks)
    # The resolver runs on a NullReporter, so say here which accessions left ENA
    # (an explicit -d sra asks for that and needs no note).
    if opts.database != "sra":
        non_ena = _non_ena_accessions(tasks)
        if non_ena:
            shown = ", ".join(non_ena[:10]) + (" ..." if len(non_ena) > 10 else "")
            reporter.info(
                f"{bright_yellow('Note')}: {len(non_ena)} accession(s) had no usable "
                f"ENA metadata and will be downloaded from SRA: {shown}"
            )
    reporter.info(
        f"{green('Note')}: batch downloading {len(tasks)} file(s) across "
        f"{len(sra_accs)} accession(s) with up to "
        f"{_worker_cap_label(opts.jobs, len(tasks))} "
        f"({'adaptive' if opts.adaptive else 'fixed'} concurrency)"
    )
    _run_pool(ctx, tasks)
