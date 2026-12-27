"""A server that does not answer fails one file, not the whole list (0.1.12 to 0.1.16).

The per-Run pass called ``SegmentedEngine.fetch()``, which let ``ProbeError`` through;
``ProbeError`` is not an ``AdaptiSeqError``, so the loop over the accessions did not catch it
and every accession after the bad one was dropped without a line in ``fail.log``.
"""

import socket

import pytest

from adaptiseq import core
from adaptiseq.console import ListReporter
from adaptiseq.engine import seam
from adaptiseq.engine.seam import SegmentedEngine
from adaptiseq.options import Options

from .archive import Archive, CountingServer, log_ids, outputs, resolve


@pytest.fixture
def refused():
    """A URL on a port nobody listens on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return f"http://127.0.0.1:{port}/x"


@pytest.fixture
def ncbi(monkeypatch):
    with CountingServer({}) as server:
        yield Archive(monkeypatch, server)


def refuse(monkeypatch, word, url):
    """Send every request whose URL holds ``word`` to the port that refuses."""
    normal = seam._to_https
    monkeypatch.setattr(seam, "_to_https", lambda u: url if word in u else normal(u))


def test_fetch_returns_false_when_the_probe_gets_no_answer(ncbi, refused, monkeypatch, tmp_path):
    refuse(monkeypatch, "SRR100001", refused)
    engine = SegmentedEngine(Options(quiet=True), tmp_path, ListReporter())
    assert engine.fetch("ftp://ftp.sra.ebi.ac.uk/vol1/SRR100001.fastq.gz", "SRR100001.fastq.gz") is False


def test_refused_probe_does_not_stop_the_list(ncbi, refused, monkeypatch, tmp_path):
    refuse(monkeypatch, "SRR100001", refused)
    ncbi.table(tmp_path, "SRR100001", [ncbi.row("SRR100001", ["SRR100001.fastq.gz"])])
    for run in ("SRR100002", "SRR100003"):
        ncbi.table(tmp_path, run, [ncbi.row(run, [ncbi.ena(f"{run}.fastq.gz")])])

    ctx = ncbi.run(tmp_path, ["SRR100001", "SRR100002", "SRR100003"], gzip=True)

    assert ctx.failed                                    # exit status 1
    assert log_ids(tmp_path, "fail.log") == ["SRR100001"]
    assert log_ids(tmp_path, "success.log") == ["SRR100002", "SRR100003"]
    assert outputs(tmp_path) == ["SRR100002.fastq.gz", "SRR100003.fastq.gz"]


def test_gsa_file_already_on_disk_is_verified_although_the_host_refuses(
        ncbi, refused, monkeypatch, tmp_path):
    monkeypatch.setattr(resolve, "gsa_https", lambda link: f"{refused}/{link.rsplit('/', 1)[1]}")
    name = ncbi.gsa("CRA000001", "CRR000001", "CRR000001.fq.gz")
    (tmp_path / name).write_bytes(ncbi.files[f"gsa/CRA000001/CRR000001/{name}"])
    ncbi.table(tmp_path, "CRA000001", [ncbi.gsa_row("CRR000001", [name])])

    ctx = ncbi.run(tmp_path, ["CRA000001"])

    assert not ctx.failed
    assert log_ids(tmp_path, "success.log") == [name]


def test_unexpected_error_in_one_accession_does_not_stop_the_list(monkeypatch, tmp_path, caplog):
    seen = []

    def process(ctx, accession):
        seen.append(accession)
        if accession == "SRR100001":
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(core, "process_accession", process)
    monkeypatch.setattr(core, "_batch_download_phase", lambda ctx, accs: None)
    reporter = ListReporter()

    ctx = core.run(["SRR100001", "SRR100002"], Options(quiet=True), reporter=reporter,
                   workdir=tmp_path)

    assert seen == ["SRR100001", "SRR100002"]
    assert ctx.failed and log_ids(tmp_path, "fail.log") == ["SRR100001"]
    assert "No space left on device" in " ".join(reporter.errors)
    assert "Traceback" in caplog.text
