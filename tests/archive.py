"""A small ENA/NCBI/GSA stand-in for whole-program tests: the real pipeline runs against a
local HTTP server, and nothing leaves the machine."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import importlib
import re
from pathlib import Path

from adaptiseq import core, integrity
from adaptiseq.console import ListReporter
from adaptiseq.engine import ratelimit, seam
from adaptiseq.options import Options, RunContext

from .servers import MultiFileRangeServer

resolve = importlib.import_module("adaptiseq.resolve")   # the package exports a function of this name

ENA = "ftp.sra.ebi.ac.uk/vol1/fastq/x/"
COLUMNS = ["run_accession", "study_accession", "experiment_accession", "library_layout",
           "fastq_md5", "fastq_ftp"]
GSA_COLUMNS = ("Run,Center,ReleaseDate,FileType,FileName,FileSize,Download_path,Experiment,"
               "Title,Submission")


def fastq_gz(text: str) -> bytes:
    return gzip.compress(f"@{text}\nACGT\n+\nIIII\n".encode(), mtime=0)


def md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


class CountingServer(MultiFileRangeServer):
    """Also counts requests per path."""

    def __init__(self, files):
        super().__init__(files)
        self.requests = []

    def maybe_drop(self, name):
        self.requests.append(name)
        return super().maybe_drop(name)


class Archive:
    """``files``: what the servers hold. ENA files live under ``vol1/fastq/x/``, ``.sra``
    files under ``sra/``, GSA files under ``gsa/<CRA>/<CRR>/``."""

    def __init__(self, monkeypatch, server):
        self.server, self.files = server, server.files
        self.gsa_md5 = {}
        self.sra_link = lambda srr: server.url(f"sra/{srr}")

        def local(url):
            path = re.sub(r"^[a-z]+://", "", url).split("/", 1)[1]
            return url if url.startswith("http://127.") else server.url(path)

        async def no_ftp(*a, **k):
            return None, False, False

        def md5_list(url, out, **k):
            cra = re.search(r"CRA[0-9]+", url).group(0)
            Path(out).write_text("".join(f"{h}  {p}\n" for p, h in self.gsa_md5.items()
                                         if f"/{cra}/" in p))
            return 0

        monkeypatch.setattr(seam, "_to_https", local)
        monkeypatch.setattr(seam, "probe_ftp", no_ftp)
        monkeypatch.setattr(resolve, "gsa_https", local)
        monkeypatch.setattr(resolve, "wget_capture", lambda *a, **k: "")
        monkeypatch.setattr(resolve, "wget_spider_size", lambda *a, **k: "")
        monkeypatch.setattr(resolve, "_srapath", lambda srr: self.sra_link(srr))
        monkeypatch.setattr(integrity, "wget_to_file", md5_list)
        monkeypatch.setattr(integrity, "GSA_MD5_ATTEMPTS", 1)
        monkeypatch.setattr(integrity, "vdb_validate", lambda ctx, srr: ctx.path(srr).is_file())
        # Same retries, short waits.
        real_sleep, real_init = asyncio.sleep, ratelimit.HostGuard.__init__
        monkeypatch.setattr(asyncio, "sleep", lambda t, *a: real_sleep(t * 0.02, *a))

        def quick_guard(guard, *a, **k):
            real_init(guard, *a, **{"base_backoff": 0.01, "max_backoff": 0.05, **k})
        monkeypatch.setattr(ratelimit.HostGuard, "__init__", quick_guard)

    # -- content
    def ena(self, name: str, data: bytes = None) -> str:
        self.files["vol1/fastq/x/" + name] = fastq_gz(name) if data is None else data
        return name

    def sra(self, run: str, data: bytes = b"sra bytes") -> str:
        self.files["sra/" + run] = data
        return run

    def gsa(self, cra: str, crr: str, name: str, data: bytes = None) -> str:
        data = fastq_gz(f"{crr} {name}") if data is None else data
        self.files[f"gsa/{cra}/{crr}/{name}"] = data
        self.gsa_md5[f"/{cra}/{crr}/{name}"] = md5(data)
        return name

    # -- metadata
    def row(self, run, names=(), layout="SINGLE", exp="SRX100001", prj="PRJNA1") -> str:
        """One ENA filereport row. A name the server does not hold gets a dummy md5."""
        sums = (md5(self.files.get("vol1/fastq/x/" + n, b"-")) for n in names)
        return "\t".join([run, prj, exp, layout, ";".join(sums), ";".join(ENA + n for n in names)])

    def gsa_row(self, crr, names, cra="CRA000001", exp="CRX000001", center="NGDC", links=True):
        size = "|".join(str(len(self.files.get(f"gsa/{cra}/{crr}/{n}", b""))) for n in names)
        paths = "|".join(f"ftp://download.big.ac.cn/gsa/{cra}/{crr}/{n}" for n in names)
        return ",".join([crr, center, "2021", "fastq", "|".join(names), size,
                         paths if links else "", exp, "t", cra])

    @staticmethod
    def table(workdir: Path, accession: str, rows) -> Path:
        gsa = accession.startswith(("CR", "PRJC", "SAMC"))
        head = GSA_COLUMNS if gsa else "\t".join(COLUMNS)
        path = workdir / f"{accession}.metadata.{'csv' if gsa else 'tsv'}"
        path.write_text("\n".join([head, *rows]) + "\n")
        return path

    # -- the program
    @staticmethod
    def run(workdir: Path, accessions, **options) -> RunContext:
        options = {"quiet": True, "adaptive": False, **options}
        return core.run(accessions, Options(**options), reporter=ListReporter(), workdir=workdir)


def log_ids(workdir: Path, name: str):
    path = workdir / name
    return [ln.split("\t")[1] for ln in path.read_text().splitlines()] if path.exists() else []


def outputs(workdir: Path):
    """The FASTQ and .sra files in the folder; a broken link is marked."""
    return sorted(p.name + (" (broken)" if p.is_symlink() and not p.exists() else "")
                  for p in workdir.iterdir()
                  if re.match(r"^([EDS]R[RX]|CR[RX]|PRJ|S[0-9]|[0-9])", p.name)
                  and ".metadata." not in p.name and ".md5sum." not in p.name)
