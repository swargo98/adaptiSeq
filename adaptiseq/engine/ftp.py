"""Native segmented FTP transport (REST + RETR) via ``aioftp``.

Part 2 (spec §5): FTP can be segmented and resumed too. Each segment opens its own
control+data connection, issues ``REST <start>`` then ``RETR <file>``, reads
exactly ``end - start + 1`` bytes (bounding its own reads — FTP has no server-side
end offset), and writes them at the right offset with ``os.pwrite``. The same
``.part`` + ``.part.meta`` resume metadata as the HTTP engine applies unchanged
(reused from :mod:`adaptiseq.engine.segmented`). There is no ``Content-Range`` to
validate, so correctness is enforced by exact byte-count accounting and a final
size check, and short reads are treated strictly.

Depends only on ``aioftp``, the standard library, and our own
:mod:`adaptiseq.engine.ratelimit` / :mod:`adaptiseq.engine.segmented` helpers.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import unquote, urlparse

import aioftp

from .ratelimit import HostGuard, TokenBucket
from .segmented import (
    AlwaysRun,
    calculate_segments,
    checkpoint_loop,
    completed_of,
    plan_from_meta,
    ensure_free_space,
    load_partial_offsets,
    part_fits,
    read_part_meta,
    remove_part,
    remove_part_meta,
    save_part_meta,
    stop_task,
    write_all,
)

log = logging.getLogger("adaptiseq.engine.ftp")

CHUNK_SIZE = 1024 * 1024
DEFAULT_USER = "anonymous"
DEFAULT_PASSWORD = "anonymous@"
# As over HTTP: a server that says nothing for this long is given up (aioftp waits for ever).
CONNECT_TIMEOUT_S = 30
READ_TIMEOUT_S = 120
PROBE_TIMEOUT_S = 30


class _Enough(Exception):
    """A segment has all its bytes, but the server is still sending the rest of the file."""


def parse_ftp_url(url: str) -> Tuple[str, int, str]:
    """Return ``(host, port, path)`` for an ``ftp://`` URL."""
    p = urlparse(url)
    return p.hostname or "", (p.port or 21), unquote(p.path)


async def _connect(host: str, port: int,
                   patience: float = READ_TIMEOUT_S) -> aioftp.Client:
    client = aioftp.Client(socket_timeout=patience, connection_timeout=CONNECT_TIMEOUT_S)
    try:
        await client.connect(host, port)
        await client.login(DEFAULT_USER, DEFAULT_PASSWORD)
    except BaseException:
        client.close()
        raise
    return client


async def _say_goodbye(client: aioftp.Client) -> None:
    try:
        await client.quit()
    except Exception:
        pass
    client.close()          # quit() leaves the connection open when it fails


async def _ftp_size(client: aioftp.Client, path: str) -> Optional[int]:
    """Best-effort total size via the ``SIZE`` command, then MLST/stat fallback."""
    try:
        code, info = await client.command("SIZE " + path, "213")
        if info:
            return int(info[-1].strip())
    except Exception:
        pass
    try:
        stat = await client.stat(path)
        size = stat.get("size") if isinstance(stat, dict) else None
        return int(size) if size is not None else None
    except Exception:
        return None


async def probe_ftp(host: str, port: int, path: str) -> Tuple[Optional[int], bool, bool]:
    """Probe ``(size, rest_supported, concurrency_ok)`` for an FTP host (spec §5.1).

    ``rest_supported`` is confirmed by a ``REST`` at a non-zero offset returning
    data; ``concurrency_ok`` by opening a second data connection alongside.
    """
    size = None
    rest_ok = False
    concurrency_ok = False
    client = None
    client2 = None
    try:
        client = await _connect(host, port, PROBE_TIMEOUT_S)
        size = await _ftp_size(client, path)

        # Concurrency: a second control connection accepted alongside the first
        # (this is exactly what EBI caps per IP). Done before the REST probe so an
        # early-aborted transfer cannot disturb the ordering.
        try:
            client2 = await _connect(host, port, PROBE_TIMEOUT_S)
            await _ftp_size(client2, path)
            concurrency_ok = True
        except Exception as e:
            log.debug("FTP concurrency probe failed for %s: %s", host, e)

        # REST: a transfer started at a non-zero offset returns data.
        offset = 1 if (size or 0) > 2 else 0
        try:
            async with client.download_stream(path, offset=offset) as stream:
                async for _block in stream.iter_by_block(64 * 1024):
                    rest_ok = True
                    break
        except Exception as e:
            log.debug("FTP REST probe failed for %s: %s", host, e)
    except Exception as e:
        log.debug("FTP probe could not connect to %s:%s: %s", host, port, e)
    finally:
        for c in (client, client2):
            if c is not None:
                await _say_goodbye(c)
    return size, rest_ok, concurrency_ok


