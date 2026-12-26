"""The ``SegmentedEngine`` that plugs the segmented transport into the Part 1 seam.

Implements the exact same interface as :class:`ClassicEngine`
(``fetch(url, save_path) -> bool`` and ``fetch_aspera(...)``) so it is a drop-in
replacement at the single download call site. It owns transport selection
(spec §5.1): honour an explicit ``-r`` override, otherwise prefer the HTTPS mirror
and confirm cheaply with a per-host probe, falling back to native segmented FTP,
single-stream, or finally ``--engine classic``. It never emits a zero-byte or
truncated file — finalisation is atomic in the downloaders.

The engine only changes *how* bytes arrive, never *which* bytes: it may upgrade an
``ftp://H/path`` to ``https://H/path`` (same host, same file) but does not pick a
different URL, host, database, or path. Aspera is unchanged and bypasses this
engine entirely (delegated to the classic ``ascp`` path).
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

import aiohttp

from ..console import green
from .classic import ClassicEngine
from .ftp import FtpSegmentedDownloader, parse_ftp_url, probe_ftp
from .ratelimit import HostGuard, TokenBucket, host_of
from .segmented import ProbeError, SegmentedDownloader, new_session

log = logging.getLogger("adaptiseq.engine.seam")

# How long a transport chosen because HTTPS did not answer is kept for the host.
NO_ANSWER_KEEP_S = 60.0


def _to_https(url: str) -> str:
    """Same-host scheme upgrade ``ftp://H/path`` -> ``https://H/path``."""
    p = urlparse(url)
    netloc = p.netloc.rsplit("@", 1)[-1]
    path = p.path
    return f"https://{netloc}{path}"


