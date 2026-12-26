"""One section per bug of BUGFIX_CHANGELOG.md, with the same numbers. (Bug 1, a server that
does not answer, is in test_probe_error_in_list.py.)

Offline: the program runs against the local archive in archive.py."""

import os
import signal
import subprocess
import sys
import time

import pytest

from adaptiseq import batch, integrity, merge
from adaptiseq import metadata as meta
from adaptiseq.console import ListReporter
from adaptiseq.engine.seam import SegmentedEngine
from adaptiseq.errors import DownloadError, MergeError, MetadataError
from adaptiseq.options import Options, RunContext, load_accessions

from .archive import Archive, CountingServer, fastq_gz, log_ids, outputs, resolve
from .conftest import FIXTURES, REPO_ROOT
from .test_m1_faults import tools  # noqa: F401  (fixture: fake fasterq-dump and pigz)


@pytest.fixture
def ncbi(monkeypatch):
    with CountingServer({}) as server:
        yield Archive(monkeypatch, server)


def merge_ctx(workdir, rows, mode="ex", files=()):
    """A finished download of ``files`` (name -> content is the name itself) to merge."""
    ctx = RunContext(options=Options(gzip=True, merge=mode, quiet=True),
                     reporter=ListReporter(), workdir=workdir, accession="PRJNA1")
    table = Archive.table(workdir, "PRJNA1", [
        "\t".join([run, "PRJNA1", exp, layout, "", ""]) for run, exp, layout in rows])
    for name in files:
        (workdir / name).write_text(f"<{name.split('.')[0]}>")
    return ctx, table


def content(workdir, name):
    return (workdir / name).read_text()


PAIR = [("SRR100001", "SRX100001", "PAIRED"), ("SRR100002", "SRX100001", "PAIRED")]
PAIR_FILES = ["SRR100001_1.fastq.gz", "SRR100001_2.fastq.gz",
              "SRR100002_1.fastq.gz", "SRR100002_2.fastq.gz"]


# ------------------------------------------------------------ 2. swapped mates

@pytest.mark.parametrize("on_disk, ok", [("AB", True), ("BA", False), ("AA", False)])
def test_02_each_mate_is_compared_with_its_own_md5(ncbi, tmp_path, on_disk, ok):
    names = ["SRR100001_1.fastq.gz", "SRR100001_2.fastq.gz"]
    for name, letter in zip(names, "AB"):
        ncbi.ena(name, fastq_gz(letter))
    ncbi.table(tmp_path, "SRR100001", [ncbi.row("SRR100001", names, "PAIRED")])
    for name, letter in zip(names, on_disk):
        (tmp_path / name).write_bytes(fastq_gz(letter))
    ctx = RunContext(options=Options(gzip=True), workdir=tmp_path, accession="SRR100001")
    assert integrity._gzip_md5_ok(ctx, names)[0] is ok


# ------------------------------------------------------------ 3. unpaired reads

def test_03_merge_keeps_unpaired_reads(tmp_path):
    ctx, table = merge_ctx(tmp_path, PAIR, files=PAIR_FILES + ["SRR100001.fastq.gz",
                                                               "SRR100002.fastq.gz"])
    merge.merge_sra_run(ctx, table)
    assert content(tmp_path, "SRX100001.fastq.gz") == "<SRR100001><SRR100002>"
    assert content(tmp_path, "SRX100001_1.fastq.gz") == "<SRR100001_1><SRR100002_1>"
    assert content(tmp_path, "SRX100001_2.fastq.gz") == "<SRR100001_2><SRR100002_2>"


def test_03_single_run_links_its_unpaired_reads(tmp_path):
    ctx, table = merge_ctx(tmp_path, PAIR[:1], files=PAIR_FILES[:2] + ["SRR100001.fastq.gz"])
    merge.merge_sra_run(ctx, table)
    for part in ("", "_1", "_2"):
        assert content(tmp_path, f"SRX100001{part}.fastq.gz") == f"<SRR100001{part}>"


# ------------------------------------------------------------ 4. interrupted merge

