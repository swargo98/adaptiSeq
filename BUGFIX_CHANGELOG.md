# Bug-fix changelog

Status: **unreleased**. The fixes are on top of commit `7cf83e7` (package version 0.1.16). The version number is
not changed here; see [Before a release](#before-a-release).

Each bug has its own section: what a user saw, why, what changed, and the test that covers it. Tests are in
`tests/test_bugfixes.py` (bugs 1 to 27) and `tests/test_bugfixes_2.py` (28 to 56) unless another file is named, and carry
the bug's number (`test_03_...`).

Bugs 28 to 56 come from a second search: servers that misbehave on purpose, full disks, kills at random moments, and
several processes in one folder. Many of them need such bad luck to show.

| # | Bug | Effect |
|---|---|---|
| [1](#1-a-server-that-does-not-answer-stops-the-whole-list) | A server that does not answer stops the whole list | Runs lost |
| [2](#2-swapped-or-duplicated-mates-pass-the-md5-check) | Swapped or duplicated mates pass the md5 check | **Wrong data** |
| [3](#3-merging-drops-unpaired-reads) | Merging drops unpaired reads | **Wrong data** |
| [4](#4-an-interrupted-merge-never-makes-_2) | An interrupted merge never makes `_2` | False success |
| [5](#5-merging-mixes-experiments-whose-ids-start-alike) | Merging mixes Experiments whose IDs start alike | **Wrong data** |
| [6](#6-a-run-gets-the-file-of-a-longer-run-id) | A Run gets the file of a longer Run ID | **Wrong data** |
| [7](#7-one-missing-file-slows-down-all-later-files) | One missing file slows down all later files | Slow |
| [8](#8-ctrl-c-does-not-stop-the-program) | Ctrl-C does not stop the program | Usability |
| [9](#9-kill-loses-the-progress-of-unfinished-files) | `kill` loses the progress of unfinished files | Repeated download |
| [10](#10--k-hides-failed-downloads) | `-k` hides failed downloads | False success |
| [11](#11-a-gsa-run-without-a-download-link-counts-as-done) | A GSA Run without a download link counts as done | False success |
| [12](#12-a-metadata-table-without-runs-counts-as-done) | A metadata table without Runs counts as done | False success |
| [13](#13-asking-for-another-format-later-gives-nothing) | Asking for another format later gives nothing | False success |
| [14](#14-one-unavailable-run-stops-the-rest-of-its-project) | One unavailable Run stops the rest of its project | Runs lost |
| [15](#15-merging-crashes-when-one-run-failed) | Merging crashes when one Run failed | Crash |
| [16](#16-merging-crashes-on-a-study-with-single-and-paired-runs) | Merging crashes on a Study with single and paired Runs | Crash |
| [17](#17-a-paired-run-with-one-file-gets-broken-links) | A "paired" Run with one file gets broken links | False success |
| [18](#18-a-good-gsa-file-is-compared-with-another-files-md5) | A good GSA file is compared with another file's md5 | False failure |
| [19](#19-asking-for-one-gsa-run-also-selects-longer-ids) | Asking for one GSA Run also selects longer IDs | Extra download |
| [20](#20-two-gsa-runs-with-the-same-file-name-overwrite-each-other) | Two GSA Runs with the same file name overwrite each other | **Wrong data** |
| [21](#21-some-ncbi-files-are-downloaded-twice) | Some NCBI files are downloaded twice | Repeated download |
| [22](#22-a-run-in-two-accessions-is-downloaded-twice) | A Run in two accessions is downloaded twice | Repeated download |
| [23](#23--g-downloads-files-again-after-they-were-moved-away) | `-g` downloads files again after they were moved away | Repeated download |
| [24](#24-list-files-from-windows-are-misread) | List files from Windows are misread | Accession refused |
| [25](#25-a-comma-in-a-gsa-center-name-disables-merging) | A comma in a GSA center name disables merging | False success |
| [26](#26--a-sends-ncbi-files-to-aspera) | `-a` sends NCBI files to Aspera | Slow |
| [27](#27---no-sra-fallback-does-not-recognise-enas-own-table) | `--no-sra-fallback` does not recognise ENA's own table | Slow |
| [28](#28-a-busy-server-while-resuming-can-leave-a-hole-in-the-file) | A busy server while resuming can leave a hole in the file | **Wrong data** |
| [29](#29-a-download-that-was-cut-off-is-accepted) | A download that was cut off is accepted | **Wrong data** |
| [30](#30-some-servers-gz-files-are-saved-unpacked) | Some servers' `.gz` files are saved unpacked | **Wrong data** |
| [31](#31-resume-notes-are-believed-without-a-look-at-the-file) | Resume notes are believed without a look at the file | **Wrong data** |
| [32](#32-a-write-that-the-disk-takes-only-partly-counts-as-complete) | A write that the disk takes only partly counts as complete | **Wrong data** |
| [33](#33-ftp-downloads-slow-themselves-down) | FTP downloads slow themselves down | Slow |
| [34](#34-a-silent-ftp-server-blocks-the-program-for-ever) | A silent FTP server blocks the program for ever | Hang |
| [35](#35-one-silent-web-server-can-block-a-question-for-five-hours) | One silent web server can block a question for five hours | Hang |
| [36](#36-a-file-name-from-the-archive-is-run-as-a-command) | A file name from the archive is run as a command | **Security** |
| [37](#37-one-damaged-file-can-hang-the-whole-run) | One damaged file can hang the whole run | Hang |
| [38](#38-a-comma-in-an-ncbi-library-name-shifts-the-columns) | A comma in an NCBI library name shifts the columns | **Wrong data** |
| [39](#39-several-processes-in-one-folder-lose-log-lines) | Several processes in one folder lose log lines | Runs lost |
| [40](#40-crash-on-disks-without-file-locks) | Crash on disks without file locks | Crash |
| [41](#41-the-remains-of-a-failed-fetch-are-used-for-ever) | The remains of a failed fetch are used for ever | False failure |
| [42](#42-a-cut-gsa-table-silently-drops-runs) | A cut GSA table silently drops Runs | False success |
| [43](#43-wrong-input-gives-a-python-error-or-no-error-at-all) | Wrong input gives a Python error, or no error at all | Usability |
| [44](#44-a-run-with-an-unpaired-file-and-one-mate-gets-a-broken-link) | A Run with an unpaired file and one mate gets a broken link | Runs lost |
| [45](#45-two-processes-that-merge-the-same-experiment-damage-the-result) | Two processes that merge the same Experiment damage the result | **Wrong data** |
| [46](#46-a-converted-run-with-a-missing-fastq-counts-as-done) | A converted Run with a missing FASTQ counts as done | False success |
| [47](#47-half-converted-files-of-a-killed-run-fill-the-disk) | Half-converted files of a killed run fill the disk | Disk space |
| [48](#48-unusual-characters-in-a-title-hide-the-download-links) | Unusual characters in a title hide the download links | Runs lost |
| [49](#49-a-cut-off-file-is-trusted-after-a-second-download-was-killed) | A cut-off file is trusted after a second download was killed | **Wrong data** |
| [50](#50-ctrl-c-does-not-stop-the-program-on-a-full-disk) | Ctrl-C does not stop the program on a full disk | Hang |
| [51](#51-a-missing-file-goes-unnoticed-when-the-options-change) | A missing file goes unnoticed when the options change | False success |
| [52](#52-a-delivered-run-stays-in-faillog) | A delivered Run stays in `fail.log` | False failure |
| [53](#53-a-full-disk-ends-with-a-python-traceback) | A full disk ends with a Python traceback | Usability |
| [54](#54-two-processes-trip-over-each-others-files) | Two processes trip over each other's files | Runs lost |
| [55](#55-an-old-part-stays-next-to-the-finished-file) | An old `.part` stays next to the finished file | Disk space |
| [56](#56-merging-gsa-runs-can-mix-forward-and-reverse-reads) | Merging GSA Runs can mix forward and reverse reads | **Wrong data** |

## Changes in behavior to review

These go beyond repairing a crash. Someone who knows the project should agree with them.

- **More output files when merging.** Unpaired reads now go to `<ID>.fastq.gz` next to `<ID>_1` and `<ID>_2` (bugs 3, 16).
- **An incomplete Experiment is not merged.** The others are, and the exit status is 1 (bug 15).
- **Runs split into different numbers of files are not merged** (2 files and 3 files, for example). `_1` need not mean
  the same thing in both (bug 16).
- **A plain or `-q` run after `-g` downloads the `.sra`.** It used to do nothing (bug 13).
- **A second GSA file of the same name is saved as `<CRR>_<name>`** (bug 20).
- **Exit status 1 where it was 0**: a failed download with `-k`, a GSA Run without a link, a table without Runs (bugs 10
  to 12). Scripts that check the status will notice.
- **Ctrl-C exits with status 130, `kill` with 143**, the usual shell values (bugs 8, 9).
- **A busy server (429 or 5xx) is asked again** at the start of a file, for a few seconds. It used to switch to one
  connection at once (bug 28).
- **Requests with `wget` have time limits**: 180 s for an answer, 3 tries. A server that needs longer now counts as failed
  (bug 35).
- **A wrong GSA ID takes about 14 seconds longer** to be reported, because the table is asked for four times (bug 42).
- **An empty list file gives exit status 1** (bug 43).
- **A Run leaves `success.log` while it is fetched again** (bug 49). With `-k` it does not come back, because `-k` never
  writes there.
- **A small disk write every 10 seconds per file** while it downloads, for resuming (bug 9). The effect on speed was not
  measured.

The merge code was a port of iSeq's, so iSeq probably behaves the old way in bugs 3, 5 and 15 to 17 (not checked by running
it). Where the old way gave wrong data, a crash or a false success, it was changed. Otherwise names and messages were kept.

---

## 1. A server that does not answer stops the whole list

**What went wrong.** If a server refused or dropped the connection for one file, adaptiSeq ended with a `ProbeError`
traceback. Every accession after it was skipped, and none was written to `fail.log`. A full disk did the same.

**Cause.** The one-by-one pass calls `SegmentedEngine.fetch()`, which let `ProbeError` through. The loop over the
accessions catches only `AdaptiSeqError`, and `ProbeError` is not one.

**Fix.**
- `fetch()` returns `False` for such a file, as the parallel pool already did.
- Any other unexpected error now fails only its own accession: it is reported, logged with its traceback, and written to
  `fail.log`. A single accession still raises, as before.

**Files.** `engine/seam.py` (`fetch`), `core.py` (`run`, `_report_failure`), `options.py` (`record_failure`)

**Tests.** The four tests planned in `FIX_AND_RELEASE_0.1.16.md`, in `tests/test_probe_error_in_list.py`

## 2. Swapped or duplicated mates pass the md5 check

**What went wrong.** With `-g`, a Run was accepted when `_1` and `_2` had each other's content, or when both held the same
file.

**Cause.** The check only asked whether each file's md5 appeared *somewhere* in the Run's row.

**Fix.** Each file is compared with the md5 ENA lists for that file name.

**Files.** `integrity.py` (`_gzip_md5_ok`)

**Tests.** `test_02_each_mate_is_compared_with_its_own_md5`

## 3. Merging drops unpaired reads

**What went wrong.** A paired Run can have three files: `_1`, `_2`, and one with reads that lost their mate. `-e` merged the
first two and silently left out the third.

**Cause.** File names were built from the layout ("paired" means `_1` and `_2`) without looking at the folder.

**Fix.** The merge looks up which files each Run has. Unpaired reads go to `<ID>.fastq.gz`.

**Files.** `merge.py` (`_fastq_on_disk`, `_streams`)

**Tests.** `test_03_merge_keeps_unpaired_reads`, `test_03_single_run_links_its_unpaired_reads`

## 4. An interrupted merge never makes `_2`

**What went wrong.** If a merge stopped after `_1` was written, later runs said "has been merged, skip". `_2` was never made.

**Cause.** One existing output was enough to count as merged.

**Fix.** An Experiment counts as merged only when all its outputs exist. Otherwise the missing ones are made, and any
whose size is wrong are made again.

**Files.** `merge.py` (`_join`)

**Tests.** `test_04_a_merge_cut_short_is_completed_by_the_next_one`

## 5. Merging mixes Experiments whose IDs start alike

**What went wrong.** Merging `SRX100001` also took in the Runs of `SRX1000012`.

**Cause.** Rows were selected with "the line contains this text".

**Fix.** IDs are compared as whole IDs. A finished merge from an older version is kept, but if a file's size is not the sum of
its Runs, a note says so and how to merge again.

**Files.** `accession.py` (`has_id`, `rows_with`), `merge.py`

**Tests.** `test_05_merge_compares_whole_experiment_ids`, `test_05_an_older_wrong_merge_is_kept_but_reported`

## 6. A Run gets the file of a longer Run ID

**What went wrong.** In a project with `SRR100001` and `SRR1000012`, the first could be given the download link of the second.
With md5 checks on, it failed. With `-k`, the wrong data was kept under the name `SRR100001`.

**Cause.** The same text search as in bug 5, in the code that finds links and file names.

**Fix.** Rows are selected by whole ID.

**Files.** `resolve.py`, `integrity.py` (`_gzip_fastq_files`)

**Tests.** `test_06_a_run_never_gets_the_file_of_a_longer_run_id`

## 7. One missing file slows down all later files

**What went wrong.** If the first file from a server gave an error such as 404, every later file from that server was
downloaded over a single connection instead of several.

**Cause.** The first answer decided how to talk to the server for the rest of the run, even when that answer was about one
file only.

**Fix.** An HTTP error decides nothing for other files. If the server did not answer at all, the choice is kept for 60 seconds
and then tested again.

**Files.** `engine/seam.py` (`_probe_transport`)

**Tests.** `test_07_a_missing_first_file_does_not_put_the_others_on_one_connection`

## 8. Ctrl-C does not stop the program

**What went wrong.** After Ctrl-C the download went on. In a test it was still running 45 seconds later, and a second Ctrl-C was needed.

**Cause.** The engine treated the stop signal as an ordinary failed file and put the file back in the queue.

**Fix.** A stop is passed on to every worker. Each saves its progress and ends, and a running `ascp` is ended too. In the same
test the program now ends after about 2 seconds, prints how to resume, and exits with status 130.

**Files.** `engine/segmented.py`, `engine/ftp.py`, `engine/classic.py` (`stop_transfers`), `batch.py`, `aspera.py`, `cli.py`

**Tests.** `test_08_09_stop_at_once_and_resume`, `test_08_09_a_running_ascp_is_stopped_too`

## 9. `kill` loses the progress of unfinished files

**What went wrong.** When a job was ended with `kill`, or by a cluster at its time limit, unfinished files started again
from zero. In a test, all 60 MB of a file were fetched again.

**Cause.** The resume record (`.part.meta`) was written only when a download ended in the normal way.

**Fix.**
- `kill` (SIGTERM) now stops the program as Ctrl-C does, also for a job started in the background with `&`. The exit status is
  143.
- The resume record is also saved every 10 seconds, so `kill -9` or a crashed machine costs about 10 seconds of work.

**Files.** `cli.py` (`_terminate_like_ctrl_c`), `engine/segmented.py` (`checkpoint_loop`), `engine/ftp.py`

**Tests.** `test_08_09_stop_at_once_and_resume` (SIGINT, SIGTERM, SIGTERM in the background, SIGKILL)

## 10. `-k` hides failed downloads

**What went wrong.** With `-k` (skip md5), a file that could not be downloaded was not reported. The exit status was 0 and
`fail.log` was empty.

**Cause.** Failures were noticed only by the md5 check, which `-k` turns off.

**Fix.** The result of the download itself is used. A failure goes to `fail.log` and the exit status is 1. As before, `-k` never
writes to `success.log`.

**Files.** `core.py` (`_fetch_unchecked`), `resolve.py`

**Tests.** `test_10_k_reports_a_failed_download`, `test_10_k_reports_a_failed_gsa_download`

## 11. A GSA Run without a download link counts as done

**What went wrong.** If GSA listed no link for a Run, nothing was downloaded and the exit status was 0.

**Cause.** The loop over zero links finished without an error.

**Fix.** It is an error, and in a project the Run goes to `fail.log`. A web page saved in place of the GSA table is no longer
taken for a table.

**Files.** `resolve.py` (`download_gsa`), `metadata.py` (`gsa_runs`, `gsa_csv_has_rows`)

**Tests.** `test_11_a_gsa_run_without_a_link_is_a_failure`

## 12. A metadata table without Runs counts as done

**What went wrong.** A saved table with only its header line gave "download finished" and exit status 0, on every re-run. A web
page from ENA was also accepted as a table.

**Cause.** Only "the file is not empty" was checked.

**Fix.** A saved table is reused only if it lists at least one Run. Otherwise it is fetched again, and an empty result is an
error. Tables are downloaded under a temporary name, so a stopped download cannot leave half a table.

**Files.** `metadata.py` (`table_runs`, `sra_table_usable`), `core.py` (`_process_sra`), `__init__.py`

**Tests.** `test_12_a_table_without_runs_is_not_a_success`, `test_12_only_a_table_with_runs_is_reused`

## 13. Asking for another format later gives nothing

**What went wrong.** After `-g`, running the same accession with `-q` or without an option said "already downloaded", made no
file and exited with status 0.

**Cause.** `success.log` lists Runs, not formats.

**Fix.** A Run in `success.log` is skipped only if the files in the folder do not contradict that. If only another format is there,
the missing one is fetched or converted. The log format is unchanged.

**Files.** `outputs.py` (new; `run_done`), `core.py` (`_process_run`), `batch.py` (`_still_needed`)

**Tests.** `test_13_g_and_then_the_sra_file`, `test_13_g_and_then_q`

## 14. One unavailable Run stops the rest of its project

**What went wrong.** If one Run of a project was in no archive, the Runs after it were not processed.

**Cause.** The error ended the loop over the project's Runs.

**Fix.** The Run is written to `fail.log` and the next one follows. The rest of the project also stays in the parallel
download. An accession with a single Run still raises the error.

**Files.** `core.py` (`_each_run`), `batch.py` (`_resolve_one`)

**Tests.** `test_14_one_unavailable_run_does_not_stop_its_project`

## 15. Merging crashes when one Run failed

**What went wrong.** With `-e`, one failed Run caused a `FileNotFoundError` traceback. Other Experiments were not merged and later
accessions were not processed.

**Cause.** The merge assumed that every Run in the table was in the folder.

**Fix.** An Experiment with a missing, failed or incomplete Run is left out, and the message names the Run. All other
Experiments are merged. The exit status is 1. Runs that were deleted after a finished merge are not an error.

**Files.** `merge.py` (`_incomplete`, `_raise_problems`)

**Tests.** `test_15_a_failed_run_blocks_only_its_own_experiment`, `test_15_a_run_cut_short_is_not_merged`,
`test_15_runs_removed_after_the_merge_are_not_missed`

## 16. Merging crashes on a Study with single and paired Runs

**What went wrong.** `-e st` or `-e sa` crashed when a Study or Sample had both single-end and paired-end Runs.

**Cause.** The layout of the first Run was used for all of them.

**Fix.** Single-end reads go to `<ID>.fastq.gz`, paired reads to `<ID>_1` and `<ID>_2`. If Runs are split into different numbers
of files (2 and 3), the merge is refused with an explanation.

**Files.** `merge.py` (`_streams`)

**Tests.** `test_16_a_study_with_single_and_paired_runs`, `test_16_runs_split_differently_are_refused`

## 17. A "paired" Run with one file gets broken links

**What went wrong.** Some Runs are labelled PAIRED but have one file. `-e` made two links to files that do not exist, and exited
with status 0.

**Cause.** As in bug 3: names came from the label, not from the folder.

**Fix.** Links are made only to files that exist. Broken links left by earlier versions are removed.

**Files.** `merge.py` (`_rename_single`)

**Tests.** `test_17_a_paired_run_with_one_file_gets_no_broken_links`

## 18. A good GSA file is compared with another file's md5

**What went wrong.** `1_R1.fq.gz` could be compared with the md5 of `11_R1.fq.gz`. The good file then failed and was deleted.

**Cause.** The md5 list was searched for text that contains the file name.

**Fix.** The full file name must match, and the Run too when the list names it.

**Files.** `integrity.py` (`gsa_md5_index`, `gsa_md5_of`, `verify_gsa`)

**Tests.** `test_18_a_gsa_file_is_not_compared_with_the_md5_of_a_longer_name`

## 19. Asking for one GSA Run also selects longer IDs

**What went wrong.** Asking for `CRR000001` also selected `CRR0000012`.

**Cause.** The same text search as in bug 5.

**Fix.** Rows are selected by whole ID.

**Files.** `metadata.py` (`_filter_rows_containing`)

**Tests.** `test_19_asking_for_one_gsa_run_selects_only_that_run`

## 20. Two GSA Runs with the same file name overwrite each other

**What went wrong.** GSA file names are chosen by the submitter, so two Runs can both have `S1_R1.fq.gz`. Both were saved
under that one name.

**Cause.** The file name alone was used as the name on disk.

**Fix.** The first Run keeps the name. Another Run's file is saved as `<CRR>_<name>`. The choice is recorded in
`.adaptiseq/gsa-names.json`, so re-runs use the same names. Merged files are named as before.

**Files.** `outputs.py` (`gsa_save_name`), `resolve.py`, `batch.py`, `merge.py`, `engine/classic.py` (`fetch_aspera`)

**Tests.** `test_20_two_gsa_runs_with_the_same_file_name`

## 21. Some NCBI files are downloaded twice

**What went wrong.** Some NCBI links end in a version, such as `SRR100001.1`. The parallel phase saved that file as
`SRR100001.1`, the next step looked for `SRR100001`, and the file was downloaded again.

**Cause.** The two phases used different names.

**Fix.** Both save it as `SRR100001`.

**Files.** `batch.py` (`_save_name_for`)

**Tests.** `test_21_an_ncbi_link_with_a_version_is_downloaded_once`

## 22. A Run in two accessions is downloaded twice

**What went wrong.** A list with a project and one of its Experiments downloaded the shared Run twice, at the same time and into
the same file.

**Cause.** Only repeated accessions were removed, not repeated files.

**Fix.** Each file is queued once.

**Files.** `batch.py` (`resolve_all`)

**Tests.** `test_22_a_run_of_two_accessions_is_downloaded_once`

## 23. `-g` downloads files again after they were moved away

**What went wrong.** If finished `.fastq.gz` files were moved to another folder, a re-run fetched them all again, although
`success.log` listed the Runs.

**Cause.** The parallel phase searched `success.log` for file names, but Runs are listed there by Run ID.

**Fix.** The Run ID is used. If only one mate of a pair is missing, it is fetched again.

**Files.** `batch.py` (`_still_needed`), `outputs.py` (`run_done`)

**Tests.** `test_23_files_moved_away_are_not_downloaded_again`, `test_23_one_lost_mate_is_downloaded_again`

## 24. List files from Windows are misread

**What went wrong.** The first accession of a list saved by Windows Notepad, or one followed by a space, was called invalid.

**Cause.** The invisible mark (BOM) at the start of the file and the spaces were kept as part of the ID.

**Fix.** Both are removed. UTF-16 files are read too.

**Files.** `options.py` (`load_accessions`)

**Tests.** `test_24_list_file_with_bom_and_spaces`

## 25. A comma in a GSA center name disables merging

**What went wrong.** For a center such as `"Institute of Genomics, Chinese Academy of Sciences"`, `-e` merged nothing and exited with
status 0.

**Cause.** The table was split at every comma, including those inside quotes, so all later columns were shifted.

**Fix.** Quotes are respected. While there, GSA mates are now joined by their names (`_f1` with `_f1`), not by their position in
the table, which could join `_f1` with `_r2`.

**Files.** `accession.py` (`csv_fields`), `core.py`, `merge.py` (`_gsa_targets`), `batch.py`, `__init__.py`

**Tests.** `test_25_gsa_center_name_with_a_comma`, `test_25_gsa_merge_joins_mates_by_name_not_by_position`

## 26. `-a` sends NCBI files to Aspera

**What went wrong.** With `-a`, a Run that only NCBI has was given to `ascp` three times. NCBI has no Aspera server, so each try
failed before HTTPS was used.

**Cause.** Every link was turned into an Aspera link.

**Fix.** Only ENA links go to `ascp`. The rest are downloaded in the normal parallel pool over HTTPS.

**Files.** `core.py` (`_aspera_download_phase`)

**Tests.** `test_26_a_run_only_ncbi_has_is_not_given_to_ascp`

## 27. `--no-sra-fallback` does not recognise ENA's own table

**What went wrong.** With `--no-sra-fallback`, saved ENA metadata was downloaded again on every run.

**Cause.** The check expected the table to start with `study_accession`. ENA's tables start with `run_accession`.

**Fix.** The check looks for the `run_accession` column.

**Files.** `metadata.py` (`is_ena_tsv`)

**Tests.** `test_27_the_table_ena_sends_is_recognised_as_enas`

## 28. A busy server while resuming can leave a hole in the file

**What went wrong.** A stopped download was continued, and the server answered the first request with 503 ("busy"). The
saved progress was thrown away. In the worst case the finished file had the right size but a block of zeros in it. The
md5 check catches that, but with `-k` there is no check.

**Cause.** Any answer except 200 and 206 was read as "this server cannot send parts of a file". The file was then fetched
in one piece over the old `.part`, while the old `.part.meta` still listed parts as done.

**Fix.** After such an answer (429, 500, 502, 503, 504) the program asks again, up to four times. If the server stays busy,
the attempt fails and the progress is kept. A download in one piece deletes the old notes before it writes.

**Files.** `engine/segmented.py` (`probe_range_support`, `download_single_connection`), `engine/seam.py`

**Tests.** `test_28_a_busy_server_does_not_cost_the_progress`, `test_28_no_hole_after_a_failed_plain_download`

## 29. A download that was cut off is accepted

**What went wrong.** 4 MB of an 8 MB file was saved as the finished file.

**Cause.** When a server sends a file without saying how long it is, a dropped connection looks like the end. The size was
known from the first request, but it was not compared.

**Fix.** The size is compared before the file gets its final name, for every kind of download.

**Files.** `engine/segmented.py`, `engine/ftp.py`

**Tests.** `test_29_a_cut_answer_without_a_length_is_refused`

## 30. Some servers' `.gz` files are saved unpacked

**What went wrong.** A `.fastq.gz` was saved as plain text under the `.gz` name, and failed its md5 check on each try.

**Cause.** Some servers label a `.gz` file as "compressed for transfer". The HTTP library then unpacks it on arrival.

**Fix.** The library no longer unpacks anything, and servers are asked not to compress.

**Files.** `engine/segmented.py` (`new_session`), used by `batch.py` and `engine/seam.py`

**Tests.** `test_30_the_bytes_of_a_gz_file_are_kept`

## 31. Resume notes are believed without a look at the file

**What went wrong.** If `.part` was shorter than its `.part.meta` said (after a power cut, or a copy to another disk), the
missing part became zeros. Damaged notes stopped the download with an error.

**Cause.** Only the existence of `.part` was checked.

**Fix.** The notes are used only when the file is long enough for everything they claim. Otherwise the file starts again.

**Files.** `engine/segmented.py` (`part_fits`, `completed_of`, `read_part_meta`), `engine/ftp.py`

**Tests.** `test_31_notes_that_claim_more_than_the_file_holds`, `test_31_damaged_notes`

## 32. A write that the disk takes only partly counts as complete

**What went wrong.** On a disk that is just running full, a piece of a file could be missing without an error.

**Cause.** The system may write fewer bytes than asked and says so in its return value. That value was ignored.

**Fix.** Writing continues until every byte is written, or stops with the disk's error.

**Files.** `engine/segmented.py` (`write_all`), `engine/ftp.py`

**Tests.** `test_32_a_partial_write_is_continued` (simulated; it was not seen on a real disk)

## 33. FTP downloads slow themselves down

**What went wrong.** With FTP, adaptiSeq used fewer and fewer connections, although the server had no problem.

**Cause.** FTP cannot be asked for "bytes 1 to 100", so the client hangs up when it has enough. The server then answers
"426 transfer aborted". That was counted as a refusal, and each refusal halves the number of connections.

**Fix.** Hanging up after the last byte is a normal end. Connections are also closed properly; they used to stay open.

Measured on ENA's FTP server with a 0.6 MB file in 4 parts: before, 2 "refusals" and 1 of 4 connections left, 5.6 s;
now none, 4 of 4, 3.8 s. (One run each, so the times are only a hint.)

**Files.** `engine/ftp.py`

**Tests.** `test_33_ftp_segments_are_not_failures`

## 34. A silent FTP server blocks the program for ever

**What went wrong.** If an FTP server accepted the connection and then said nothing, adaptiSeq waited without end.

**Cause.** The FTP code had no time limits.

**Fix.** 30 s to connect, 120 s without data, 30 s for the first test of a server.

**Files.** `engine/ftp.py`

**Tests.** `test_34_a_silent_ftp_server_is_given_up`

## 35. One silent web server can block a question for five hours

**What went wrong.** Fetching metadata, or only the "File size" line, could stand still for hours.

**Cause.** `wget` waits 15 minutes for an answer and tries 20 times, unless told otherwise.

**Fix.** 30 s to connect, 180 s for an answer, 3 tries. The "File size" line, which is only shown, gets 20 s and one try.

**Files.** `net.py`

**Tests.** `test_35_wget_has_time_limits`

## 36. A file name from the archive is run as a command

**What went wrong.** A file called `$(touch INJECTED)` in an archive's table made the computer run `touch INJECTED`. GSA file
names are chosen by whoever submits the data.

**Cause.** The size check pasted the link into a shell command.

**Fix.** The link is passed as an argument, which the shell does not interpret.

**Files.** `net.py` (`wget_spider_size`)

**Tests.** `test_36_a_file_name_is_not_run_by_the_shell`

## 37. One damaged file can hang the whole run

**What went wrong.** A damaged `.part.meta` stopped the run for good: no error, no progress, no end.

**Cause.** The error ended one of the parallel workers. The program went on waiting for the file that worker had taken.

**Fix.** An unexpected error now fails that one file, and the worker takes the next. The Aspera pool got the same change.

**Files.** `batch.py` (`_worker`, `_resume_progress`), `aspera.py` (`_worker`)

**Tests.** `test_37_damaged_notes_do_not_hang_the_run`, `test_37_an_unexpected_error_costs_one_file`

## 38. A comma in an NCBI library name shifts the columns

**What went wrong.** For a library called `"liver, day 3"`, every later column of the saved table was one place off. Blank lines
and repeated headers in NCBI's answer gave a Run called "Run".

**Cause.** Every comma was turned into a tab, also inside quotes (as iSeq does). The first column was not checked.

**Fix.** Quotes are respected. Only `SRR`, `ERR` and `DRR` numbers count as Runs.

**Files.** `metadata.py` (`_comma_to_tab_inplace`, `table_runs`)

**Tests.** `test_38_a_comma_inside_quotes_does_not_move_columns`, `test_38_only_run_ids_are_runs`

## 39. Several processes in one folder lose log lines

**What went wrong.** With several adaptiSeq processes in one folder (jobs on a cluster), 317 of 600 `fail.log` lines were lost
in a test. A last line without a line end, as some editors leave it, ran together with the next ID.

**Cause.** Removing a line rewrote the whole file, without the lines another process had just added.

**Fix.** Every change locks the log first. An unfinished last line is ended.

**Files.** `logs.py`

**Tests.** `test_39_no_line_is_lost`, `test_39_a_last_line_without_newline`

## 40. Crash on disks without file locks

**What went wrong.** On some network and cluster disks, converting a Run or saving a GSA file ended with `OSError: Function not
implemented`.

**Cause.** These disks have no file locks, and the program insisted on one.

**Fix.** It goes on without the lock. That only matters when several processes share a folder.

**Files.** `commit.py` (`flock`, `run_lock`)

**Tests.** `test_40_no_file_locks`

## 41. The remains of a failed fetch are used for ever

**What went wrong.** After one failed request, an empty Excel file, a cut Aspera key or a cut `md5sum.txt` stayed in the folder.
Later runs took it for the real one, so good files failed their check.

**Cause.** `wget` creates the file before it has any data.

**Fix.** These files are fetched under a temporary name and renamed only when complete.

**Files.** `net.py` (`fetch_whole`), `metadata.py`, `integrity.py`, `engine/classic.py`

**Tests.** `test_41_a_failed_fetch_leaves_no_file`

## 42. A cut GSA table silently drops Runs

**What went wrong.** If the connection broke while a GSA table arrived, only the Runs received so far were downloaded. The
program reported success for 1 of 3 Runs.

**Cause.** `wget` reported the error, but its status was not looked at.

**Fix.** The table is fetched up to four times, and used only when complete.

**Files.** `metadata.py` (`_fetch_gsa_table`)

**Tests.** `test_42_a_cut_gsa_table_is_fetched_again`

## 43. Wrong input gives a Python error, or no error at all

**What went wrong.** A traceback for `-o` on an existing file, a folder that cannot be made, an unreadable list, a very long `-i`,
and characters such as `²` as a number. An empty list ended with exit status 0. `--cc-penalty nan` was accepted, and
`-t 0` failed only after the download.

**Fix.** Each gives a message and exit status 1. `-t 0` means the default of 8, like other unusable `-t` values. The Python API
refuses 0 threads and a segment size of 0.

**Files.** `cli.py`, `options.py`

**Tests.** `test_43_wrong_input_gets_a_message`, `test_43_wrong_options_are_refused`

## 44. A Run with an unpaired file and one mate gets a broken link

**What went wrong.** For a Run with the files `SRR….fastq.gz` and `SRR…_1.fastq.gz`, the second file was requested without a name.

**Cause.** The code expected `_1` and `_2` together and used an empty text for the missing one.

**Fix.** Every link in the table is used, whatever the files are called.

**Files.** `resolve.py` (`_fastq_parts`)

**Tests.** `test_44_every_link_of_the_table_is_used`

## 45. Two processes that merge the same Experiment damage the result

**What went wrong.** One process crashed, or the merged file had the right size with 22 MB of zeros inside. Later runs then said
"has been merged, skip".

**Cause.** Both wrote to the same temporary file.

**Fix.** One process merges and the other waits, then finds the work done. Each uses its own temporary name.

**Files.** `merge.py` (`_join`, `_cat`)

**Tests.** `test_45_two_merges_at_once`

## 46. A converted Run with a missing FASTQ counts as done

**What went wrong.** After one of two converted FASTQ files was deleted, the next run said "downloaded successfully".

**Cause.** One file was enough to call the Run done.

**Fix.** All files recorded for the conversion must be there.

**Files.** `outputs.py` (`run_done`)

**Tests.** `test_46_a_deleted_fastq_is_made_again`

## 47. Half-converted files of a killed run fill the disk

**What went wrong.** After `kill -9` during a conversion, its files (often many GB) could stay in the hidden folder
`.adaptiseq/staging` for good.

**Cause.** They were removed only when the same Run was converted again, which need not happen.

**Fix.** Each start removes them, except for Runs another process is converting right now. That process's result is also used
instead of converting a second time.

**Files.** `commit.py` (`clean_staging`), `core.py`, `convert.py`

**Tests.** `test_47_staging_of_a_killed_run_is_removed`

## 48. Unusual characters in a title hide the download links

**What went wrong.** A title with a vertical tab (Shift+Enter in Word) or a similar character made adaptiSeq miss ENA's links for
that Run. On a terminal without UTF-8, a Chinese file name ended the program.

**Cause.** Python treats these characters as line ends, so the table row was cut in two.

**Fix.** They are read as spaces. Tables are always read as UTF-8, and what a terminal cannot show is printed as a code.

**Files.** `accession.py` (`read_table`), `console.py`

**Tests.** `test_48_a_line_end_inside_a_title`, `test_48_a_name_the_terminal_cannot_show`

## 49. A cut-off file is trusted after a second download was killed

**What went wrong.** A finished Run lost one file, and the next run fetched it again but was killed. The run after that found all
files, saw the Run in `success.log`, and accepted the cut-off file without a check. This needs `-a` or `--engine classic`.

**Cause.** The Run stayed in `success.log` during the second download, and those tools write directly to the final name.

**Fix.** A Run leaves `success.log` before it is fetched again, and returns when it has been checked.

**Files.** `core.py` (`_fetch_again`, `_fetch_again_listed`)

**Tests.** `test_49_a_killed_second_fetch_is_not_taken_for_done`

## 50. Ctrl-C does not stop the program on a full disk

**What went wrong.** With a full disk, or with two processes on the same file, Ctrl-C or a cluster's stop signal had no effect.

**Cause.** On Ctrl-C the progress is saved. When that failed, its error took the place of the stop request, and the worker
went on as after an ordinary failed download.

**Fix.** A failure to save is only noted. The stop request is also repeated until every worker has ended.

**Files.** `engine/segmented.py` (`save_part_meta`, `stop_workers`), `engine/ftp.py`, `batch.py`, `aspera.py`, `_async.py`

**Tests.** `test_50_ctrl_c_works_on_a_full_disk`

## 51. A missing file goes unnoticed when the options change

**What went wrong.** After `-g`, one file was deleted. `-g -q` then reported success without that file.

**Cause.** With `-g -q`, only the record of a conversion was consulted. Files that came directly from ENA have none.

**Fix.** Without such a record, the names in ENA's table are used.

**Files.** `outputs.py` (`run_done`), `core.py`, `batch.py`

**Tests.** `test_51_a_deleted_file_is_missed_with_other_options`

## 52. A delivered Run stays in `fail.log`

**What went wrong.** A Run that failed once and was completed later could be listed in both logs.

**Cause.** `fail.log` was cleaned only when the Run was new in `success.log`.

**Fix.** It is cleaned each time a Run is found complete.

**Files.** `logs.py` (`log_success`), `core.py`, `convert.py`, `integrity.py`, `resolve.py`

**Tests.** `test_52_a_delivered_run_leaves_fail_log`

## 53. A full disk ends with a Python traceback

**What went wrong.** With a single accession, a full or read-only disk gave a page of Python errors.

**Fix.** A one-line message, the advice to run the command again, and exit status 1. In a list, the traceback is still
written to the log, as decided for bug 1.

**Files.** `cli.py`, `core.py`, `engine/segmented.py` (`ensure_free_space`)

**Tests.** `test_53_a_full_disk_is_reported_without_a_traceback`

## 54. Two processes trip over each other's files

**What went wrong.** An accession failed with `FileNotFoundError` or `FileExistsError` when another process in the same folder had
just deleted GSA's md5 list, removed a bad `.sra`, or made a merge link.

**Cause.** "Is it there?" and "use it" were two steps, and the other process came in between.

**Fix.** The md5 list is fetched again. A file that is already gone, or a link that is already there, is not an error.

**Files.** `integrity.py` (`gsa_md5_text`, `_rm_one`), `merge.py`, `core.py`, `resolve.py`, `batch.py`

**Tests.** `test_54_the_md5_list_is_deleted_by_another_process`, `test_54_the_link_is_made_by_another_process`. The case of
the `.sra` was found and checked with the random tests only.

## 55. An old `.part` stays next to the finished file

**What went wrong.** A `.part`, possibly as large as the file itself, could stay in the folder after the file was complete.

**Fix.** It is removed when the finished file is found.

**Files.** `engine/segmented.py` (`remove_part`), `engine/ftp.py`

**Tests.** `test_55_an_old_part_file_is_removed`, `test_55_an_old_part_file_is_removed_after_ftp`

## 56. Merging GSA Runs can mix forward and reverse reads

**What went wrong.** GSA does not always list mate 1 first. When the files of two Runs were named differently (`A_R1`/`A_R2` and
`B_R2`/`B_R1`), the forward reads of one were joined with the reverse reads of the other.

**Cause.** Bug 25 was fixed for files named after their Run. For other names, the first files were joined, then the second
ones, as in iSeq.

**Fix.** The mate number in the name (`_R1`, `_f1`, `_1`) decides. The position is used only when a name has none.

**Files.** `merge.py` (`_mates_in_order`, `_gsa_targets`)

**Tests.** `test_56_mates_are_joined_by_their_number`, `test_56_names_without_a_mate_number_keep_their_place`

---

## How this was checked

- **Test suite** (Linux): 506 passed, 8 skipped, on Python 3.11 and on Python 3.10. Before any fix: 389 passed, 8 skipped.
  The skipped tests need the network, Aspera or iSeq.
- **The new tests on the old code:** every bug has at least one test that fails there.
- **Random tests** (bugs 28 to 56), against local servers that drop, cut, delay and refuse:
  - whole runs: 130 made-up projects and 576 runs with kills, Ctrl-C, deleted files, full disks and two processes at once.
    Each file was compared with the original, and `success.log` and the exit status with the files;
  - single files: 4,898 HTTP and 9,652 FTP downloads, and 12,031 merges of GSA tables;
  - 646 Ctrl-C at random moments, many of them on a full disk.

  These are the last rounds, after the fixes. The program made no error in them. Four FTP files came out wrong; in the three
  whose steps were recorded, the test itself had written a false "everything is complete" note. adaptiSeq does not write
  such notes: all 3,013 that were checked matched the file.
- **Real downloads** with the fixed code, all small: from ENA with `-g`, `-q`, `-r ftp` and `-e ex`; one stopped with
  Ctrl-C and resumed; FTP in several parts, with the md5 compared; and GSA metadata. `-d sra` and a list with a Windows
  BOM were checked after bug 27, not again.

**Not tested**

- A real GSA sequence download, and a real Aspera transfer.
- macOS, and Python 3.12 or later.
- Download speed before and after.

**Known limits**

- In a Jupyter notebook, interrupting the cell may still not stop a download at once.
- Two processes that use `--engine classic` or `-a` in one folder can still damage a file while both write it. The md5
  check finds it, and the file is fetched again. With `-k` there is no check.
- Several 503 answers at the same moment count as several refusals, so the number of connections can drop to 1 and the
  next try can wait up to 60 seconds. Not changed, because it affects the speeds measured for the paper.
- A GSA file name with `#`, `?` or `%` cannot be downloaded. The Run ends in `fail.log`.
- After `kill -9`, small hidden `.<name>.<number>.tmp` files may stay in the folder.
- When two processes fetch the same Run, `success.log` may list it twice.

## Before a release

- **Choose the version number.** The code already says 0.1.16, while `FIX_AND_RELEASE_0.1.16.md` uses that number for the fix of
  bug 1 alone.
- **Do not install this in the benchmark environment** (`adaptiseq_e3_sub`) while the campaign runs. The paper evaluates 0.1.12.
