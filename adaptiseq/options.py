"""Run-time options and context.

Rather than scattering run state across globals (``gzip``, ``fastq``, ``database``,
``parallel`` ...), this module collects it into an explicit, typed
:class:`Options` object plus a :class:`RunContext` that carries the per-accession
mutable state (the current ``accession`` whose metadata file is being read, the
retry counter, the engine, the reporter, and the fail flag).

``database`` is deliberately mutable on the context: iseq flips it from ``auto``/
``ena`` to ``sra`` inside ``getSRAMetadata`` when ENA returns nothing, and the
download logic keys off that.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .console import NullReporter, Reporter


@dataclass
class Options:
    """Immutable user-supplied options, one per CLI/library invocation."""

    metadata: bool = False          # -m
    gzip: bool = False              # -g
    fastq: bool = False             # -q
    threads: int = 8               # -t
    merge: Optional[str] = None     # -e ex|sa|st  (None == off)
    database: str = "auto"         # -d ena|sra (auto-detect default)
    # --no-sra-fallback: fail an accession instead of fetching it from NCBI SRA
    # when ENA has no usable metadata or file for it (SRA-converted files cannot
    # be checked against ENA's md5).
    no_sra_fallback: bool = False
    parallel: int = 0              # -p (0 == use wget, >0 == axel -n parallel)
    aspera: bool = False            # -a
    speed: int = 1000              # -s MB/s
    skip_md5: bool = False          # -k
    protocol: str = "auto"         # -r ftp|https|auto (Part 2: auto prefers HTTPS)
    quiet: bool = False             # -Q
    output: Optional[str] = None    # -o
    engine: str = "segmented"      # --engine segmented|classic (Part 2: segmented default)

    # Part 2 segmented-engine knobs.
    segment_size: int = 512 * 1024 * 1024   # --segment-size (bytes; CLI takes MB)
    max_segments: int = 8                    # --max-segments (ceiling per file)
    # --max-conns-per-host: the per-host *safety* cap (the circuit breaker lowers
    # it on 429/503). ``0`` == auto: derive it from the concurrency the design
    # actually asks for, so it bounds misbehaviour without silently truncating the
    # intended plan. See __post_init__.
    max_conns_per_host: int = 0

    # Part 3 adaptive/batch knobs.
    jobs: int = 20                  # -j/--jobs (worker-pool size)
    # False when -j was not given (CLI) or jobs=None (API): the knee controller
    # may then grow the pool past 20 (it steers connections, not workers).
    jobs_explicit: bool = True
    adaptive: bool = True           # --adaptive/--no-adaptive
    probe_window: int = 5           # --probe-window (seconds)
    cc_penalty: float = 1.01        # --cc-penalty (K in throughput / K**workers)
    # --controller: which adaptive controller runs. None -> ASEQ_ADAPTIVE_MODE, then
    # "topdown". See CONTROLLERS below.
    controller: Optional[str] = None
    meta_jobs: int = 3              # --meta-jobs (parallel resolution)
    aspera_efficiency: float = 0.70 # --aspera-efficiency (keep-worker threshold)

    def __post_init__(self) -> None:
        if self.merge in (0, "0", ""):
            self.merge = None
        if self.merge is not None and self.merge not in ("ex", "sa", "st"):
            raise ValueError(f"Invalid merge: {self.merge}")
        if self.database not in ("auto", "ena", "sra"):
            raise ValueError(f"Invalid database: {self.database}")
        if self.no_sra_fallback and self.database == "sra":
            raise ValueError("no_sra_fallback conflicts with database='sra'")
        if self.protocol not in ("auto", "ftp", "https"):
            raise ValueError(f"Invalid protocol: {self.protocol}")
        if self.engine not in ("classic", "segmented"):
            raise ValueError(f"Invalid engine: {self.engine}")
        if self.parallel < 0:
            raise ValueError(f"Invalid parallel: {self.parallel}")
        if self.threads < 1:
            raise ValueError(f"Invalid threads: {self.threads}")
        if self.segment_size < 1:
            raise ValueError(f"Invalid segment_size: {self.segment_size}")
        if self.speed <= 0:
            raise ValueError(f"Invalid speed: {self.speed}")
        if self.max_segments < 1:
            raise ValueError(f"Invalid max_segments: {self.max_segments}")
        if self.jobs < 1:
            raise ValueError(f"Invalid jobs: {self.jobs}")
        # ``0`` == auto. The design is: one worker per in-flight file, each file
        # split into ``min(max_segments, max(1, size // segment_size))``
        # connections -- so the ceiling the user asked for is jobs * max_segments.
        # A fixed default (formerly 8) is a *process-wide* cap shared by every
        # worker, so with 8 segments/file it let exactly ONE large file transfer
        # at a time and made -j inert. Deriving it keeps HostGuard's real job --
        # bounding runaway/backing off on 429/503 -- without capping the plan
        # below what was requested. An explicit value is always honoured.
        if self.max_conns_per_host == 0:
            self.max_conns_per_host = self.jobs * self.max_segments
        if self.max_conns_per_host < 1:
            raise ValueError(f"Invalid max_conns_per_host: {self.max_conns_per_host}")
        if self.probe_window < 2:
            raise ValueError(f"Invalid probe_window: {self.probe_window}")
        if not 1.0 <= self.cc_penalty < float("inf"):      # (refuses NaN too)
            raise ValueError(f"Invalid cc_penalty: {self.cc_penalty}")
        if self.controller is not None and self.controller not in CONTROLLERS:
            raise ValueError(f"Invalid controller: {self.controller}")
        if self.meta_jobs < 1:
            raise ValueError(f"Invalid meta_jobs: {self.meta_jobs}")
        if not (0.0 < self.aspera_efficiency <= 1.0):
            raise ValueError(f"Invalid aspera_efficiency: {self.aspera_efficiency}")


# Adaptive controllers (--controller). topdown is the default; bottomup is the
# original gradient optimizer; greedy runs every worker and backs off on pushback;
# budget and knee steer a per-host connection budget (the fewest connections that
# give good speed).
CONTROLLERS = ("topdown", "bottomup", "budget", "greedy", "knee")

# The pool the knee controller may use when -j was not set: on ENA's many small
# files the sweep's best fixed -j was 32 to 64, above the default 20 workers.
KNEE_POOL = 64


def controller_mode(options: "Options") -> str:
    """The controller that runs: --controller, else ASEQ_ADAPTIVE_MODE, else topdown."""
    import os

    return (options.controller or os.environ.get("ASEQ_ADAPTIVE_MODE") or "topdown").lower()


@dataclass
class RunContext:
    """Per-run mutable execution state, threaded through the process loop."""

    options: Options
    reporter: Reporter = field(default_factory=NullReporter)
    workdir: Path = field(default_factory=Path.cwd)

    # The accession whose metadata file the download/merge logic reads; the
    # ``${accession}.metadata.*`` files are named after it.
    accession: str = ""

    # ``database`` is mutated to "sra" when ENA returns no rows. We keep the
    # user's choice in options and the effective value here.
    database: str = "auto"

    # Per-Run retry counter. Reset per Run (see NOTES.md decision #2).
    retry_count: int = 1

    # Set when any Run ultimately fails (drives the failure flag / non-zero exit).
    failed: bool = False

    engine: object = None  # set to a ClassicEngine; typed loosely to avoid cycles

    # md5 digests the batch phase already computed: path -> ((size, mtime_ns), md5).
    # The per-Run check reuses a digest only while the file is unchanged.
    verified_md5: dict = field(default_factory=dict)

    # Files the parallel phase gave up on, and the Runs/files this invocation put in
    # fail.log. A file of either kind may be on disk but incomplete (classic wget and
    # ascp write to the final name), so its presence alone proves nothing.
    batch_failed: set = field(default_factory=set)
    failed_ids: set = field(default_factory=set)

    def __post_init__(self) -> None:
        self.database = self.options.database

    def record_failure(self, token: str) -> None:
        """Put ``token`` (a Run or a file name) in fail.log and fail this invocation."""
        from .logs import mark_fail

        self.failed = True
        self.failed_ids.add(token)
        try:
            mark_fail(self.workdir, token)
        except OSError as exc:      # a full disk: still go on, and still exit 1
            self.reporter.error(f"could not write {token} to fail.log: {exc}")

    def path(self, name: str) -> Path:
        """Resolve a filename relative to the working directory."""
        return self.workdir / name

    def metadata_tsv(self, accession: Optional[str] = None) -> Path:
        return self.path(f"{accession or self.accession}.metadata.tsv")

    def metadata_csv(self, accession: Optional[str] = None) -> Path:
        return self.path(f"{accession or self.accession}.metadata.csv")


def load_accessions(value: str) -> list:
    """Expand an ``-i`` value into a list of accessions.

    A single accession passes through; a path to an existing file is read one
    accession per line. Blank lines and the spaces around an accession are dropped,
    and so is the byte-order mark that Windows editors may put at the start.
    Shared by the CLI and the library ``fetch`` so both treat a file of
    accessions identically (NOTES.md divergence #3).
    """
    from .errors import AdaptiSeqError

    path = Path(value)
    try:
        is_file = path.is_file()
    except OSError:          # too long for a file name: not a file, then
        is_file = False
    if is_file:
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise AdaptiSeqError(f"{value} cannot be read: {exc.strerror}",
                                 "Please check the permissions of the file") from exc
        utf16 = data.startswith((b"\xff\xfe", b"\xfe\xff"))
        text = data.decode("utf-16" if utf16 else "utf-8-sig", errors="replace")
        found = [line.strip() for line in text.splitlines() if line.strip()]
        if not found:
            # An empty list used to end with exit code 0, like a finished download.
            raise AdaptiSeqError(f"{value} lists no accession",
                                 "Please put one accession on each line of the file")
        return found
    return [value.strip()]


def resolve_output_dir(output: Optional[str]) -> Path:
    """Mirror the ``-o`` handling: create if missing, must be writable, cd into it."""
    if output is None:
        return Path.cwd()
    from .errors import AdaptiSeqError

    out = Path(output)
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise AdaptiSeqError(
            f"The output directory {output} cannot be made: {exc.strerror}",
            "Please choose another directory for the -o option",
        ) from exc
    if not os.access(out, os.W_OK):
        raise AdaptiSeqError(
            "The output directory is not writable",
            "Please check the write permission of the output directory",
        )
    return out