class SegmentedEngine:
    """Segmented HTTP(S)/FTP engine with transport selection and classic fallback."""

    name = "segmented"

    def __init__(self, options, workdir, reporter=None):
        from ..console import NullReporter

        self.options = options
        self.workdir = Path(workdir)
        self.reporter = reporter or NullReporter()
        self._classic = ClassicEngine(options, workdir, reporter)
        # Per-host transport verdict cache (plain data, safe across event loops).
        self._verdict: Dict[str, str] = {}
        # Hosts whose verdict is provisional: host -> monotonic time it expires.
        self._verdict_until: Dict[str, float] = {}

    # --- the seam ---------------------------------------------------------------
    def fetch(self, url: str, save_path: str) -> bool:
        from .._async import run_sync

        try:
            return run_sync(self._fetch_one(url, save_path))
        except ProbeError as e:
            # The host gave no answer (refused, reset, timed out). That fails this
            # file, as in the batch pool: the caller verifies what is on disk and
            # retries. Raised from here, it stopped the whole list (0.1.12 to 0.1.16).
            log.warning("download failed for %s: %s", save_path, e)
            return False

    def fetch_aspera(self, link: str, db: str, save_path: Optional[str] = None) -> bool:
        # Aspera is unchanged in Part 2 — delegate straight to the classic ascp path.
        return self._classic.fetch_aspera(link, db, save_path)

    async def _fetch_one(self, url: str, save_path: str) -> bool:
        """Part 2 sequential seam: own session, guard, and rate per call."""
        guard = HostGuard(self.options.max_conns_per_host)
        rate = TokenBucket(self.options.speed * 1024 * 1024)
        async with new_session() as session:
            # A file fetched on its own (the per-Run retry after the batch, GSA
            # and SRA single runs) has the per-host budget to itself, so it may
            # split onto spare connections like a batch file once the queue is
            # empty; before, its last segment ran alone on one connection.
            return await self.fetch_async(
                url, save_path, session=session, host_guard=guard, rate=rate,
                spare_slots=lambda: max(0, guard.cap_of(host_of(url)) - guard.in_flight_of(host_of(url))),
            )

    # --- async core (shared by Part 2 seam and Part 3 batch pool) ---------------
    async def fetch_async(
        self,
        url: str,
        save_path: str,
        *,
        session: aiohttp.ClientSession,
        host_guard: Optional[HostGuard] = None,
        rate: Optional[TokenBucket] = None,
        pause: Optional[object] = None,
        on_bytes: Optional[object] = None,
        target_segments: int = 0,
        spare_slots=None,
    ) -> bool:
        """Download one URL in the *current* event loop, with injected session,
        per-host guard, rate limiter, pause token (the worker gate), and byte
        counter (the throughput meter). This is what the Part 3 batch pool drives
        with one shared guard/meter and a per-worker gate token."""
        dest = str(self.workdir / save_path)
        opts = self.options
        guard = host_guard or HostGuard(opts.max_conns_per_host)
        if rate is None:
            rate = TokenBucket(opts.speed * 1024 * 1024)

        kind, eff_url = await self._select_transport(url, session, guard)
        self._log_transport(url, kind, eff_url)

        if kind == "classic":
            return await asyncio.get_event_loop().run_in_executor(
                None, self._classic.fetch, url, save_path
            )
        if kind in ("http-seg", "http-single"):
            d = SegmentedDownloader(
                session, eff_url, dest,
                segment_size=opts.segment_size,
                max_segments=1 if kind == "http-single" else opts.max_segments,
                host_guard=guard, rate=rate, pause=pause, on_bytes=on_bytes,
                target_segments=target_segments,
                spare_slots=None if kind == "http-single" else spare_slots,
            )
            return await d.download()
        d = FtpSegmentedDownloader(
            eff_url, dest,
            segment_size=opts.segment_size,
            max_segments=1 if kind == "ftp-single" else opts.max_segments,
            host_guard=guard, rate=rate, pause=pause, on_bytes=on_bytes,
            target_segments=target_segments,
        )
        return await d.download()

    async def _select_transport(
        self, url: str, session: aiohttp.ClientSession,
        guard: Optional[HostGuard] = None,
    ) -> Tuple[str, str]:
        p = urlparse(url)
        scheme = p.scheme
        host = p.netloc
        proto = self.options.protocol  # auto | ftp | https

        # Explicit -r override is final (spec §5.1).
        if proto == "https":
            return ("http-seg", _to_https(url) if scheme == "ftp" else url)
        if proto == "ftp":
            if scheme == "ftp":
                return ("ftp-seg", url)
            return ("http-seg", url)

        # auto
        if scheme in ("http", "https"):
            return ("http-seg", url)

        # ftp:// under auto — decide per host and cache only the *kind* (NOT the
        # effective URL, which must be derived per-file: caching a full URL would
        # make every file on a host download the first file's bytes).
        kind = self._verdict.get(host)
        if kind is not None and time.monotonic() >= self._verdict_until.get(host, float("inf")):
            kind = None      # provisional, and expired
        if kind is None:
            kind, keep_s = await self._probe_transport(url, session, guard)
            # Only an answer that says something about the host is kept. A 404 or a
            # 503 for the first file used to put every later file of the run on one
            # connection.
            if keep_s is None:
                self._verdict[host] = kind
                self._verdict_until.pop(host, None)
            elif keep_s > 0 and (host not in self._verdict or host in self._verdict_until):
                self._verdict[host] = kind
                self._verdict_until[host] = time.monotonic() + keep_s
        return (kind, self._eff_url(url, kind))

    @staticmethod
    def _eff_url(url: str, kind: str) -> str:
        """Map a transport kind to the effective URL for *this* file."""
        if kind in ("http-seg", "http-single"):
            return _to_https(url) if urlparse(url).scheme == "ftp" else url
        return url  # ftp-seg / ftp-single / classic keep the original ftp url

    async def _probe_ftp_kind(
        self, url: str, session: aiohttp.ClientSession,
        guard: Optional[HostGuard] = None,
    ) -> str:
        """The transport *kind* for this file (see :meth:`_probe_transport`)."""
        return (await self._probe_transport(url, session, guard))[0]

    async def _probe_transport(
        self, url: str, session: aiohttp.ClientSession,
        guard: Optional[HostGuard] = None,
    ) -> Tuple[str, Optional[float]]:
        """Section 5.1 decision order: HTTPS mirror > segmented FTP > single.

        Returns ``(kind, keep_s)``. ``kind`` is URL-independent; ``keep_s`` says how
        long it holds for the host's other files: ``None`` = for the whole run (the
        host answered with or without ranges), ``0`` = this file only (an HTTP error
        is about the file or the moment, not the host), else seconds.
        """
        https_url = _to_https(url)
        # 1. HTTPS mirror range-capable?
        probe = SegmentedDownloader(session, https_url, "/dev/null", host_guard=guard)
        answered = True
        try:
            size, supports = await probe.probe_range_support()
        except ProbeError:
            # no HTTPS answer, or only "busy", even after retries: try FTP, as before
            size, supports, answered = None, False, probe.probe_status is not None
        if supports:
            return "http-seg", None
        http_error = answered and probe.probe_status not in (None, 200, 206)

        # 2. Native FTP with REST + concurrency?
        host, port, path = parse_ftp_url(url)
        ftp_size, rest_ok, conc_ok = await probe_ftp(host, port, path)
        if http_error:
            ftp_keep: Optional[float] = 0.0
        else:
            ftp_keep = None if answered else NO_ANSWER_KEEP_S
        if rest_ok and conc_ok:
            return "ftp-seg", ftp_keep

        # 3. Single-stream, but still inside the async engine so the file stays in
        #    the adaptive batch pool (multi-worker, one connection per file). Part 4:
        #    auto transport NEVER falls back to classic — classic (wget/axel/aspera)
        #    is opt-in only via `--engine classic`.
        if size is not None:
            return "http-single", None
        if ftp_size:
            return "ftp-single", ftp_keep
        if http_error:
            # The host does answer over HTTPS. Let the segmented downloader probe
            # again: it splits the file if ranges work now, and fails it if not.
            return "http-seg", 0.0

        # 4. Last resort: HTTPS single-stream. If even that cannot serve the file,
        #    it is recorded as failed (fail.log) rather than silently dropping to a
        #    different transport. Use `--engine classic` for hosts only wget can reach.
        return "http-single", (None if answered else 0.0)

    def _log_transport(self, url: str, kind: str, eff_url: str) -> None:
        reasons = {
            "http-seg": "HTTPS mirror is range-capable; segmented HTTPS",
            "http-single": "HTTPS reachable but no ranges; single-stream HTTPS",
            "ftp-seg": "FTP supports REST + concurrency; segmented FTP",
            "ftp-single": "FTP single-stream (no concurrency/REST)",
            "classic": "no range/stream support; falling back to classic wget/axel",
        }
        host = urlparse(eff_url).netloc or urlparse(url).netloc
        msg = f"Transport for {host}: {reasons.get(kind, kind)}"
        log.info(msg)
        if not self.options.quiet:
            self.reporter.info(f"{green('Note')}: {msg}")
