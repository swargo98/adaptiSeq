"""Bugs 28 and up of BUGFIX_CHANGELOG.md, with the same numbers: found by running the program
against servers that misbehave, with full disks, kills, and several processes in one folder.

Offline, like test_bugfixes.py."""

import asyncio
import errno
import os
import random
import socket
import subprocess
import sys
import threading
import time

import pytest

from adaptiseq import cli, commit, core, integrity, logs, merge, net
from adaptiseq import metadata as meta
from adaptiseq.accession import read_table
from adaptiseq.batch import BatchDownloader, DownloadTask
from adaptiseq.console import AnsiReporter, NullReporter
from adaptiseq.engine import classic, ftp, segmented
from adaptiseq.engine.ratelimit import HostGuard
from adaptiseq.engine.seam import SegmentedEngine
from adaptiseq.errors import PreflightError
from adaptiseq.options import Options, RunContext
from adaptiseq.outputs import gsa_save_name

from .archive import ENA, GSA_COLUMNS, Archive, CountingServer, fastq_gz, log_ids, outputs, resolve
from .conftest import REPO_ROOT
from .faulty_servers import FaultyServer, FtpServer
from .test_bugfixes import merge_ctx
from .test_m1_faults import tools  # noqa: F401  (fixture: fake fasterq-dump and pigz)

MB = 1024 * 1024
DATA = random.Random(28).randbytes(4 * MB)
NAMES = ["SRR100001_1.fastq.gz", "SRR100001_2.fastq.gz"]
NO_SPACE = OSError(errno.ENOSPC, "No space left on device")


@pytest.fixture
def ncbi(monkeypatch):
    with CountingServer({}) as server:
        yield Archive(monkeypatch, server)


@pytest.fixture
def faulty(monkeypatch):
    """A server with one 4 MiB file; the waits between retries are short."""
    with FaultyServer({"f.gz": DATA}) as server:
        Archive(monkeypatch, server)
        yield server


def fetch(server, workdir, **options):
    options = {"segment_size": MB, "max_segments": 4, "quiet": True, **options}
    engine = SegmentedEngine(Options(**options), workdir, NullReporter())
    return engine.fetch(server.url("f.gz"), "f.gz")


def half_done(workdir, done=(1, 2, 3), part=None):
    """A stopped download: 4 segments, those in ``done`` complete."""
    segments = [(i * MB, (i + 1) * MB - 1) for i in range(4)]
    body = bytearray(4 * MB)
    for i in done:
        a, b = segments[i]
        body[a:b + 1] = DATA[a:b + 1]
    (workdir / "f.gz.part").write_bytes(bytes(body) if part is None else part)
    segmented.write_part_meta(str(workdir / "f.gz.part.meta"), 4 * MB, segments, set(done))


def paired_run(ncbi, workdir):
    for name in NAMES:
        ncbi.ena(name)
    ncbi.table(workdir, "SRR100001", [ncbi.row("SRR100001", NAMES, "PAIRED")])


# -------------------------------------------------- 28. a busy server on resuming

def test_28_a_busy_server_does_not_cost_the_progress(faulty, tmp_path):
    half_done(tmp_path)
    faulty.policy = lambda n, name, rng: {"status": 503} if n == 0 else {}
    assert fetch(faulty, tmp_path)
    assert (tmp_path / "f.gz").read_bytes() == DATA
    starts = [int(r[6:].split("-")[0]) for _, r in faulty.requests if r and r != "bytes=0-0"]
    assert starts and max(starts) < MB          # only what was missing


def test_28_no_hole_after_a_failed_plain_download(faulty, tmp_path):
    half_done(tmp_path)
    faulty.policy = lambda n, name, rng: ({"status": 503} if n == 0 else
                                          {"cut": .1} if rng is None else
                                          {"status": 503} if n < 40 else {})
    fetch(faulty, tmp_path)
    faulty.policy = lambda n, name, rng: {}
    assert fetch(faulty, tmp_path)
    assert (tmp_path / "f.gz").read_bytes() == DATA


# ------------------------------------------------ 29. an answer that is cut short