def test_04_a_merge_cut_short_is_completed_by_the_next_one(tmp_path, monkeypatch):
    ctx, table = merge_ctx(tmp_path, PAIR, files=PAIR_FILES)
    real = merge._cat

    def stops_at_mate_2(ctx, inputs, output):
        if "_2." in output:
            raise KeyboardInterrupt
        real(ctx, inputs, output)

    monkeypatch.setattr(merge, "_cat", stops_at_mate_2)
    with pytest.raises(KeyboardInterrupt):
        merge.merge_sra_run(ctx, table)
    monkeypatch.setattr(merge, "_cat", real)
    merge.merge_sra_run(ctx, table)
    assert content(tmp_path, "SRX100001_1.fastq.gz") == "<SRR100001_1><SRR100002_1>"
    assert content(tmp_path, "SRX100001_2.fastq.gz") == "<SRR100001_2><SRR100002_2>"


# ------------------------------------------------------------ 5. Experiment ID prefix

def test_05_merge_compares_whole_experiment_ids(tmp_path):
    ctx, table = merge_ctx(tmp_path, [("SRR100001", "SRX100001", "SINGLE"),
                                      ("SRR100002", "SRX1000012", "SINGLE")],
                           files=["SRR100001.fastq.gz", "SRR100002.fastq.gz"])
    merge.merge_sra_run(ctx, table)
    assert content(tmp_path, "SRX100001.fastq.gz") == "<SRR100001>"
    assert content(tmp_path, "SRX1000012.fastq.gz") == "<SRR100002>"


def test_05_an_older_wrong_merge_is_kept_but_reported(tmp_path):
    ctx, table = merge_ctx(tmp_path, PAIR, files=PAIR_FILES)
    for n in "12":
        (tmp_path / f"SRX100001_{n}.fastq.gz").write_text("something else")
    merge.merge_sra_run(ctx, table)
    assert content(tmp_path, "SRX100001_1.fastq.gz") == "something else"
    assert "is not the sum of its 2 file(s)" in " ".join(ctx.reporter.infos)


# ------------------------------------------------------------ 6. Run ID prefix

@pytest.mark.parametrize("skip_md5", [False, True])
def test_06_a_run_never_gets_the_file_of_a_longer_run_id(ncbi, tmp_path, skip_md5):
    rows = []
    for run in ("SRR1000012", "SRR100001"):
        rows.append(ncbi.row(run, [ncbi.ena(f"{run}.fastq.gz")]))
    ncbi.table(tmp_path, "PRJNA1", rows)
    ctx = ncbi.run(tmp_path, ["PRJNA1"], gzip=True, skip_md5=skip_md5)
    assert not ctx.failed
    for run in ("SRR1000012", "SRR100001"):
        name = f"{run}.fastq.gz"
        assert (tmp_path / name).read_bytes() == fastq_gz(name)
    ctx.accession = "PRJNA1"
    assert [u.rsplit("/", 1)[1] for u in resolve.resolve_sra_urls(ctx, "SRR100001")] == [
        "SRR100001.fastq.gz"]


# ------------------------------------------------------------ 7. one 404 slows the rest

def test_07_a_missing_first_file_does_not_put_the_others_on_one_connection(ncbi, tmp_path):
    big = [ncbi.ena(f"SRR10000{i}.fastq.gz", os.urandom(6_000_000)) for i in (2, 3)]
    ncbi.table(tmp_path, "PRJNA1", [ncbi.row("SRR100001", ["SRR100001.fastq.gz"])]
               + [ncbi.row(n[:9], [n]) for n in big])
    ncbi.run(tmp_path, ["PRJNA1"], gzip=True, jobs=1, segment_size=1_000_000)
    for name in big:
        starts = {s for n, s in ncbi.server.range_starts if n.endswith(name)}
        assert len(starts) >= 3, f"{name} was fetched over one connection"


# ------------------------------------------------------------ 8 and 9. stopping

CHILD = """
import os, signal, sys
if os.environ.get("BACKGROUND"):         # what a shell does for "command &" in a script
    signal.signal(signal.SIGINT, signal.SIG_IGN)
from adaptiseq import cli
from adaptiseq.engine import seam, segmented
base = os.environ["ARCHIVE"]
seam._to_https = lambda url: base + url.split("://", 1)[1].split("/", 1)[1]
async def no_ftp(*a, **k): return None, False, False
seam.probe_ftp = no_ftp
segmented.CHECKPOINT_S = float(os.environ.get("CHECKPOINT_S", "10"))
cli._cli_preflight = lambda *a, **k: None
sys.exit(cli.main(["-i", "SRR100001", "-g", "-o", *sys.argv[1:]]))
"""


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="POSIX signals")
@pytest.mark.parametrize("sig, code, background", [
    ("SIGINT", 130, False), ("SIGTERM", 143, False), ("SIGTERM", 143, True), ("SIGKILL", -9, False)])
