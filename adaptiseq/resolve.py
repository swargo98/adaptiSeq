"""Per-run URL resolution — faithful ports of ``downloadSRA`` / ``downloadGSA``.

This is where the host/path decisions live (ENA vol path vs ``srapath``, GSA
Huawei Cloud vs ftp, ``.fastq.gz`` vs ``.sra``, and the ``-g``/``-d``/``-a``/``-r``
interactions). Every byte is fetched through the engine seam
(:meth:`ClassicEngine.fetch` / :meth:`ClassicEngine.fetch_aspera`), never inline.
"""

from __future__ import annotations

import re
import subprocess
from typing import List, Optional

from .accession import _uniq_adjacent, read_table, rows_with
from .console import bright_yellow, green
from .errors import DownloadError, PreflightError
from .integrity import _rm_one, verify_gsa
from .logs import in_success, mark_success, remove_from_fail
from .net import USER_AGENT_MOZILLA, wget_capture, wget_spider_size
from .options import RunContext
from .outputs import gsa_save_name

# grep patterns from downloadSRA (dots left as "." to mirror grep exactly).
_RE_SRALINK = re.compile(r"ftp.sra.ebi.ac.uk/vol[0-9]/[sde]rr")
_RE_FASTQLINK = re.compile(r"ftp.sra.ebi.ac.uk/vol[0-9]/fastq")
# GSA browse link scrape (grep -oE '(https|ftp)://[^"]*\.(gz|bam|tar|bz2)').
_RE_GSA_LINK = re.compile(r'(?:https|ftp)://[^"]*\.(?:gz|bam|tar|bz2)')
_RE_CRA = re.compile(r"CRA[0-9]+")

# GSA serves the paths its metadata lists (ftp://download.big.ac.cn/...) over
# range-capable HTTPS on download.cncb.ac.cn; download.big.ac.cn has no HTTPS.
GSA_FTP_PREFIX = "ftp://download.big.ac.cn/"
GSA_HTTPS_PREFIX = "https://download.cncb.ac.cn/"


def gsa_csv_links(csv_text: str, crr: str) -> List[str]:
    """The download paths the GSA run-info table lists for ``crr`` (column
    ``Download_path``; several files are ``|``-separated), in table order.

    The browse page used to be the source of these links, but since 2026 it
    answers scripts with a JavaScript "browser check" page and no links, which
    left GSA downloads with nothing to fetch. The run-info table, which comes
    from GSA's API, carries the same paths.
    """
    import csv
    import io

    rows = list(csv.reader(io.StringIO(csv_text)))
    if not rows:
        return []
    header = rows[0]
    try:
        i_run, i_path = header.index("Run"), header.index("Download_path")
    except ValueError:
        return []
    out: List[str] = []
    for row in rows[1:]:
        if len(row) > max(i_run, i_path) and row[i_run] == crr:
            for link in row[i_path].split("|"):
                link = link.strip()
                if link and link not in out:
                    out.append(link)
    return out


def gsa_https(link: str) -> str:
    """``ftp://download.big.ac.cn/X`` -> ``https://download.cncb.ac.cn/X``."""
    if link.startswith(GSA_FTP_PREFIX):
        return GSA_HTTPS_PREFIX + link[len(GSA_FTP_PREFIX):]
    return link


# --- token helpers --------------------------------------------------------------

def _lines_with(text: str, token: str) -> List[str]:
    """The lines that belong to the ID ``token`` (never those of an ID it begins)."""
    return rows_with(text, token)


def _tokens(lines: List[str]) -> List[str]:
    out: List[str] = []
    for ln in lines:
        out.extend(ln.split("\t"))
    return out


def _extract(tokens: List[str], pattern: "re.Pattern", exclude: Optional[str] = None):
    out = [t for t in tokens if pattern.search(t) and (exclude is None or exclude not in t)]
    return _uniq_adjacent(out)