def test_29_a_cut_answer_without_a_length_is_refused(faulty, tmp_path):
    faulty.policy = lambda n, name, rng: ({"no_range": 1} if rng else
                                          {"no_length": 1, "cut": .5})
    assert not fetch(faulty, tmp_path)
    assert not (tmp_path / "f.gz").exists()


# ----------------------------------------------- 30. a .gz sent with a gzip label

@pytest.mark.parametrize("no_range", [False, True])
def test_30_the_bytes_of_a_gz_file_are_kept(faulty, tmp_path, no_range):
    faulty.files["f.gz"] = fastq_gz("ACGT" * 5000)
    faulty.policy = lambda n, name, rng: {"headers": {"Content-Encoding": "gzip"},
                                          "no_range": no_range}
    assert fetch(faulty, tmp_path)
    assert (tmp_path / "f.gz").read_bytes() == faulty.files["f.gz"]


# ------------------------------------------- 31. resume notes that do not fit the file

@pytest.mark.parametrize("part", [b"", DATA[:MB]])
def test_31_notes_that_claim_more_than_the_file_holds(faulty, tmp_path, part):
    half_done(tmp_path, done=(1, 2, 3), part=part)
    assert fetch(faulty, tmp_path)
    assert (tmp_path / "f.gz").read_bytes() == DATA


@pytest.mark.parametrize("notes", ["[1]", "{", '{"file_size": 4194304, "segments": 3}',
                                   '{"file_size": 4194304, "segments": [["a", 1]]}',
                                   '{"file_size": 4194304, "segments": [[0, Infinity]]}',
                                   '{"file_size": 4194304, "segments": [[0, 4194303]], '
                                   '"partial_offsets": {"0": Infinity}}'])
def test_31_damaged_notes(faulty, tmp_path, notes):
    (tmp_path / "f.gz.part").write_bytes(b"x")
    (tmp_path / "f.gz.part.meta").write_text(notes)
    assert fetch(faulty, tmp_path)
    assert (tmp_path / "f.gz").read_bytes() == DATA


# ------------------------------------------------ 32. the disk takes only a part

def test_32_a_partial_write_is_continued(faulty, tmp_path, monkeypatch):
    real = os.pwrite
    monkeypatch.setattr(os, "pwrite", lambda fd, data, at: real(fd, bytes(data[:50_000]), at))
    assert fetch(faulty, tmp_path)
    assert (tmp_path / "f.gz").read_bytes() == DATA


# --------------------------------------------------------------- 33, 34. FTP

def test_33_ftp_segments_are_not_failures(tmp_path):
    guard = HostGuard(8)

    async def body(port):
        d = ftp.FtpSegmentedDownloader(f"ftp://127.0.0.1:{port}/f.gz", str(tmp_path / "f.gz"),
                                       segment_size=2 * MB, max_segments=6, host_guard=guard)
        return await asyncio.wait_for(d.download(), 30)

    with FtpServer(DATA * 3) as server:
        assert asyncio.run(body(server.port))
        assert (tmp_path / "f.gz").read_bytes() == DATA * 3
        assert guard.trips == [] and guard.cap_of("127.0.0.1") == 8
        until = time.time() + 3
        while server.open and time.time() < until:
            time.sleep(.05)
        assert server.open == 0


def test_34_a_silent_ftp_server_is_given_up(monkeypatch):
    monkeypatch.setattr(ftp, "PROBE_TIMEOUT_S", .3, raising=False)
    monkeypatch.setattr(ftp, "CONNECT_TIMEOUT_S", .3, raising=False)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        port = silent.getsockname()[1]
        size, _rest, _many = asyncio.run(asyncio.wait_for(ftp.probe_ftp("127.0.0.1", port, "/x"), 8))
    assert size is None


# ---------------------------------------------------------------- 35, 36. wget

