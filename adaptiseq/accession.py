"""Accession validation and GEO resolution (``validateQuery``).

The regexes are a behavioural contract: they define exactly which accession forms
are accepted. Extended-regex ``=~`` patterns map directly to Python ``re`` with the
same anchors and quantifiers.
"""

from __future__ import annotations

import csv
import json
import os
import re
from typing import List, Optional

from .console import green, red_bold, Reporter, NullReporter
from .errors import InvalidAccessionError
from .net import wget_capture

# --- Accession guard patterns (=~ style) ----------------------------------------
# validateQuery (SRA/ENA/DDBJ/GEO path):
RE_PROJECT_STUDY = re.compile(r"^PRJ[EDN][A-Z][0-9]+$|^[EDS]RP[0-9]{6,}$")
RE_BIOSAMPLE_SAMPLE = re.compile(r"^SAM[EDN][A-Z]?[0-9]+$|^[EDS]RS[0-9]{6,}$")
RE_EXPERIMENT = re.compile(r"^[EDS]RX[0-9]{6,}$")
RE_RUN = re.compile(r"^[EDS]RR[0-9]{6,}$")
RE_GSE = re.compile(r"^GSE[0-9]+$")
RE_GSM = re.compile(r"^GSM[0-9]+$")

# GSA routing (main loop / getGSAMetadata):
RE_GSA = re.compile(r"^PRJC[A-Z][0-9]+$|^SAMC[0-9]+$|^CRA[0-9]+$|^CRX[0-9]+$|^CRR[0-9]+$")
RE_GSA_CRR_CRX = re.compile(r"^CRR[0-9]+$|^CRX[0-9]+$")
RE_GSA_PROJECT = re.compile(r"^PRJC[A-Z][0-9]+$|^SAMC[0-9]+$|^CRA[0-9]+$")

# grep -oe patterns used to scrape resolved IDs from HTML / metadata:
RE_BIOPROJECT_SCRAPE = re.compile(r"PRJ[EDN][A-Z][0-9]+")
RE_BIOSAMPLE_SCRAPE = re.compile(r"SAM[EDN][A-Z]?[0-9]+")
RE_CRA_SCRAPE = re.compile(r"CRA[0-9]+")

GEO_URL = "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={acc}"
# GEO's plain-text form of the same record, meant for programs; it is not
# behind the browser check the HTML page now shows.
GEO_TEXT_URL = GEO_URL + "&targ=self&form=text&view=brief"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
_NCBI_LIMITER = None


def _eutils(query: str):
    """One E-utilities JSON request (``esearch.fcgi?db=..``), within NCBI's rate
    limit (3/s, 10/s with ``NCBI_API_KEY``). None when the answer is not JSON."""
    global _NCBI_LIMITER
    from .ratelimits import RateLimiter, ncbi_rps

    if _NCBI_LIMITER is None:
        _NCBI_LIMITER = RateLimiter(ncbi_rps())
    _NCBI_LIMITER.acquire()
    key = os.environ.get("NCBI_API_KEY")
    url = f"{EUTILS}{query}&retmode=json" + (f"&api_key={key}" if key else "")
    try:
        return json.loads(wget_capture(url))
    except (ValueError, TypeError):
        return None


def _esummaries(db: str, term: str) -> List[dict]:
    found = _eutils(f"esearch.fcgi?db={db}&term={term}")
    ids = ((found or {}).get("esearchresult") or {}).get("idlist") or []
    if not ids:
        return []
    summ = _eutils(f"esummary.fcgi?db={db}&id={','.join(ids)}") or {}
    res = summ.get("result") or {}
    return [res[u] for u in res.get("uids", []) if isinstance(res.get(u), dict)]


def geo_to_bioproject(gse: str) -> List[str]:
    """GEO Series -> BioProject(s) through E-utilities (GEO DataSets)."""
    recs = _esummaries("gds", f"{gse}%5BACCN%5D+AND+gse%5BETYP%5D")
    return _uniq_adjacent([r["bioproject"] for r in recs
                           if r.get("accession") == gse and r.get("bioproject")])


def geo_to_biosample(gsm: str) -> List[str]:
    """GEO Sample -> BioSample(s) through E-utilities (BioSample lists the GSM)."""
    recs = _esummaries("biosample", gsm)
    return _uniq_adjacent([r["accession"] for r in recs
                           if r.get("accession")
                           and re.search(rf"GEO: {re.escape(gsm)}\b", r.get("identifiers", ""))])