def _srapath(srr: str) -> str:
    # srapath is needed to resolve the SRA-fallback URL (any non-direct-ENA Run).
    # If it is missing, raise the same clean "install sra-tools" guidance the
    # upfront preflight would, rather than returning "" — which the caller would
    # otherwise mislabel as "not available in all databases" (a confusing lie when
    # the file may exist and only the tool is absent). Needs-based preflight does
    # not require srapath for pure-ENA fastq.gz runs, so this is the right place
    # to surface the dependency: only when the SRA path is actually taken.
    from .preflight import check_software

    check_software("srapath", "sra-tools>=2.11.0")
    out = subprocess.run(["srapath", srr], capture_output=True, text=True).stdout
    return out.strip()


# ================================ downloadSRA ===================================

def download_sra(ctx: RunContext, srr: str) -> bool:
    """``downloadSRA``: resolve and fetch one Run. False when a transfer failed; with
    ``-k`` nothing else would notice."""
    opts = ctx.options
    reporter = ctx.reporter
    tsv_text = read_table(ctx.metadata_tsv())

    matched = _lines_with(tsv_text, srr)
    toks = _tokens(matched)
    sra_links = _extract(toks, _RE_SRALINK, exclude="lite")
    fastq_links = _extract(toks, _RE_FASTQLINK)
    sra_link = sra_links[0] if sra_links else ""
    fastq_link = fastq_links[0] if fastq_links else ""

    gzip_direct = (
        opts.gzip and fastq_link and ctx.database != "sra" and not opts.fastq
    )

    if gzip_direct:
        reporter.info(
            f"{green('Note')}: -g used, download FASTQ files in gzip format directly"
        )
        layouts = ["paired" if "PAIRED" in ln else "single" for ln in matched]
        layout = (_uniq_adjacent(layouts) or ["single"])[0]
        parts = fastq_link.split(";")
        link_num = len(parts)

        if layout == "single" and link_num > 1:
            reporter.info(
                f"{bright_yellow('Note')}: {srr} is single-end data, "
                "but has multiple links"
            )
        elif layout == "paired" and link_num == 1:
            reporter.info(
                f"{bright_yellow('Note')}: {srr} is paired-end data, "
                "but has only one link"
            )
        elif link_num > 2:
            reporter.info(
                f"{bright_yellow('Note')}: {srr} has {link_num} fastq links; "
                "downloading all .fastq.gz parts"
            )
        return all([_download_ena_fastq(ctx, link) for link in _fastq_parts(fastq_link)])

    # --- SRA file path ---
    forced_sra = ctx.database == "sra"
    if forced_sra or not sra_link:
        if opts.no_sra_fallback:
            raise DownloadError(
                f"ENA lists no file for {srr}, and SRA fallback is disabled "
                "(--no-sra-fallback)"
            )
        if ctx.database == "ena":
            reporter.info(
                f"{bright_yellow('Note')}: The SRA file of {srr} is not available "
                "in the ENA database, switch to the SRA database"
            )
        if opts.gzip and not opts.fastq and ctx.database != "sra":
            reporter.info(
                f"{bright_yellow('Note')}: {srr} FASTQ file is also not available "
                "in the ENA database, switch to download SRA file"
            )
        if opts.gzip and ctx.database == "sra":
            reporter.info(
                f"{green('Note')}: SRA database used, will download SRA file and "
                "convert to FASTQ file in gzip format"
            )
        if opts.aspera:
            reporter.info(
                f"{bright_yellow('Note')}: SRA database does not support Aspera "
                "download, switch to download SRA file by https"
            )
        link = _srapath(srr)
        if not link:
            raise DownloadError(
                f"The sequencing file of {srr} is not available in all databases"
            )
        size = wget_spider_size(link, ftp=False)
        reporter.info(f"File size: {size}\tDatabase: SRA\tMode: https")
        return ctx.engine.fetch(link, srr) is not False
    else:
        if opts.gzip and not opts.fastq:
            reporter.info(
                f"{bright_yellow('Note')}: {srr} FASTQ file is not available in "
                "the ENA database, switch to download SRA file"
            )
        if opts.aspera:
            size = wget_spider_size(f"ftp://{sra_link}", ftp=True)
            reporter.info(f"File size: {size}\tDatabase: ENA\tMode: Aspera")
            return ctx.engine.fetch_aspera(sra_link, "ENA") is not False
        elif opts.protocol == "https":
            size = wget_spider_size(f"https://{sra_link}", ftp=False)
            reporter.info(f"File size: {size}\tDatabase: ENA\tMode: https")
            return ctx.engine.fetch(f"https://{sra_link}", srr) is not False
        else:
            size = wget_spider_size(f"ftp://{sra_link}", ftp=True)
            reporter.info(f"File size: {size}\tDatabase: ENA\tMode: ftp")
            return ctx.engine.fetch(f"ftp://{sra_link}", srr) is not False