def test_35_wget_has_time_limits(monkeypatch, tmp_path):
    calls = []

    def record(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(net.subprocess, "run", record)
    net.wget_to_file("http://x/a", tmp_path / "a")
    net.wget_capture("http://x/a")
    net.wget_spider_size("http://x/a", ftp=False)
    assert len(calls) == 3
    for cmd in calls:
        for limit in ("--connect-timeout=", "--read-timeout=", "--tries="):
            assert any(a.startswith(limit) for a in cmd), cmd


def test_36_a_file_name_is_not_run_by_the_shell(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("$(touch INJECTED)", "`touch INJECTED`", "a;touch INJECTED"):
        net.wget_spider_size(f"http://127.0.0.1:9/{name}", ftp=False)
    assert list(tmp_path.iterdir()) == []


# ------------------------------------------------------ 37. a worker that dies

def pool(server, workdir, names, **options):
    options = {"jobs": 1, "quiet": True, "adaptive": False, **options}
    opts = Options(**options)
    engine = SegmentedEngine(opts, workdir, NullReporter())
    down = BatchDownloader(engine, opts, workdir, NullReporter())
    return down, [DownloadTask(server.url(n), n, "A") for n in names]


def test_37_damaged_notes_do_not_hang_the_run(ncbi, tmp_path):
    ncbi.files.update(a=b"a" * 100, b=b"b" * 100)
    (tmp_path / "a.part.meta").write_text("[1]")
    down, tasks = pool(ncbi.server, tmp_path, "ab")
    assert asyncio.run(asyncio.wait_for(down.run(tasks), 10)) == set()
    assert (tmp_path / "a").read_bytes() == b"a" * 100
    assert (tmp_path / "b").read_bytes() == b"b" * 100


def test_37_an_unexpected_error_costs_one_file(ncbi, tmp_path, monkeypatch):
    ncbi.files.update(a=b"a" * 100, b=b"b" * 100)
    down, tasks = pool(ncbi.server, tmp_path, "ab")
    real = down._tail_segments

    def fails(queue, guard, task):
        if task.save_path == "a":
            raise ValueError("a bug")
        return real(queue, guard, task)
    monkeypatch.setattr(down, "_tail_segments", fails)
    monkeypatch.setattr("adaptiseq.batch._resume_progress",
                        lambda p: 1 // 0 if p.name == "a" else 0)
    assert asyncio.run(asyncio.wait_for(down.run(tasks), 10)) == {"a"}
    assert (tmp_path / "b").exists()


# ------------------------------------------------------------ 38. NCBI's table

def test_38_a_comma_inside_quotes_does_not_move_columns(tmp_path):
    table = tmp_path / "t.tsv"
    table.write_text('Run,LibraryName,Experiment\nSRR100001,"liver, day 3",SRX100001\n')
    meta._comma_to_tab_inplace(table)
    assert table.read_text().splitlines()[1].split("\t") == ["SRR100001", "liver, day 3", "SRX100001"]


def test_38_only_run_ids_are_runs():
    text = "Run\tExperiment\nSRR100001\tSRX100001\n\nRun\tExperiment\nSRR100002\tSRX100001\n"
    assert meta.table_runs(text) == ["SRR100001", "SRR100002"]


# --------------------------------------------------- 39. logs of several processes

WRITER = """
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from adaptiseq import logs
d, k = Path(sys.argv[2]), int(sys.argv[3])
for i in range(100):
    logs.mark_fail(d, f"ERR{k}{i:05d}")
    logs.mark_fail(d, f"SRR{k}{i:05d}")
    logs.mark_success(d, f"SRR{k}{i:05d}")      # rewrites fail.log without that line
"""


def test_39_no_line_is_lost(tmp_path):
    procs = [subprocess.Popen([sys.executable, "-c", WRITER, str(REPO_ROOT), str(tmp_path), str(k)])
             for k in range(1, 5)]
    assert [p.wait(60) for p in procs] == [0] * 4
    for name, letter in (("fail.log", "E"), ("success.log", "S")):
        assert sorted(log_ids(tmp_path, name)) == \
            [f"{letter}RR{k}{i:05d}" for k in range(1, 5) for i in range(100)]


def test_39_a_last_line_without_newline(tmp_path):
    (tmp_path / "success.log").write_text("date\tSRR100001")
    logs.mark_success(tmp_path, "SRR100002")
    assert log_ids(tmp_path, "success.log") == ["SRR100001", "SRR100002"]


# ---------------------------------------------- 40. file systems without locks

def test_40_no_file_locks(ncbi, tmp_path, tools, monkeypatch):  # noqa: F811
    def unsupported(*a):
        raise OSError(errno.ENOSYS, "Function not implemented")
    monkeypatch.setattr("fcntl.flock", unsupported)
    work = tmp_path / "out"
    work.mkdir()
    ncbi.sra("SRR100001")
    ncbi.table(work, "SRR100001", [ncbi.row("SRR100001")])
    assert not ncbi.run(work, ["SRR100001"], fastq=True).failed
    assert log_ids(work, "success.log") == ["SRR100001"]
    assert gsa_save_name(work, "CRR000001", "S1_R1.fq.gz") == "S1_R1.fq.gz"


# ------------------------------------------- 41. nothing is left of a failed fetch

def cut_wget(text, code=4):
    def wget(url, out, **k):
        with open(out, "w") as fh:
            fh.write(text)
        return code
    return wget


@pytest.mark.parametrize("what", ["xlsx", "key", "md5"])
def test_41_a_failed_fetch_leaves_no_file(tmp_path, monkeypatch, what):
    ctx = RunContext(options=Options(quiet=True), workdir=tmp_path, accession="CRA000001")
    (tmp_path / "CRA000001.metadata.csv").write_text("gsa/CRA000001\n")
    before = sorted(tmp_path.iterdir())
    if what == "xlsx":
        monkeypatch.setattr(meta, "wget_to_file", cut_wget(""))
        meta.get_gsa_xlsx(ctx, "CRA000001")
    if what == "key":
        monkeypatch.setattr(classic, "wget_to_file", cut_wget("-----BEGIN"))
        with pytest.raises(PreflightError):
            classic.ClassicEngine(ctx.options, tmp_path)._ensure_gsa_key()
    if what == "md5":
        monkeypatch.setattr(integrity, "GSA_MD5_ATTEMPTS", 1)
        monkeypatch.setattr(integrity, "wget_to_file", cut_wget("0123  /CRA000001/CRR0"))
        integrity.ensure_gsa_md5(ctx, "CRA000001")
    assert sorted(tmp_path.iterdir()) == before


# ------------------------------------------------------- 42. a cut GSA table

def test_42_a_cut_gsa_table_is_fetched_again(ncbi, tmp_path, monkeypatch):
    runs = ["CRR000001", "CRR000002", "CRR000003"]
    rows = [ncbi.gsa_row(r, [ncbi.gsa("CRA000001", r, f"{r}.fq.gz")]) for r in runs]
    tables = []

    def wget(url, out, **k):
        if "xlsx" in str(out):
            return 4
        tables.append(url)
        whole = len(tables) > 1
        with open(out, "w") as fh:
            fh.write("\n".join([GSA_COLUMNS, *(rows if whole else rows[:1])]) + "\n")
        return 0 if whole else 4
    monkeypatch.setattr(meta, "wget_to_file", wget)
    monkeypatch.setattr(meta, "_sleep", lambda s: None)
    assert not ncbi.run(tmp_path, ["CRA000001"]).failed
    assert log_ids(tmp_path, "success.log") == [f"{r}.fq.gz" for r in runs]


# ------------------------------------------------------------ 43. wrong input

@pytest.mark.parametrize("args", [
    ["-i", "SRR000001", "-o", "a_file"], ["-i", "SRR000001", "-o", "a_file/below"],
    ["-i", "empty.txt"], ["-i", "SRR000001," * 60],
    ["-i", "SRR000001", "-j", "\u00b2"], ["-i", "SRR000001", "--cc-penalty", "nan"],
    ["-i", "SRR000001", "--cc-penalty", "inf"]])
def test_43_wrong_input_gets_a_message(tmp_path, monkeypatch, capsys, args):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a_file").write_text("x")
    (tmp_path / "empty.txt").write_text("\n")
    monkeypatch.setattr(cli, "_cli_preflight", lambda *a: None)
    monkeypatch.setattr(core, "run", lambda *a, **k: pytest.fail("must not start"))
    if args[1].startswith("SRR000001,"):
        monkeypatch.setattr(core, "run", core_refuses)
    try:
        code = cli.main([*args, "-m"])
    except SystemExit as exc:
        code = exc.code
    assert code == 1
    assert "Error" in "".join(capsys.readouterr())


def core_refuses(accessions, *a, **k):
    from adaptiseq.errors import InvalidAccessionError
    raise InvalidAccessionError("not an accession")


@pytest.mark.parametrize("bad", [{"threads": 0}, {"segment_size": 0},
                                 {"cc_penalty": float("nan")}, {"cc_penalty": float("inf")}])
def test_43_wrong_options_are_refused(bad):
    with pytest.raises(ValueError):
        Options(**bad)


# ------------------------------------------- 44. an unpaired file and one mate

def test_44_every_link_of_the_table_is_used(ncbi, tmp_path):
    names = [ncbi.ena("SRR100001.fastq.gz"), ncbi.ena("SRR100001_1.fastq.gz")]
    table = ncbi.table(tmp_path, "SRR100001", [ncbi.row("SRR100001", names, "PAIRED")])
    ctx = RunContext(options=Options(gzip=True), workdir=tmp_path, accession="SRR100001")
    assert table.exists()
    assert [u.split("://")[-1] for u in resolve.resolve_sra_urls(ctx, "SRR100001")] == \
        [ENA + n for n in names]
    assert not ncbi.run(tmp_path, ["SRR100001"], gzip=True).failed
    assert outputs(tmp_path) == names


# ------------------------------------------- 45. two processes merge one Experiment

def test_45_two_merges_at_once(tmp_path):
    ctx, table = merge_ctx(tmp_path, [("SRR100001", "SRX100001", "SINGLE"),
                                      ("SRR100002", "SRX100001", "SINGLE")])
    parts = [bytes([65 + i]) * (24 * MB) for i in range(2)]
    for i, part in enumerate(parts):
        (tmp_path / f"SRR10000{i + 1}.fastq.gz").write_bytes(part)
    problems, start = [], threading.Barrier(2)

    def go():
        start.wait()
        try:
            merge.merge_sra_run(ctx, table)
        except Exception as exc:
            problems.append(exc)
    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert problems == []
    assert (tmp_path / "SRX100001.fastq.gz").read_bytes() == b"".join(parts)
    assert not list(tmp_path.glob(".*merging"))


# ------------------------------------------- 46. one file of a converted Run is gone

def test_46_a_deleted_fastq_is_made_again(ncbi, tmp_path, tools):  # noqa: F811
    work = tmp_path / "out"
    work.mkdir()
    ncbi.sra("SRR100001")
    ncbi.table(work, "SRR100001", [ncbi.row("SRR100001")])
    assert not ncbi.run(work, ["SRR100001"], fastq=True).failed
    (work / "SRR100001").unlink()
    (work / "SRR100001_1.fastq").unlink()
    assert not ncbi.run(work, ["SRR100001"], fastq=True).failed
    assert {"SRR100001_1.fastq", "SRR100001_2.fastq"} <= set(outputs(work))


# ------------------------------------------- 47. half-converted files of a killed run

def test_47_staging_of_a_killed_run_is_removed(ncbi, tmp_path):
    left = commit.new_staging(tmp_path, "SRR100009")
    (left / "SRR100009_1.fastq").write_text("half")
    busy = commit.new_staging(tmp_path, "SRR100008")
    paired_run(ncbi, tmp_path)
    with commit.run_lock(tmp_path, "SRR100008"):        # being converted right now
        assert not ncbi.run(tmp_path, ["SRR100001"], gzip=True).failed
        assert not left.exists() and busy.exists()


# --------------------------------------------------- 48. odd characters in a title

@pytest.mark.parametrize("odd", ["\x0b", "\x0c", "\x85", "\u2028", "\r"])
def test_48_a_line_end_inside_a_title(ncbi, tmp_path, odd):
    names = [ncbi.ena(n) for n in NAMES]
    row = ncbi.row("SRR100001", names, "PAIRED", prj=f"PRJNA1{odd}liver")
    table = ncbi.table(tmp_path, "SRR100001", [])
    with open(table, "a", encoding="utf-8", newline="") as fh:
        fh.write(row + "\n")
    assert not ncbi.run(tmp_path, ["SRR100001"], gzip=True).failed
    assert outputs(tmp_path) == names


def test_48_a_name_the_terminal_cannot_show(tmp_path):
    with open(tmp_path / "out", "w", encoding="ascii") as out:
        AnsiReporter(out=out, err=out).info("\u809d\u810f.fq.gz")
    assert "u809d" in (tmp_path / "out").read_text()


# -------------------------------------- 49. a Run that is fetched again is not "done"

@pytest.mark.parametrize("engine", ["classic", "segmented"])
def test_49_a_killed_second_fetch_is_not_taken_for_done(ncbi, tmp_path, monkeypatch, engine):
    paired_run(ncbi, tmp_path)
    good = ncbi.files["vol1/fastq/x/" + NAMES[0]]

    def whole(self, url, name):
        (tmp_path / name).write_bytes(ncbi.files["vol1/fastq/x/" + name])
        return True

    def killed(self, url, name, **k):
        assert log_ids(tmp_path, "success.log") == []
        (tmp_path / name).write_bytes(good[:10])
        raise KeyboardInterrupt
    monkeypatch.setattr(classic.ClassicEngine, "fetch", whole)
    assert not ncbi.run(tmp_path, ["SRR100001"], gzip=True, engine=engine).failed
    (tmp_path / NAMES[0]).unlink()

    with monkeypatch.context() as m:
        m.setattr(classic.ClassicEngine, "fetch", killed)
        m.setattr(SegmentedEngine, "fetch_async", killed)
        with pytest.raises(KeyboardInterrupt):
            ncbi.run(tmp_path, ["SRR100001"], gzip=True, engine=engine)
    assert not ncbi.run(tmp_path, ["SRR100001"], gzip=True, engine=engine).failed
    assert (tmp_path / NAMES[0]).read_bytes() == good


# --------------------------------------------- 50. Ctrl-C while the disk is full

def test_50_ctrl_c_works_on_a_full_disk(faulty, tmp_path, monkeypatch):
    faulty.files.update(a=DATA, b=DATA)
    faulty.policy = lambda n, name, rng: {"slow": .05}
    monkeypatch.setattr(segmented, "CHECKPOINT_S", 60)

    def full(*a, **k):
        raise NO_SPACE
    monkeypatch.setattr(segmented, "write_part_meta", full)

    async def body():
        down, tasks = pool(faulty, tmp_path, "ab", segment_size=MB)
        run = asyncio.ensure_future(down.run(tasks))
        while len(faulty.requests) < 3:
            await asyncio.sleep(.5)
        run.cancel()
        done, _ = await asyncio.wait([run], timeout=6)
        return bool(done) and run.cancelled()
    assert asyncio.run(body())


# ------------------------------------ 51. a file of a -g Run is gone, then -g -q

def test_51_a_deleted_file_is_missed_with_other_options(ncbi, tmp_path, tools):  # noqa: F811
    work = tmp_path / "out"
    work.mkdir()
    paired_run(ncbi, work)
    ncbi.sra("SRR100001")
    assert not ncbi.run(work, ["SRR100001"], gzip=True).failed
    (work / NAMES[0]).unlink()
    assert not ncbi.run(work, ["SRR100001"], gzip=True, fastq=True).failed
    assert set(NAMES) <= set(outputs(work))


# --------------------------------------------- 52. delivered, and still in fail.log

def test_52_a_delivered_run_leaves_fail_log(ncbi, tmp_path):
    paired_run(ncbi, tmp_path)
    assert not ncbi.run(tmp_path, ["SRR100001"], gzip=True).failed
    logs.mark_fail(tmp_path, "SRR100001")
    logs.mark_fail(tmp_path, "SRR100002")
    assert not ncbi.run(tmp_path, ["SRR100001"], gzip=True).failed
    assert log_ids(tmp_path, "fail.log") == ["SRR100002"]


# ------------------------------------------------------ 53. a full disk, one accession

def test_53_a_full_disk_is_reported_without_a_traceback(tmp_path, monkeypatch, capsys):
    def full(*a, **k):
        raise NO_SPACE
    monkeypatch.setattr(core, "run", full)
    monkeypatch.setattr(cli, "_cli_preflight", lambda *a: None)
    assert cli.main(["-i", "SRR100001", "-o", str(tmp_path)]) == 1
    assert "No space left on device" in "".join(capsys.readouterr())


# ----------------------------------------------- 54. two processes, one after the other's file

def test_54_the_md5_list_is_deleted_by_another_process(ncbi, tmp_path, monkeypatch):
    name = ncbi.gsa("CRA000001", "CRR000001", "CRR000001.fq.gz")
    ncbi.table(tmp_path, "CRA000001", [ncbi.gsa_row("CRR000001", [name])])
    (tmp_path / name).write_bytes(ncbi.files[f"gsa/CRA000001/CRR000001/{name}"])
    ctx = RunContext(options=Options(quiet=True), workdir=tmp_path, accession="CRA000001")
    deleted = []

    def deleted_first(real):
        def read(path, *a, **k):
            if "md5sum" in path.name and not deleted:
                deleted.append(path)
                path.unlink()
            return real(path, *a, **k)
        return read
    monkeypatch.setattr(integrity, "read_table", deleted_first(read_table))
    assert integrity.verify_gsa(ctx, name, "CRA000001", "CRR000001") is True
    assert deleted


def test_54_the_link_is_made_by_another_process(tmp_path, monkeypatch):
    ctx, _ = merge_ctx(tmp_path, [], files=["SRR100001.fastq.gz"])
    real = os.symlink

    def late(src, dst):
        real(src, dst)          # the other process, just before us
        real(src, dst)
    monkeypatch.setattr(os, "symlink", late)
    merge._ln_s(ctx, "SRR100001.fastq.gz", "SRX100001.fastq.gz")
    assert (tmp_path / "SRX100001.fastq.gz").is_symlink()


# ------------------------------------------------ 55. a .part next to the finished file

def test_55_an_old_part_file_is_removed(faulty, tmp_path):
    (tmp_path / "f.gz").write_bytes(DATA)
    half_done(tmp_path)
    assert fetch(faulty, tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["f.gz"]


def test_55_an_old_part_file_is_removed_after_ftp(tmp_path):
    (tmp_path / "f.gz").write_bytes(DATA)
    half_done(tmp_path)
    with FtpServer(DATA) as server:
        d = ftp.FtpSegmentedDownloader(f"ftp://127.0.0.1:{server.port}/f.gz", str(tmp_path / "f.gz"))
        assert asyncio.run(asyncio.wait_for(d.download(), 30))
    assert [p.name for p in tmp_path.iterdir()] == ["f.gz"]


# ------------------------------------------ 56. GSA mates listed in another order

@pytest.mark.parametrize("first, second", [
    (["A_R1.fq.gz", "A_R2.fq.gz"], ["B_R2.fq.gz", "B_R1.fq.gz"]),
    (["CRR000001_f1.fq.gz", "CRR000001_r2.fq.gz"],
     ["CRR000002_R2.fastq.gz", "CRR000002_R1.fastq.gz"]),
    (["A_2_1.fq.gz", "A_2_2.fq.gz"], ["B_1_2.fq.gz", "B_1_1.fq.gz"]),
    (["A_1_R1_001.fq.gz", "A_1_R2_001.fq.gz"], ["B_2_R2_001.fq.gz", "B_2_R1_001.fq.gz"])])
def test_56_mates_are_joined_by_their_number(tmp_path, first, second):
    ctx = RunContext(options=Options(gzip=True, merge="ex", quiet=True), workdir=tmp_path,
                     accession="CRA000001")
    rows = []
    for crr, names in (("CRR000001", first), ("CRR000002", second)):
        for name in names:
            (tmp_path / name).write_text(f"<{name}>")
        paths = "|".join(f"ftp://h/gsa/CRA000001/{crr}/{n}" for n in names)
        rows.append(f"{crr},NGDC,2021,fastq,{'|'.join(names)},1|1,{paths},CRX000001,t,CRA000001")
    merge.merge_gsa_run(ctx, Archive.table(tmp_path, "CRA000001", rows))
    merged = sorted(p.read_text() for p in tmp_path.glob("CRX000001*"))
    assert merged == sorted([f"<{first[0]}><{second[1]}>", f"<{first[1]}><{second[0]}>"])


def test_56_names_without_a_mate_number_keep_their_place():
    files = {"b.fq.gz": "b.fq.gz", "a.fq.gz": "a.fq.gz"}
    assert list(merge._mates_in_order(files)) == ["b.fq.gz", "a.fq.gz"]