def test_08_09_stop_at_once_and_resume(ncbi, tmp_path, sig, code, background):
    size = 6_000_000
    name = ncbi.ena("SRR100001.fastq.gz", os.urandom(size))
    ncbi.table(tmp_path, "SRR100001", [ncbi.row("SRR100001", [name])])
    path = "vol1/fastq/x/" + name
    ncbi.server.throttle[path] = (500_000, None)          # 12 s for the whole file
    env = {**os.environ, "ARCHIVE": ncbi.server.url(""), "PYTHONPATH": str(REPO_ROOT)}
    if sig == "SIGKILL":           # nothing can be saved then: the checkpoints must do
        env["CHECKPOINT_S"] = "0.3"
    if background:
        env["BACKGROUND"] = "1"
    cmd = [sys.executable, "-c", CHILD, str(tmp_path)]
    part = tmp_path / f"{name}.part"

    child = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 15
        while not (part.exists() and part.stat().st_size > 1_500_000):
            assert child.poll() is None and time.monotonic() < deadline, "did not start"
            time.sleep(0.05)
        child.send_signal(getattr(signal, sig))
        child.communicate(timeout=8)          # it used to go on with the download
    finally:
        child.kill()
        child.communicate()
    assert child.returncode == code
    assert not (tmp_path / name).exists() and part.exists()

    ncbi.server.throttle.clear()
    ncbi.server.range_starts.clear()
    done = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
    assert done.returncode == 0, done.stdout.decode()
    assert (tmp_path / name).read_bytes() == ncbi.files[path]
    # Each request below 1 MB would be a part that had arrived already (0 is the range probe).
    assert [s for _, s in ncbi.server.range_starts if s > 0], "started again from the beginning"
    assert min(s for _, s in ncbi.server.range_starts if s > 0) > 1_000_000


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="POSIX signals")
def test_08_09_a_running_ascp_is_stopped_too(ncbi, tmp_path):
    tool, out = tmp_path / "bin", tmp_path / "out"
    tool.mkdir(), out.mkdir()
    (tool / "ascp").write_text(f"#!/bin/sh\necho $$ > {tmp_path}/pid\nexec sleep 60\n")
    (tool / "ascp").chmod(0o755)
    (tool / "aspera_bypass_rsa.pem").write_text("key")
    ncbi.table(out, "SRR100001", [ncbi.row("SRR100001", ["SRR100001.fastq.gz"])])
    env = {**os.environ, "ARCHIVE": ncbi.server.url(""), "PYTHONPATH": str(REPO_ROOT),
           "PATH": f"{tool}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path)}
    child = subprocess.Popen([sys.executable, "-c", CHILD, str(out), "-a"], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    pid = 0
    try:
        deadline = time.monotonic() + 15
        while not ((tmp_path / "pid").exists() and (tmp_path / "pid").read_text().strip()):
            assert child.poll() is None and time.monotonic() < deadline, "did not start"
            time.sleep(0.05)
        pid = int((tmp_path / "pid").read_text())
        child.send_signal(signal.SIGTERM)
        child.communicate(timeout=8)
        assert child.returncode == 143
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        if pid:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        child.kill()
        child.communicate()


# ------------------------------------------------------------ 10. -k hides failures

def test_10_k_reports_a_failed_download(ncbi, tmp_path):
    ncbi.table(tmp_path, "PRJNA1", [ncbi.row("SRR100001", ["SRR100001.fastq.gz"]),
                                    ncbi.row("SRR100002", [ncbi.ena("SRR100002.fastq.gz")])])
    ctx = ncbi.run(tmp_path, ["PRJNA1"], gzip=True, skip_md5=True)
    assert ctx.failed and log_ids(tmp_path, "fail.log") == ["SRR100001"]
    assert outputs(tmp_path) == ["SRR100002.fastq.gz"]

    ncbi.ena("SRR100001.fastq.gz")            # it is there on the next try
    ctx = ncbi.run(tmp_path, ["PRJNA1"], gzip=True, skip_md5=True)
    assert not ctx.failed and log_ids(tmp_path, "fail.log") == []
    assert log_ids(tmp_path, "success.log") == []         # -k never writes it


def test_10_k_reports_a_failed_gsa_download(ncbi, tmp_path):
    ncbi.table(tmp_path, "CRA000001", [ncbi.gsa_row("CRR000001", ["CRR000001.fq.gz"])])
    ctx = ncbi.run(tmp_path, ["CRA000001"], skip_md5=True)
    assert ctx.failed and log_ids(tmp_path, "fail.log") == ["CRR000001.fq.gz"]


# ------------------------------------------------------------ 11. GSA Run without a link

def test_11_a_gsa_run_without_a_link_is_a_failure(ncbi, tmp_path):
    good = ncbi.gsa("CRA000001", "CRR000002", "CRR000002.fq.gz")
    ncbi.table(tmp_path, "CRA000001", [ncbi.gsa_row("CRR000001", ["CRR000001.fq.gz"], links=False),
                                       ncbi.gsa_row("CRR000002", [good])])
    ctx = ncbi.run(tmp_path, ["CRA000001"])
    assert ctx.failed and log_ids(tmp_path, "fail.log") == ["CRR000001"]
    assert log_ids(tmp_path, "success.log") == [good]

    ncbi.table(tmp_path, "CRR000001", [ncbi.gsa_row("CRR000001", ["CRR000001.fq.gz"], links=False)])
    with pytest.raises(DownloadError):
        ncbi.run(tmp_path, ["CRR000001"])


# ------------------------------------------------------------ 12. table without Runs

def test_12_a_table_without_runs_is_not_a_success(ncbi, tmp_path, monkeypatch):
    fetched = []

    def empty_again(ctx, accession):
        fetched.append(accession)
        return ncbi.table(tmp_path, accession, [])

    monkeypatch.setattr(meta, "get_sra_metadata", empty_again)
    ncbi.table(tmp_path, "PRJNA1", [])
    with pytest.raises(MetadataError):
        ncbi.run(tmp_path, ["PRJNA1"], gzip=True)
    assert fetched                         # the saved empty table was not trusted


@pytest.mark.parametrize("text", ["<html>\n<title>Maintenance</title>\n</html>\n",
                                  "run_accession\tfastq_ftp\n", ""])
def test_12_only_a_table_with_runs_is_reused(tmp_path, text):
    path = tmp_path / "PRJNA1.metadata.tsv"
    path.write_text(text)
    assert not meta.sra_table_usable(path)
    assert not meta.gsa_csv_has_rows(path)


# ------------------------------------------------------------ 13. another format later

def test_13_g_and_then_the_sra_file(ncbi, tmp_path):
    ncbi.sra("SRR100001")
    ncbi.table(tmp_path, "SRR100001", [ncbi.row("SRR100001", [ncbi.ena("SRR100001.fastq.gz")])])
    ncbi.run(tmp_path, ["SRR100001"], gzip=True)
    assert outputs(tmp_path) == ["SRR100001.fastq.gz"]
    ctx = ncbi.run(tmp_path, ["SRR100001"])
    assert not ctx.failed and outputs(tmp_path) == ["SRR100001", "SRR100001.fastq.gz"]
    assert log_ids(tmp_path, "success.log") == ["SRR100001"]       # listed once


def test_13_g_and_then_q(ncbi, tmp_path, tools):  # noqa: F811
    ncbi.sra("SRR100001")
    ncbi.table(tmp_path, "SRR100001", [ncbi.row("SRR100001", [ncbi.ena("SRR100001.fastq.gz")])])
    ncbi.run(tmp_path, ["SRR100001"], gzip=True)
    ctx = ncbi.run(tmp_path, ["SRR100001"], fastq=True)
    assert not ctx.failed
    assert {"SRR100001_1.fastq", "SRR100001_2.fastq"} <= set(outputs(tmp_path))


# ------------------------------------------------------------ 14. one unavailable Run

@pytest.mark.parametrize("no_fallback", [False, True])
def test_14_one_unavailable_run_does_not_stop_its_project(ncbi, tmp_path, no_fallback):
    ncbi.sra_link = lambda srr: ""                    # NCBI has no file either
    ncbi.table(tmp_path, "PRJNA1", [
        ncbi.row("SRR100001"),
        ncbi.row("SRR100002", [ncbi.ena("SRR100002.fastq.gz")]),
        ncbi.row("SRR100003", [ncbi.ena("SRR100003.fastq.gz")])])
    ctx = ncbi.run(tmp_path, ["PRJNA1"], gzip=True, no_sra_fallback=no_fallback)
    assert ctx.failed and log_ids(tmp_path, "fail.log") == ["SRR100001"]
    assert log_ids(tmp_path, "success.log") == ["SRR100002", "SRR100003"]


# ------------------------------------------------------------ 15. merge after a failed Run

def test_15_a_failed_run_blocks_only_its_own_experiment(ncbi, tmp_path):
    def row(run, exp, ok=True):
        name = f"{run}.fastq.gz"
        return ncbi.row(run, [ncbi.ena(name) if ok else name], exp=exp)

    ncbi.table(tmp_path, "PRJNA1", [row("SRR100001", "SRX100001"),
                                    row("SRR100002", "SRX100001", ok=False),
                                    row("SRR100003", "SRX100002"), row("SRR100004", "SRX100002")])
    ncbi.table(tmp_path, "PRJNA2", [row("SRR100005", "SRX100003")])
    ctx = ncbi.run(tmp_path, ["PRJNA1", "PRJNA2"], gzip=True, merge="ex")
    assert ctx.failed
    assert [n for n in outputs(tmp_path) if n.startswith("SRX")] == [
        "SRX100002.fastq.gz", "SRX100003.fastq.gz"]
    assert log_ids(tmp_path, "fail.log") == ["SRR100002", "PRJNA1"]
    assert "SRX100001 (SRR100002 failed)" in " ".join(ctx.reporter.errors)


def test_15_a_run_cut_short_is_not_merged(tmp_path):
    ctx, table = merge_ctx(tmp_path, PAIR, files=PAIR_FILES[:3])     # one mate is missing
    with pytest.raises(MergeError, match="SRR100002_2.fastq.gz can't be found"):
        merge.merge_sra_run(ctx, table)
    assert not list(tmp_path.glob("SRX*"))


def test_15_runs_removed_after_the_merge_are_not_missed(tmp_path):
    ctx, table = merge_ctx(tmp_path, PAIR, files=PAIR_FILES)
    merge.merge_sra_run(ctx, table)
    for name in PAIR_FILES:
        (tmp_path / name).unlink()
    merge.merge_sra_run(ctx, table)
    assert "has been merged, skip" in ctx.reporter.infos[-1]


# ------------------------------------------------------------ 16. single and paired Runs

def test_16_a_study_with_single_and_paired_runs(tmp_path):
    ctx, table = merge_ctx(
        tmp_path, [("SRR100001", "SRX100001", "SINGLE"), ("SRR100002", "SRX100002", "PAIRED"),
                   ("SRR100003", "SRX100003", "PAIRED")], mode="st",
        files=["SRR100001.fastq.gz", "SRR100002_1.fastq.gz", "SRR100002_2.fastq.gz",
               "SRR100003_1.fastq.gz", "SRR100003_2.fastq.gz"])
    merge.merge_sra_run(ctx, table)
    assert content(tmp_path, "PRJNA1.fastq.gz") == "<SRR100001>"
    assert content(tmp_path, "PRJNA1_1.fastq.gz") == "<SRR100002_1><SRR100003_1>"
    assert content(tmp_path, "PRJNA1_2.fastq.gz") == "<SRR100002_2><SRR100003_2>"


def test_16_runs_split_differently_are_refused(tmp_path):
    ctx, table = merge_ctx(tmp_path, PAIR, files=PAIR_FILES + ["SRR100002_3.fastq.gz"])
    with pytest.raises(MergeError, match="different numbers of files"):
        merge.merge_sra_run(ctx, table)
    assert not list(tmp_path.glob("SRX*"))


# ------------------------------------------------------------ 17. "paired", but one file

def test_17_a_paired_run_with_one_file_gets_no_broken_links(tmp_path):
    ctx, table = merge_ctx(tmp_path, PAIR[:1], files=["SRR100001.fastq.gz"])
    for n in "12":                               # left by an earlier version
        os.symlink(f"SRR100001_{n}.fastq.gz", tmp_path / f"SRX100001_{n}.fastq.gz")
    merge.merge_sra_run(ctx, table)
    assert outputs(tmp_path) == ["SRR100001.fastq.gz", "SRX100001.fastq.gz"]
    assert content(tmp_path, "SRX100001.fastq.gz") == "<SRR100001>"


# ------------------------------------------------------------ 18. GSA md5 by file name

def test_18_a_gsa_file_is_not_compared_with_the_md5_of_a_longer_name(ncbi, tmp_path):
    names = [ncbi.gsa("CRA000001", "CRR000011", "11_R1.fq.gz"),
             ncbi.gsa("CRA000001", "CRR000001", "1_R1.fq.gz")]
    ncbi.table(tmp_path, "CRA000001", [ncbi.gsa_row("CRR000011", names[:1]),
                                       ncbi.gsa_row("CRR000001", names[1:])])
    ctx = ncbi.run(tmp_path, ["CRA000001"])
    assert not ctx.failed and outputs(tmp_path) == sorted(names)
    assert sorted(log_ids(tmp_path, "success.log")) == sorted(names)


# ------------------------------------------------------------ 19. GSA Run ID prefix

def test_19_asking_for_one_gsa_run_selects_only_that_run(tmp_path):
    table = Archive.table(tmp_path, "CRA000001", ["CRR0000012,C,2021,fastq,a.fq.gz,1,,CRX2,t,CRA1",
                                                  "CRR000001,C,2021,fastq,b.fq.gz,1,,CRX1,t,CRA1"])
    meta._filter_rows_containing(table, tmp_path / "out.csv", "CRR000001")
    rows = (tmp_path / "out.csv").read_text().splitlines()[1:]
    assert [r.split(",")[0] for r in rows] == ["CRR000001"]


# ------------------------------------------------------------ 20. same GSA file name twice

def test_20_two_gsa_runs_with_the_same_file_name(ncbi, tmp_path):
    for crr in ("CRR000001", "CRR000002"):
        ncbi.gsa("CRA000001", crr, "S1_R1.fq.gz")
    ncbi.table(tmp_path, "CRA000001", [ncbi.gsa_row(crr, ["S1_R1.fq.gz"])
                                       for crr in ("CRR000001", "CRR000002")])
    ctx = ncbi.run(tmp_path, ["CRA000001"], merge="ex")
    assert not ctx.failed
    first, second = (ncbi.files[f"gsa/CRA000001/CRR00000{i}/S1_R1.fq.gz"] for i in (1, 2))
    assert (tmp_path / "S1_R1.fq.gz").read_bytes() == first
    assert (tmp_path / "CRR000002_S1_R1.fq.gz").read_bytes() == second
    assert (tmp_path / "CRX000001_S1_R1.fq.gz").read_bytes() == first + second

    ncbi.server.requests.clear()           # the same names again on a re-run
    ncbi.run(tmp_path, ["CRA000001"])
    assert ncbi.server.requests == []


# ------------------------------------------------------------ 21. NCBI link with a version

def test_21_an_ncbi_link_with_a_version_is_downloaded_once(ncbi, tmp_path):
    data = os.urandom(5000)
    ncbi.sra("SRR100001.1", data)
    ncbi.sra_link = lambda srr: ncbi.server.url(f"sra/{srr}.1")
    ncbi.table(tmp_path, "SRR100001", [ncbi.row("SRR100001")])
    ctx = ncbi.run(tmp_path, ["SRR100001"])
    assert not ctx.failed and outputs(tmp_path) == ["SRR100001"]
    assert (tmp_path / "SRR100001").read_bytes() == data
    # one range probe for the host, at most one for the file, one download
    assert len(ncbi.server.requests) <= 3


# ------------------------------------------------------------ 22. overlapping accessions

def test_22_a_run_of_two_accessions_is_downloaded_once(ncbi, tmp_path):
    name = ncbi.ena("SRR100001.fastq.gz", os.urandom(200_000))
    for acc in ("PRJNA1", "SRX100001"):
        ncbi.table(tmp_path, acc, [ncbi.row("SRR100001", [name])])
    tasks, unresolved = batch.resolve_all(["PRJNA1", "SRX100001"], Options(gzip=True), tmp_path)
    assert [t.save_path for t in tasks] == [name] and not unresolved
    ctx = ncbi.run(tmp_path, ["PRJNA1", "SRX100001"], gzip=True)
    assert not ctx.failed and log_ids(tmp_path, "success.log") == ["SRR100001"]


# ------------------------------------------------------------ 23. files moved away

@pytest.mark.parametrize("gzip_mode", [True, False])
def test_23_files_moved_away_are_not_downloaded_again(ncbi, tmp_path, gzip_mode):
    ncbi.sra("SRR100001")
    ncbi.table(tmp_path, "SRR100001", [ncbi.row("SRR100001", [ncbi.ena("SRR100001.fastq.gz")])])
    ncbi.run(tmp_path, ["SRR100001"], gzip=gzip_mode)
    for name in outputs(tmp_path):
        (tmp_path / name).unlink()
    ncbi.server.requests.clear()
    ctx = ncbi.run(tmp_path, ["SRR100001"], gzip=gzip_mode)
    assert not ctx.failed and ncbi.server.requests == [] and outputs(tmp_path) == []


def test_23_one_lost_mate_is_downloaded_again(ncbi, tmp_path):
    names = [ncbi.ena(f"SRR100001_{n}.fastq.gz") for n in "12"]
    ncbi.table(tmp_path, "SRR100001", [ncbi.row("SRR100001", names, "PAIRED")])
    ncbi.run(tmp_path, ["SRR100001"], gzip=True)
    (tmp_path / names[1]).unlink()
    ctx = ncbi.run(tmp_path, ["SRR100001"], gzip=True)
    assert not ctx.failed and outputs(tmp_path) == names


# ------------------------------------------------------------ 24. list files from Windows

@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_24_list_file_with_bom_and_spaces(tmp_path, encoding):
    path = tmp_path / "list.txt"
    path.write_bytes("SRR100001\r\nSRR100002 \r\n\r\n\tSRR100003\r\n".encode(encoding))
    assert load_accessions(str(path)) == ["SRR100001", "SRR100002", "SRR100003"]


# ------------------------------------------------------------ 25. quoted commas

def test_25_gsa_center_name_with_a_comma(ncbi, tmp_path):
    runs = ("CRR000001", "CRR000002")
    center = '"Institute of Genomics, Chinese Academy of Sciences"'
    ncbi.table(tmp_path, "CRA000001", [
        ncbi.gsa_row(crr, [ncbi.gsa("CRA000001", crr, f"{crr}.fq.gz")], center=center)
        for crr in runs])
    ctx = ncbi.run(tmp_path, ["CRA000001"], merge="ex")
    assert not ctx.failed
    assert (tmp_path / "CRX000001.fq.gz").read_bytes() == b"".join(
        ncbi.files[f"gsa/CRA000001/{crr}/{crr}.fq.gz"] for crr in runs)


def test_25_gsa_merge_joins_mates_by_name_not_by_position(tmp_path):
    ctx, _ = merge_ctx(tmp_path, [])
    files = {"CRR000001": ["CRR000001_f1.fq.gz", "CRR000001_r2.fq.gz"],
             "CRR000002": ["CRR000002_r2.fq.gz", "CRR000002_f1.fq.gz"]}      # other order
    rows = [f"{crr},C,2021,fastq,{'|'.join(n)},1|1,{'|'.join('ftp://x/' + i for i in n)},CRX000001,t,CRA1"
            for crr, n in files.items()]
    for names in files.values():
        for name in names:
            (tmp_path / name).write_text(f"<{name.split('.')[0]}>")
    merge.merge_gsa_run(ctx, Archive.table(tmp_path, "CRA1", rows))
    assert content(tmp_path, "CRX000001_f1.fq.gz") == "<CRR000001_f1><CRR000002_f1>"
    assert content(tmp_path, "CRX000001_r2.fq.gz") == "<CRR000001_r2><CRR000002_r2>"


# ------------------------------------------------------------ 26. -a and NCBI-only Runs

def test_26_a_run_only_ncbi_has_is_not_given_to_ascp(ncbi, tmp_path, monkeypatch):
    asked = []
    data = b"sra from ncbi"
    ncbi.sra("SRR100001", data)
    ncbi.table(tmp_path, "SRR100001", [ncbi.row("SRR100001")])
    monkeypatch.setattr(SegmentedEngine, "fetch_aspera",
                        lambda self, link, db, **k: asked.append(link) or False)
    ctx = ncbi.run(tmp_path, ["SRR100001"], aspera=True)
    assert asked == [] and not ctx.failed
    assert (tmp_path / "SRR100001").read_bytes() == data


# ------------------------------------------------------------ 27. --no-sra-fallback

def test_27_the_table_ena_sends_is_recognised_as_enas():
    table = next((FIXTURES / "SRR7706354").glob("*.tsv"))
    assert meta.is_ena_tsv(table)
    assert meta.sra_table_usable(table, no_sra_fallback=True)