def _fastq_parts(fastq_link: str) -> List[str]:
    """Every ``.fastq.gz`` of a Run, whatever the parts are called: usually ``_1`` and
    ``_2`` or one file, but also orphan or barcode reads next to them, or a Run with
    ``SRR.fastq.gz`` and ``SRR_1.fastq.gz`` only (iSeq then asks for a file with no name)."""
    return [p for p in fastq_link.split(";") if p.endswith(".fastq.gz")]


# --- side-effect-free URL resolution (for the public `resolve()` API) -----------

def resolve_sra_urls(ctx: RunContext, srr: str) -> List[str]:
    """Return the URL(s) ``download_sra`` would fetch, without downloading.

    Mirrors the same branch selection (gzip fastq.gz vs ENA .sra vs srapath) and
    applies the protocol scheme, so callers see exactly what iseq would resolve.
    """
    opts = ctx.options
    tsv_text = read_table(ctx.metadata_tsv())
    matched = _lines_with(tsv_text, srr)
    toks = _tokens(matched)
    sra_links = _extract(toks, _RE_SRALINK, exclude="lite")
    fastq_links = _extract(toks, _RE_FASTQLINK)
    sra_link = sra_links[0] if sra_links else ""
    fastq_link = fastq_links[0] if fastq_links else ""

    scheme = "https://" if opts.protocol == "https" else "ftp://"
    gzip_direct = opts.gzip and fastq_link and ctx.database != "sra" and not opts.fastq

    if gzip_direct:
        return [scheme + p for p in _fastq_parts(fastq_link)]

    if ctx.database == "sra" or not sra_link:
        if opts.no_sra_fallback:
            raise DownloadError(
                f"ENA lists no file for {srr}, and SRA fallback is disabled "
                "(--no-sra-fallback)"
            )
        link = _srapath(srr)
        return [link] if link else []
    return [scheme + sra_link]


def resolve_gsa_urls(ctx: RunContext, crr: str) -> List[str]:
    """Return the GSA URL(s) ``download_gsa`` would fetch (Huawei > ftp), no I/O
    other than the read-only browse-page lookup."""
    opts = ctx.options
    csv_text = read_table(ctx.metadata_csv())
    listed = gsa_csv_links(csv_text, crr)
    if listed:
        if opts.aspera or opts.protocol == "ftp":
            return listed
        return [gsa_https(l) for l in listed]
    cra_matches = _uniq_adjacent(
        [m for ln in _lines_with(csv_text, crr) for m in _RE_CRA.findall(ln)]
    )
    cra = cra_matches[0] if cra_matches else ""
    html = wget_capture(
        GSA_BROWSE_URL.format(cra=cra, crr=crr), user_agent=USER_AGENT_MOZILLA
    )
    all_links = sorted(set(_RE_GSA_LINK.findall(html)))
    huawei = [l for l in all_links if "huaweicloud" in l]
    ftp = [l for l in all_links if "ftp://download.big.ac.cn" in l]
    if huawei:
        return huawei
    return ftp