class FtpSegmentedDownloader:
    """Segmented, resumable native-FTP download of one URL to one path."""

    def __init__(
        self,
        url: str,
        local_path: str,
        *,
        segment_size: int = 512 * 1024 * 1024,
        min_file_size_for_segmentation: int = 5 * 1024 * 1024,
        max_segments: int = 8,
        max_retries: int = 3,
        pause: Optional[object] = None,
        on_bytes: Optional[Callable[[int], None]] = None,
        host_guard: Optional[HostGuard] = None,
        rate: Optional[TokenBucket] = None,
        free_space_margin: int = 0,
        target_segments: int = 0,
    ):
        self.url = url
        self.host, self.port, self.path = parse_ftp_url(url)
        self.local_path = local_path
        self.part_path = local_path + ".part"
        self.meta_path = local_path + ".part.meta"
        self.segment_size = segment_size
        self.min_file_size = min_file_size_for_segmentation
        self.max_segments = max_segments
        self.max_retries = max_retries
        self.pause = pause or AlwaysRun()
        self.on_bytes = on_bytes or (lambda _n: None)
        self.host_guard = host_guard or HostGuard()
        self.rate = rate
        self.free_space_margin = max(0, int(free_space_margin))
        self.target_segments = max(0, int(target_segments))

    def calculate_segments(self, file_size: int) -> List[Tuple[int, int]]:
        return calculate_segments(
            file_size,
            min_file_size=self.min_file_size,
            max_segments=self.max_segments,
            segment_size=self.segment_size,
            target_segments=self.target_segments,
        )

    async def _download_segment(
        self, seg_id: int, start: int, end: int, fd: int, progress: Dict[int, int]
    ) -> Tuple[int, int]:
        offset = start
        progress[seg_id] = start
        for attempt in range(self.max_retries):
            need = end - offset + 1
            if need <= 0:
                progress[seg_id] = end + 1
                return seg_id, end - start + 1
            try:
                async with self.host_guard.connection(self.host):
                    client = await _connect(self.host, self.port)
                    try:
                        async with client.download_stream(self.path, offset=offset) as stream:
                            async for block in stream.iter_by_block(CHUNK_SIZE):
                                if not self.pause.should_continue():
                                    raise asyncio.CancelledError("paused")
                                take = block[:end - offset + 1]
                                if self.rate is not None:
                                    await self.rate.acquire(len(take))
                                write_all(fd, take, offset)
                                offset += len(take)
                                progress[seg_id] = offset
                                self.on_bytes(len(take))
                                if offset > end:
                                    # FTP cannot be told where to stop. Leaving the
                                    # stream the ordinary way waits for the server's
                                    # verdict, which is then "426 transfer aborted":
                                    # every segment but the last counted as a failure
                                    # and as pushback, halving the connection cap.
                                    raise _Enough
                    except _Enough:
                        pass
                    finally:
                        client.close()
                if offset != end + 1:
                    raise Exception(
                        f"FTP segment short read: at {offset}, expected end {end}"
                    )
                progress[seg_id] = end + 1
                return seg_id, end - start + 1
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await self.host_guard.note_pushback(self.host, "ftp-error")
                log.warning(
                    "FTP segment %s attempt %s/%s failed: %s",
                    seg_id, attempt + 1, self.max_retries, e,
                )
                if attempt < self.max_retries - 1:
                    await asyncio.sleep(2 ** attempt)
                else:
                    raise
        return seg_id, offset - start

    async def download(self, file_size: Optional[int] = None) -> bool:
        if file_size is None:
            client = None
            try:
                client = await _connect(self.host, self.port)
                file_size = await _ftp_size(client, self.path)
            except Exception as e:
                log.error("FTP connect/size failed for %s: %s", self.url, e)
                return False
            finally:
                if client is not None:
                    await _say_goodbye(client)
        if not file_size:
            log.error("FTP could not determine size for %s", self.url)
            return False

        if os.path.exists(self.local_path) and os.path.getsize(self.local_path) == file_size:
            remove_part(self.part_path, self.meta_path)
            self.on_bytes(file_size)
            return True

        meta = read_part_meta(self.meta_path)
        segments = plan_from_meta(meta, file_size) or self.calculate_segments(file_size)
        completed: Set[int] = set()
        partial: Dict[int, int] = {}
        if meta and not os.path.exists(self.part_path):
            # resume state without the bytes it describes: resuming would leave
            # the segments it calls finished as a hole of zeros (or, with every
            # segment listed, "finish" a file that does not exist)
            log.warning("Stale resume metadata for %s (.part missing); restarting",
                        os.path.basename(self.local_path))
            remove_part_meta(self.meta_path)
            meta = None
        if meta:
            if meta.get("file_size") == file_size and meta.get("segments") == [
                [s, e] for s, e in segments
            ]:
                completed = completed_of(meta, segments)
                partial = load_partial_offsets(meta, segments, completed)
            if (meta.get("file_size") != file_size
                    or not part_fits(self.part_path, file_size, segments, completed, partial)):
                completed, partial = set(), {}
                for p in (self.meta_path, self.part_path):
                    if os.path.exists(p):
                        os.remove(p)

        remaining = [
            (i, partial.get(i, s), e)
            for i, (s, e) in enumerate(segments)
            if i not in completed
        ]
        if not remaining:
            if os.path.exists(self.part_path):
                os.rename(self.part_path, self.local_path)
            remove_part_meta(self.meta_path)
            return True

        ensure_free_space(
            self.local_path,
            sum((e - s + 1) for _, s, e in remaining),
            self.free_space_margin,
        )
        os.makedirs(os.path.dirname(self.part_path) or ".", exist_ok=True)
        progress: Dict[int, int] = {i: s for i, s, _ in remaining}

        def snapshot():
            done, latest = set(completed), {}
            for seg_id, s, e in remaining:
                if seg_id in done:
                    continue
                off = max(s, min(progress.get(seg_id, s), e + 1))
                if off >= e + 1:
                    done.add(seg_id)
                elif off > s:
                    latest[seg_id] = off
            return segments, done, latest

        fd = None
        try:
            fd = os.open(self.part_path, os.O_CREAT | os.O_RDWR)
            if os.fstat(fd).st_size > file_size:      # left by a longer file
                os.ftruncate(fd, file_size)
            saver = asyncio.ensure_future(
                checkpoint_loop(fd, self.meta_path, file_size, snapshot))
            running = [asyncio.ensure_future(self._download_segment(i, s, e, fd, progress))
                       for i, s, e in remaining]
            try:
                results = await asyncio.gather(*running, return_exceptions=True)
            finally:
                for t in running:        # still running only when we were cancelled
                    t.cancel()
                await asyncio.gather(*running, return_exceptions=True)
                await stop_task(saver)
            for r in results:
                if isinstance(r, tuple):
                    completed.add(r[0])
            _segments, completed, latest = snapshot()

            if len(completed) == len(segments):
                size = os.fstat(fd).st_size      # no Content-Range to trust
                os.close(fd)
                fd = None
                remove_part_meta(self.meta_path)
                if size != file_size:
                    log.error("FTP final size mismatch for %s", self.local_path)
                    os.remove(self.part_path)
                    return False
                if os.path.exists(self.part_path) or not os.path.exists(self.local_path):
                    os.replace(self.part_path, self.local_path)
                log.info("Completed (ftp) %s", os.path.basename(self.local_path))
                return True
            save_part_meta(self.meta_path, file_size, segments, completed, latest)
            return False
        except asyncio.CancelledError:   # Ctrl-C: keep what arrived, then stop
            save_part_meta(self.meta_path, file_size, *snapshot())
            raise
        except Exception as e:
            log.error("FTP download failed for %s: %s", self.url, e)
            save_part_meta(self.meta_path, file_size, *snapshot())
            return False
        finally:
            if fd is not None:
                os.close(fd)