def is_gsa(accession: str) -> bool:
    """True if the accession routes to the GSA database (PRJC/SAMC/CRA/CRX/CRR)."""
    return bool(RE_GSA.match(accession))


def has_id(text: str, ident: str) -> bool:
    """True when ``ident`` appears in ``text`` as a whole ID: ``SRX100001`` is in
    ``SRX100001_1.fastq.gz`` but not in ``SRX1000012``."""
    return ident in text and re.search(
        rf"(?<![A-Za-z0-9]){re.escape(ident)}(?![A-Za-z0-9])", text) is not None


# What str.splitlines() takes for the end of a line besides "\n".
_ODD_LINE_ENDS = re.compile("[\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")


def read_table(path) -> str:
    """The text of a metadata table (or another list from an archive), one row per line.

    Titles typed by submitters hold characters that Python, unlike ``awk``, takes for the
    end of a line (Word's Shift+Enter is a vertical tab). Such a row was cut in two, and the
    columns after the title, the download links among them, were lost. They become spaces.
    Archives send UTF-8, whatever this computer's locale is."""
    with open(path, encoding="utf-8", errors="replace", newline="") as fh:
        text = fh.read().lstrip("\ufeff").replace("\r\n", "\n")
    if "\n" not in text:
        text = text.replace("\r", "\n")
    return _ODD_LINE_ENDS.sub(" ", text)


def rows_with(text: str, ident: str) -> List[str]:
    """The lines of a table that belong to ``ident``: those with a cell equal to it,
    else (free-text cells, comma-separated tables) those that name it as a whole ID."""
    lines = [ln for ln in text.splitlines() if ident in ln]
    own = [ln for ln in lines if ident in ln.split("\t")]
    return own or [ln for ln in lines if has_id(ln, ident)]


def csv_fields(line: str) -> List[str]:
    """The fields of one CSV line, honouring quotes (``"Institute, Academy"`` is one
    field). A line with an unpaired quote is split at its commas."""
    if line.count('"') % 2:
        return line.split(",")
    return next(csv.reader([line]), [])


def _uniq_adjacent(items: List[str]) -> List[str]:
    """Reproduce ``uniq`` (collapse *adjacent* duplicates, not a global sort)."""
    out: List[str] = []
    for it in items:
        if not out or out[-1] != it:
            out.append(it)
    return out


def validate_query(accession: str, reporter: Optional[Reporter] = None) -> str:
    """``validateQuery``: validate and normalise an accession.

    Returns the query accession to feed the ENA/SRA metadata API. Direct
    accession types pass through unchanged; GEO ``GSE``/``GSM`` are resolved to a
    BioProject / BioSample via the NCBI GEO page. Raises
    :class:`InvalidAccessionError` for anything unrecognised.
    """
    reporter = reporter or NullReporter()

    if RE_PROJECT_STUDY.match(accession):
        return accession
    if RE_BIOSAMPLE_SAMPLE.match(accession):
        return accession
    if RE_EXPERIMENT.match(accession):
        return accession
    if RE_RUN.match(accession):
        return accession
    # GEO: E-utilities first, then GEO's plain-text record, then the HTML page.
    # The HTML page (acc.cgi), which iSeq and adaptiSeq used to scrape, answers
    # scripts with a reCAPTCHA "Checking your browser" page since 2026.
    if RE_GSE.match(accession):
        matches = geo_to_bioproject(accession)
        for url in ([] if matches else [GEO_TEXT_URL, GEO_URL]):
            matches = _uniq_adjacent(RE_BIOPROJECT_SCRAPE.findall(
                wget_capture(url.format(acc=accession))))
            if matches:
                break
        if not matches:
            raise InvalidAccessionError(
                f"{accession} is not valid GEO Series accession."
            )
        bioproject = "\n".join(matches)
        reporter.error(f"{green('Note')}: {accession} belongs to {bioproject}")
        return bioproject
    if RE_GSM.match(accession):
        matches = geo_to_biosample(accession)
        for url in ([] if matches else [GEO_TEXT_URL, GEO_URL]):
            matches = _uniq_adjacent(RE_BIOSAMPLE_SCRAPE.findall(
                wget_capture(url.format(acc=accession))))
            if matches:
                break
        if not matches:
            raise InvalidAccessionError(
                f"{accession} is not a valid GEO Sample accession."
            )
        biosample = "\n".join(matches)
        reporter.error(f"{green('Note')}: {accession} belongs to {biosample}")
        return biosample

    raise InvalidAccessionError(
        f"{accession} is not a valid Study, Sample, Experiment, or Run accession."
    )