def _download_ena_fastq(ctx: RunContext, link: str) -> bool:
    """One ENA ``.fastq.gz`` link: aspera / https / ftp per options (size + fetch)."""
    opts = ctx.options
    reporter = ctx.reporter
    save_name = link.rsplit("/", 1)[-1]
    if opts.aspera:
        size = wget_spider_size(f"ftp://{link}", ftp=True)
        reporter.info(f"File size: {size}\tDatabase: ENA\tMode: Aspera")
        return ctx.engine.fetch_aspera(link, "ENA") is not False
    elif opts.protocol == "https":
        size = wget_spider_size(f"https://{link}", ftp=False)
        reporter.info(f"File size: {size}\tDatabase: ENA\tMode: https")
        return ctx.engine.fetch(f"https://{link}", save_name) is not False
    else:
        size = wget_spider_size(f"ftp://{link}", ftp=True)
        reporter.info(f"File size: {size}\tDatabase: ENA\tMode: ftp")
        return ctx.engine.fetch(f"ftp://{link}", save_name) is not False


# ================================ downloadGSA ===================================

GSA_BROWSE_URL = "https://ngdc.cncb.ac.cn/gsa/browse/{cra}/{crr}"


def download_gsa(ctx: RunContext, crr: str) -> None:
    """``downloadGSA``: resolve and fetch all files of one Run."""
    reporter = ctx.reporter
    opts = ctx.options
    csv_text = read_table(ctx.metadata_csv())

    cra_matches = _uniq_adjacent(
        [m for ln in _lines_with(csv_text, crr) for m in _RE_CRA.findall(ln)]
    )
    cra = cra_matches[0] if cra_matches else ""

    listed = gsa_csv_links(csv_text, crr)
    if listed:
        if opts.aspera:
            for link in listed:
                _gsa_one(ctx, link, crr, cra, mode="Aspera", ftp=True, aspera=True)
        elif opts.protocol == "ftp":
            for link in listed:
                _gsa_one(ctx, link, crr, cra, mode="ftp", ftp=True, aspera=False)
        else:
            for link in listed:
                _gsa_one(ctx, gsa_https(link), crr, cra, mode="https", ftp=False,
                         aspera=False)
        return

    # No paths in the run-info table: the browse page, as iSeq does (it may
    # answer with a browser check and no links; then nothing is fetched).
    html = wget_capture(
        GSA_BROWSE_URL.format(cra=cra, crr=crr), user_agent=USER_AGENT_MOZILLA
    )
    all_links = sorted(set(_RE_GSA_LINK.findall(html)))
    https_links = [l for l in all_links if "https://download.cncb.ac.cn" in l]
    ftp_links = [l for l in all_links if "ftp://download.big.ac.cn" in l]
    huawei_links = [l for l in all_links if "huaweicloud" in l]
    if not (huawei_links or ftp_links):
        # Returning quietly here reported a Run that was never fetched as finished.
        raise DownloadError(
            f"GSA lists no download link for {crr}",
            f"The Run may be under controlled access or not public yet: see "
            f"{GSA_BROWSE_URL.format(cra=cra, crr=crr)}",
        )

    if huawei_links:
        if opts.aspera:
            reporter.info(
                f"{green('Note')}: HUAWEI Cloud is available, which is faster than "
                "Aspera, so HUAWEI Cloud will be used first, even if -a option is used"
            )
        for link in huawei_links:
            _gsa_one(ctx, link, crr, cra, mode="HUAWEI Cloud", ftp=False, aspera=False)
    elif opts.aspera:
        for link in ftp_links:
            _gsa_one(ctx, link, crr, cra, mode="Aspera", ftp=True, aspera=True)
    else:
        for link in ftp_links:
            _gsa_one(ctx, link, crr, cra, mode="ftp", ftp=True, aspera=False)


