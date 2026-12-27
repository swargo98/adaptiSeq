"""Command-line interface — a thin wrapper over the library API.

Mirrors iseq's flags, help, and version. All real work is delegated to
:mod:`adaptiseq.core`; this layer only parses arguments, runs the tool preflight,
installs the coloured :class:`AnsiReporter`, and maps typed exceptions onto the
exact ``Error`` / ``How to solve?`` two-line format with exit code 1.
"""

from __future__ import annotations

import argparse
import contextlib
import signal
import sys
import threading
from pathlib import Path
from typing import List, Optional

from . import core
from .console import (
    AnsiReporter,
    blue_bold,
    green_bold,
    red_bold,
    yellow_bold,
)
from .errors import AdaptiSeqError, PreflightError
from .options import CONTROLLERS, Options, load_accessions, resolve_output_dir
from .preflight import check_software, render_preflight_error
from .routing import check_merge_guard

from . import __version__

VERSION = f"adaptiSeq {__version__}"

USAGE = """\
Usage:
  adaptiseq -i accession [options]

Accepted accession formats:
    1.    Projects: PRJEB, PRJNA, PRJDB, PRJC, GSE
    2.     Studies: ERP, DRP, SRP, CRA
    3.  BioSamples: SAMD, SAME, SAMN, SAMC
    4.     Samples: ERS, DRS, SRS, GSM
    5. Experiments: ERX, DRX, SRX, CRX
    6.        Runs: ERR, DRR, SRR, CRR
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="adaptiseq",
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "adaptiSeq: download sequencing data and metadata for each Run from "
            "[GSA, SRA, ENA or DDBJ] databases.\n\n" + USAGE
        ),
    )
    g = p.add_argument_group("options")
    g.add_argument("-i", "--input", metavar="[text|file]",
                   help="Single accession or a file containing multiple accessions "
                        "(one per line).")
    g.add_argument("-m", "--metadata", action="store_true",
                   help="Skip the sequencing data downloads and only fetch metadata.")
    g.add_argument("-g", "--gzip", action="store_true",
                   help="Download FASTQ files in gzip format directly (*.fastq.gz).")
    g.add_argument("-q", "--fastq", action="store_true",
                   help="Convert SRA files to FASTQ format.")
    g.add_argument("-t", "--threads", metavar="int", default="8",
                   help="Threads for SRA->FASTQ / compression (default: 8).")
    g.add_argument("-e", "--merge", metavar="[ex|sa|st]",
                   help="Merge fastq files per Experiment/Sample/Study.")
    g.add_argument("-d", "--database", metavar="[ena|sra]",
                   help="Force database for SRA data (default: auto-detect).")
    g.add_argument("--no-sra-fallback", action="store_true", dest="no_sra_fallback",
                   help="Fail an accession instead of downloading it from NCBI SRA "
                        "when ENA has no usable metadata or file for it, so every "
                        "file can be checked against ENA's md5.")
    g.add_argument("-p", "--parallel", metavar="int",
                   help="axel connection count for parallel download, e.g. -p 10.")
    g.add_argument("-a", "--aspera", action="store_true",
                   help="Use Aspera (ascp); GSA/ENA only.")
    g.add_argument("-s", "--speed", metavar="int", default="1000",
                   help="Download speed limit in MB/s (default: 1000).")
    g.add_argument("-k", "--skip-md5", action="store_true", dest="skip_md5",
                   help="Skip the md5 check for downloaded files.")
    g.add_argument("-r", "--protocol", metavar="[ftp|https]",
                   help="ENA transport for the segmented engine (default: auto, "
                        "HTTPS-first). Pass 'ftp' or 'https' to force one.")
    g.add_argument("-Q", "--quiet", action="store_true",
                   help="Suppress download progress bars.")
    g.add_argument("-o", "--output", metavar="text",
                   help="Output directory (created if missing; default: cwd).")
    g.add_argument("--engine", metavar="[segmented|classic]", default="segmented",
                   help="Download engine (default: segmented). 'classic' is the "
                        "opt-in wget/axel path; the segmented engine never falls "
                        "back to classic -- a host that cannot serve ranges is "
                        "downloaded single-stream inside the segmented engine.")
    g.add_argument("--segment-size", metavar="int", default="512", dest="segment_size",
                   help="Segmented engine: target segment size in MB (default: 512).")
    g.add_argument("--max-segments", metavar="int", default="8", dest="max_segments",
                   help="Segmented engine: max connections per file (default: 8).")
    g.add_argument("--max-conns-per-host", metavar="int", default=None,
                   dest="max_conns_per_host",
                   help="Per-host safety cap on concurrent connections "
                        "(default: auto = -j x --max-segments, i.e. it does not "
                        "truncate the requested concurrency; the circuit breaker "
                        "still lowers it on 429/503). Set a lower value to be "
                        "gentler on a host.")
    g.add_argument("-j", "--jobs", metavar="int", default=None,
                   help="Max worker-pool size for batch download (default: 20). "
                        "With --adaptive, the controller chooses how many of "
                        "these are active at once.")
    g.add_argument("--adaptive", dest="adaptive", action="store_true", default=True,
                   help="Enable adaptive concurrency (default: on; see "
                        "--controller).")
    g.add_argument("--no-adaptive", dest="adaptive", action="store_false",
                   help="Disable adaptivity: run all -j workers with no probing.")
    g.add_argument("--controller", metavar="name", default=None, dest="controller",
                   choices=list(CONTROLLERS),
                   help="Which adaptive controller runs with --adaptive: topdown "
                        "(default), bottomup (gradient optimizer), greedy (all "
                        "workers, backs off on 429/503), budget (all workers; "
                        "steers a per-host connection budget to use few "
                        "connections) or knee (all workers; finds the fewest "
                        "connections that give near-full speed).")
    g.add_argument("--probe-window", metavar="int", default="5", dest="probe_window",
                   help="Adaptive optimizer probe window in seconds (default: 5).")
    g.add_argument("--cc-penalty", metavar="float", default="1.01", dest="cc_penalty",
                   help="Worker-cost penalty K in score=throughput/K**workers "
                        "(default: 1.01).")
    g.add_argument("--meta-jobs", metavar="int", default="3", dest="meta_jobs",
                   help="Parallelism for metadata/URL resolution (default: 3), "
                        "bounded by per-endpoint rate limits.")
    g.add_argument("--aspera-efficiency", metavar="float", default="0.70",
                   dest="aspera_efficiency",
                   help="Adaptive Aspera: keep an added worker only if achieved "
                        "throughput >= this fraction of workers x single-worker "
                        "baseline (default: 0.70).")
    g.add_argument("--install-ascp", action="store_true", dest="install_ascp",
                   help="Install a current IBM Aspera ascp (SDK 1.1.9, ascp 4.4.8) into ~/.aspera/sdk, "
                        "after asking; ENA's Aspera server refuses older ones. Linux x86_64 and macOS "
                        "Apple silicon.")
    g.add_argument("--yes", action="store_true",
                   help="Answer yes to the question --install-ascp asks.")
    g.add_argument("--force", action="store_true",
                   help="With --install-ascp: reinstall even if a current ascp is already in ~/.aspera/sdk "
                        "(the old directory is kept as sdk.old.<time>).")
    g.add_argument("-h", "--help", action="store_true",
                   help="Show the help information.")
    g.add_argument("-v", "--version", action="store_true",
                   help="Show the program version.")
    return p


def _emit_error(reporter: AnsiReporter, message: str, solution: Optional[str]) -> None:
    reporter.error(f"{red_bold('Error')}: {message}")
    if solution:
        reporter.error(f"{green_bold('How to solve?')} {solution}")


def _install_ascp(args, reporter) -> int:
    """``--install-ascp``: fetch the pinned IBM Aspera SDK, after confirmation (``--yes`` confirms)."""
    from .ascp_install import install_ascp
    from .errors import AdaptiSeqError
    def say(message: str) -> None:
        reporter.info(message)
        sys.stdout.flush()        # keep the notice ahead of an error when both go to one redirected file
    try:
        install_ascp(assume_yes=args.yes, force=args.force, say=say)
    except AdaptiSeqError as exc:
        sys.stdout.flush()
        _emit_error(reporter, exc.message, exc.solution)
        return 1
    return 0


def _read_input(value: str) -> List[str]:
    """Single accession vs file-of-accessions (NOTES.md divergence #3)."""
    return load_accessions(value)


def _is_number(value: str) -> bool:
    return value.isascii() and value.isdigit()      # "\u00b2".isdigit() is true as well


def _validate_choice(label: str, flag: str, value: str, allowed, hints, reporter) -> str:
    low = value.lower()
    if low not in allowed:
        _emit_error(
            reporter,
            f"Invalid {label}: {value}",
            f'Please use {hints} for the "{flag}" option',
        )
        sys.exit(1)
    return low


@contextlib.contextmanager
def _terminate_like_ctrl_c():
    """Let SIGTERM (``kill``, a batch system ending a job) stop the run the way Ctrl-C
    does, so that unfinished files keep their progress and tools started here are stopped.
    Yields a list that holds the signal once it has arrived."""
    got: List[int] = []
    if threading.current_thread() is not threading.main_thread():
        yield got            # Python delivers signals to the main thread only
        return

    def handler(signum, _frame):
        got.append(signum)
        if signal.getsignal(signal.SIGINT) in (signal.SIG_IGN, signal.SIG_DFL, None):
            # Started with "&" in a script or with nohup: Ctrl-C is ignored there.
            raise KeyboardInterrupt
        signal.raise_signal(signal.SIGINT)

    previous = signal.signal(signal.SIGTERM, handler)
    try:
        yield got
    finally:
        signal.signal(signal.SIGTERM, previous if previous is not None else signal.SIG_DFL)


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    reporter = AnsiReporter()

    args, unknown = parser.parse_known_args(argv)

    if args.help:
        parser.print_help()
        return 0
    if args.version:
        print(VERSION)
        return 0
    if unknown:
        _emit_error(
            reporter, f"Invalid option: {unknown[0]}",
            f"Please remove {unknown[0]} option",
        )
        return 1

    if args.install_ascp:
        return _install_ascp(args, reporter)

    # --- -i required ---
    if not args.input:
        _emit_error(reporter, "No input provided",
                    'Please provide the input by "-i" option')
        return 1

    # --- engine handling (Part 2: segmented default, classic fallback) ---
    engine = args.engine.lower()
    if engine not in ("classic", "segmented"):
        _emit_error(reporter, f"Invalid engine: {args.engine}",
                    'Please use "segmented" or "classic" for the "--engine" option')
        return 1

    # --- value validation, mirroring iseq messages ---
    database = "auto"
    if args.database is not None:
        database = _validate_choice(
            "database", "-d", args.database, ("ena", "sra"),
            '"ena" or "sra"', reporter)
    # -r accepts ftp|https; when unspecified the engine auto-selects (HTTPS-first).
    protocol = "auto"
    if args.protocol is not None:
        protocol = _validate_choice(
            "protocol", "-r", args.protocol, ("ftp", "https"),
            '"ftp" or "https"', reporter)
    merge = None
    if args.merge is not None:
        merge = _validate_choice(
            "merge", "-e", args.merge, ("ex", "sa", "st"),
            '"ex", "sa", or "st"', reporter)

    def _posint(label: str, flag: str, value: str, default: int, hint: str) -> int:
        if value is None:
            return default
        if not _is_number(value) or int(value) <= 0:
            _emit_error(reporter, f"Invalid {label}: {value}", hint)
            sys.exit(1)
        return int(value)

    # iseq does not validate -t as a positive int (it passes it straight through);
    # we coerce leniently, defaulting to 8 on a non-integer (and on 0, which pigz refuses
    # after everything has been downloaded).
    threads = (int(args.threads) if _is_number(str(args.threads)) else 0) or 8
    speed = _posint(
        "speed", "-s", args.speed, 1000,
        'Please use a positive integer for the "-s" option, such as "-s 1000" '
        "means 1000 MB/s")
    parallel = 0
    if args.parallel is not None:
        parallel = _posint(
            "parallel", "-p", args.parallel, 0,
            'Please use a positive integer for the "-p" option')

    # Part 2 segmented-engine knobs.
    segment_size_mb = _posint(
        "segment-size", "--segment-size", args.segment_size, 512,
        'Please use a positive integer (MB) for the "--segment-size" option')
    max_segments = _posint(
        "max-segments", "--max-segments", args.max_segments, 8,
        'Please use a positive integer for the "--max-segments" option')
    # 0 -> Options derives jobs * max_segments (auto).
    max_conns_per_host = _posint(
        "max-conns-per-host", "--max-conns-per-host", args.max_conns_per_host, 0,
        'Please use a positive integer for the "--max-conns-per-host" option')

    # -p, --parallel becomes an alias that sets --max-segments on the segmented
    # engine (spec §7), keeping its original axel meaning on --engine classic.
    if parallel > 0 and engine == "segmented":
        max_segments = parallel
        reporter.info(
            f"{yellow_bold('Note')}: -p {parallel} on the segmented engine sets "
            f"--max-segments {parallel} (segment count), not axel connections"
        )

    # Part 3 adaptive/batch knobs.
    jobs_explicit = args.jobs is not None
    jobs = _posint("jobs", "-j", args.jobs if jobs_explicit else "20", 20,
                   'Please use a positive integer for the "-j" option')
    probe_window = _posint("probe-window", "--probe-window", args.probe_window, 5,
                           'Please use an integer >= 2 for the "--probe-window" option')
    if probe_window < 2:
        probe_window = 2
    meta_jobs = _posint("meta-jobs", "--meta-jobs", args.meta_jobs, 3,
                        'Please use a positive integer for the "--meta-jobs" option')
    try:
        cc_penalty = float(args.cc_penalty)
        if not 1.0 <= cc_penalty < float("inf"):
            raise ValueError
    except ValueError:
        _emit_error(reporter, f"Invalid cc-penalty: {args.cc_penalty}",
                    'Please use a float >= 1.0 for the "--cc-penalty" option')
        return 1
    try:
        aspera_efficiency = float(args.aspera_efficiency)
        if not (0.0 < aspera_efficiency <= 1.0):
            raise ValueError
    except ValueError:
        _emit_error(reporter, f"Invalid aspera-efficiency: {args.aspera_efficiency}",
                    'Please use a float in (0, 1] for the "--aspera-efficiency" option')
        return 1

    try:
        accessions = _read_input(args.input)
    except AdaptiSeqError as exc:
        _emit_error(reporter, exc.message, exc.solution)
        return 1

    # --- merge accession-type guards ---
    if merge is not None:
        try:
            check_merge_guard(merge, accessions)
        except AdaptiSeqError as exc:
            _emit_error(reporter, exc.message, exc.solution)
            return 1

    # --- aspera/parallel interaction notes (mirrors iseq) ---
    if args.aspera and parallel > 0:
        reporter.info(
            f"{yellow_bold('Note')}: -a and -p options were used at the same time, "
            "-a will be used first"
        )
    if args.aspera and database == "sra":
        _emit_error(reporter, "SRA database does not support Aspera download",
                    'Please remove -a option or switch to the ENA database by "-d ena"')
        return 1
    if args.no_sra_fallback and database == "sra":
        _emit_error(reporter, "--no-sra-fallback cannot be used with -d sra",
                    'Please remove one of them: "-d sra" downloads from SRA on purpose')
        return 1

    # --- preflight (needs-based; see NOTES.md divergence #4 / #P2.3) ---
    try:
        _cli_preflight(
            args.metadata, args.fastq, merge, parallel, engine,
            args.aspera, args.gzip, args.skip_md5,
        )
    except PreflightError as exc:
        reporter.error(render_preflight_error(exc))
        return 1

    # --- build options & output dir ---
    try:
        options = Options(
            metadata=args.metadata,
            gzip=args.gzip,
            fastq=args.fastq,
            threads=threads,
            merge=merge,
            database=database,
            no_sra_fallback=args.no_sra_fallback,
            parallel=parallel,
            aspera=args.aspera,
            speed=speed,
            skip_md5=args.skip_md5,
            protocol=protocol,
            quiet=args.quiet,
            output=args.output,
            engine=engine,
            segment_size=segment_size_mb * 1024 * 1024,
            max_segments=max_segments,
            max_conns_per_host=max_conns_per_host,
            jobs=jobs,
            jobs_explicit=jobs_explicit,
            adaptive=args.adaptive,
            probe_window=probe_window,
            cc_penalty=cc_penalty,
            controller=args.controller,
            meta_jobs=meta_jobs,
            aspera_efficiency=aspera_efficiency,
        )
        workdir = resolve_output_dir(args.output)
    except AdaptiSeqError as exc:
        _emit_error(reporter, exc.message, exc.solution)
        return 1
    except ValueError as exc:
        _emit_error(reporter, str(exc), None)
        return 1

    # --- run ---
    with _terminate_like_ctrl_c() as terminated:
        try:
            ctx = core.run(accessions, options, reporter=reporter, workdir=workdir)
        except AdaptiSeqError as exc:
            _emit_error(reporter, exc.message, exc.solution)
            return 1
        except OSError as exc:
            if exc.errno not in core.DISK_ERRORS:
                raise                   # not expected: show where it came from
            _emit_error(reporter, core.disk_message(exc),
                        "Solve this and run the same command again: finished Runs are "
                        "skipped and unfinished files continue where they stopped")
            return 1
        except KeyboardInterrupt:
            _emit_error(reporter, "Stopped before the end",
                        "Run the same command again: finished Runs are skipped and "
                        "unfinished files continue where they stopped")
            return 128 + (terminated[0] if terminated else signal.SIGINT)

    if ctx.failed:
        reporter.error(
            f"{red_bold('Error')}: Download failures detected. Please check "
            "\033[4mfail.log\033[0m for details."
        )
        reporter.error(
            f"{yellow_bold('Note:')} You can re-run the script to retry failed items."
        )
        return 1
    return 0


def _cli_preflight(
    metadata_only: bool,
    fastq: bool,
    merge,
    parallel: int,
    engine: str,
    aspera: bool,
    gzip: bool,
    skip_md5: bool,
) -> None:
    """Needs-based tool preflight (NOTES.md divergence #4, refined in §P2.3).

    The segmented engine fetches bytes itself (aiohttp/aioftp) and only needs
    ``wget`` for its classic fallback, so ``axel`` is required only on
    ``--engine classic`` with ``-p``. Integrity/convert tools are required only
    when the run will actually use them.
    """
    check_software("wget", "wget")
    if metadata_only:
        return
    # SRA integrity tools (skipped entirely with -k).
    if not skip_md5:
        check_software("md5sum", "coreutils")
        check_software("srapath", "sra-tools>=2.11.0")
        check_software("vdb-validate", "sra-tools")
    if gzip:
        check_software("pigz", "pigz")
    if aspera:
        check_software("ascp", "aspera-cli=4.14.0")
    if fastq or merge is not None:
        check_software("fasterq-dump", "sra-tools")
    if engine == "classic" and parallel > 0:
        check_software("axel", "axel")


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