def _gsa_one(ctx, link, crr, cra, *, mode, ftp, aspera):
    """Download one GSA link with the per-file md5 retry loop (``checkGSA``)."""
    from .console import bright_green, bright_red, bright_yellow as _by, green as _g
    from .errors import AdaptiSeqError

    reporter = ctx.reporter
    opts = ctx.options
    gsa_name = link.rsplit("/", 1)[-1]
    save_name = gsa_save_name(ctx.workdir, crr, gsa_name)
    if save_name != gsa_name:
        reporter.info(
            f"{_by('Note')}: another Run in this folder has a file called {gsa_name}, "
            f"save the one of {crr} as {save_name}"
        )

    ctx.failed_ids.discard(save_name)      # a new try
    if in_success(ctx.workdir, save_name):
        reporter.info(
            f"{_g('Note')}: {save_name} has been downloaded successfully, please "
            "check success.log for details. If you want to download it again, "
            f"please remove it from success.log (sed -i -E '/[[:space:]]{save_name}([^A-Za-z0-9]|$)/d' success.log)"
        )
        remove_from_fail(ctx.workdir, save_name)
        return

    count = 1
    while True:
        size = wget_spider_size(link, ftp=ftp, user_agent=USER_AGENT_MOZILLA)
        reporter.info(f"File size: {size}\tDatabase: GSA\tMode: {mode}")
        if aspera:
            # save_name is passed only when it differs: ascp keeps the remote name
            extra = {"save_path": save_name} if save_name != gsa_name else {}
            fetched = ctx.engine.fetch_aspera(link, "GSA", **extra)
        else:
            fetched = ctx.engine.fetch(link, save_name)

        if opts.skip_md5:
            if fetched is False or not ctx.path(save_name).is_file():
                reporter.info(
                    bright_red(f"{save_name} could not be downloaded, save {save_name} "
                               "in fail.log")
                )
                ctx.record_failure(save_name)
                return
            remove_from_fail(ctx.workdir, save_name)
            reporter.info(
                f"{_g('Note')}: Skip md5 check for {save_name}, as -k option is used"
            )
            return

        result = verify_gsa(ctx, gsa_name, cra, crr, save_name)
        if result is None:
            # md5 unavailable / empty list: CheckFile then record success.
            fpath = ctx.path(save_name)
            if not fpath.is_file():
                raise AdaptiSeqError(
                    f"{save_name} is not exist",
                    f"Please check the accession in {save_name}",
                )
            if fpath.stat().st_size == 0:
                raise AdaptiSeqError(
                    f"{save_name} is empty",
                    f"Please check the content in {save_name}",
                )
            reporter.info(
                f"{_by('Note')}: {save_name} is NOT md5-verified: the md5sum command "
                f"is not available or {cra}.md5sum.txt could not be fetched (size "
                "checked against the run-info table where it lists one)"
            )
            reporter.info(
                bright_green(
                    f"{save_name} download successful, save {save_name} in success.log"
                )
            )
            mark_success(ctx.workdir, save_name)
            return
        if result is True:
            reporter.info(
                bright_green(
                    f"{save_name} download and md5 check successful, "
                    f"save {save_name} in success.log"
                )
            )
            mark_success(ctx.workdir, save_name)
            return
        # mismatch
        if count <= 1:
            reporter.info(
                f"{_by('Note')}: {save_name} validate failed, retry {count} times"
            )
            # A full-size file with the wrong md5 is left alone by a resuming
            # engine, so keeping it would re-check the same bytes (the fix the
            # SRA path got in 0.1.4): drop it so the retry downloads again.
            _rm_one(ctx, save_name)
            count += 1
            continue
        elif count <= 2:
            reporter.info(
                f"{_by('Note')}: {save_name} validate failed, remove the file and "
                f"retry {count} times"
            )
            _rm_one(ctx, save_name)
            count += 1
            continue
        else:
            reporter.info(
                bright_red(
                    f"{save_name} md5 check failed after trying {count} times, "
                    f"save {save_name} in fail.log"
                )
            )
            ctx.record_failure(save_name)
            return
