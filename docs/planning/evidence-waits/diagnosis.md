# Why a package's gather step waited 10 minutes for its evidence and went into Error

Diagnosis only. Nothing was fixed. The live data folder and the live engine were only read (GET and the engine's read routes `items/get`, `items/list`, `items/history`, `items/changes`, `health`); no signal was sent to any JARVIS process. The reproductions ran in throwaway engines under `/tmp/repro`, with the embedding model read through a link and nothing written to the live folder.

## What the check means

`package_evidence._wait_for` (`jarvis/package_evidence.py:371`) calls `not_indexed` (`:302`) every `INDEX_LOOK_SEC`. An item is "not indexed" when its text is not read (no item, or `data.state == "pending"`) or its vectors are not complete (`vectors.complete` false, or `state == "off"`). `complete` is `VectorIndex.item_complete` (`jarvis/knowledge/items.py:837`): the whole-item vector and one per section. After 10 minutes (`INDEX_WAIT_SEC`, `:62`) it raises `Blocked`.

For package-d30a2ddeb9cb the text was read and the vectors were not. The change feed shows every evidence file written twice at 11:50:58 (LSN 2355875 "files changed", then 2355876-2355886 "file read", versions 1 and 2), 0.6 s after the wait began. The same happened again for run-2 at 12:02:20. So "11 of 11 not indexed" means 11 of 11 without complete vectors. The items are complete now (all 11 `vectors.complete: true`, 130 sections plus 11 whole-item vectors).

## What the records show

1. **The vector build made no commits at all during either wait.** The engine's change feed has one record per item write at consecutive LSNs, and every vector commit takes an LSN too, so a missing LSN is a vector commit. From LSN 2355875 (11:50:58) through at least 2356100 (12:38) the LSNs are contiguous: not one vector commit in 48 minutes, covering both of the run's waits (11:50:58-12:00:59 and 12:02:20-12:12:21). I read the same feed for the whole life of that engine process (pid 14841, started 11-26 11:04, listening 11:08:46 after a 273.8 s open, replaced 11-27 22:31:05 by pid 7423). Missing LSNs, i.e. vector commits, in that span total 379, in short bursts: 11-26 11:58 to 11-27 00:29 (mostly the evening of the 26th, when packages were gathering) and 11-27 21:21 to 22:25. Nothing between 11-27 00:29 and 21:21. The background build, which commits about 190 LSNs a minute when it runs (11-26 08:54 to 10:43, and again from 11-27 22:34), made no background commits during this process's whole life.
2. **The evidence got its vectors only after the engine restarted.** The first big burst after the restart is 11-27 22:33:11 to 22:34:08 (13 commits in 57 s), two minutes after the new engine opened (22:31:56). That is when the engine's start-up scan (`VectorIndex._queue_missing`, `jarvis/knowledge/vectors.py:~720`) queues every item with no whole-item row, evidence first. This is my reading: I could not read the vector rows' own LSNs (the vector files are compacted into generations dated 11-28 and later, and the store is locked), so I did not see the d30a vectors being written. What fits is that they were written at or after 22:33, not before.
3. **The engine log is no help.** `knowledge-engine.log` has no line between 11-26 11:08:46 and 11-27 21:29:37 (one "knowledge health could not be worked out") except old tracebacks without time stamps, and no "embedding failed". The stack-dump files are from 11-21 and 11-23.
4. **Not the other things on the list.** Knowledge indexing was on the whole time (`/settings/knowledge.settings`: `enabled: true`, last changed 11-11). The text was read at once, so the content child is not involved (the run's own process reads the files through `Indexer`, `package_evidence.index_folder`). The engine did not restart during either wait (no start line; it served the writes at 11:50:58 and 12:02:20). No other package run was working then (the only job.logs with lines in 11:00-12:40 are d30a's two runs); the writes in the feed around 11:50-12:06 are the d30a evidence, Work item research files, agents, folder discovery.
5. **The packages' wait times are mostly just throughput.** Texts (sections plus one whole-item vector per file) over seconds waited, from `timing.json` and the live engine's section counts:

   | package | texts | wait | texts per second | result |
   |---|---|---|---|---|
   | a64901a9b0a6 | 303 | 112 s | 2.7 | passed |
   | 8bab58f716af | 359 | 67 s | 5.3 | passed |
   | 0cd3f01c619e (11-26 22:52, not 11-27 11:36 as in the question) | 309 | 38.7 s | 8 | passed |
   | d04abb85194c | 1,197 | 334 s | 3.6 | passed |
   | 1a42fe2408d5 | 1,753 | 385 s | 4.6 | passed |
   | 58c088529460 | 2,326 | 520 s | 4.5 | passed |
   | 715edc144ca8 | 2,332 | 204 s | 11 | passed |
   | 132236fbd6ff | 795 | 601 s | at most 1.3 | Error, 1 of 17 files left |
   | d30a2ddeb9cb run-1 and run-2 | 141 | 601 s each | 0 | Error, 11 of 11 |

   The build keeps to `lanes.BUILD_SHARE` (0.5) of one core even for urgent evidence: `_embed_texts` rests after every batch of 4 (`vectors.py:~832`, `lanes.rest_for`), and `_embed_loop` has no exception for urgent. The measured build rate is 3.08 texts a second (live health). So a package of about 1,800 texts cannot finish in 10 minutes at that rate, and the 2,300-text packages passed at 520 s and 204 s only with the machine otherwise quiet.

## What the code does and what I could and could not reproduce

The design is right when it runs. Evidence is ranked `URGENT` (`vectors.py:377-392`, `paths.is_package_evidence`: `/work/<id>/packages/<pkg>/evidence/...`), `BuildQueue._entry` puts every urgent job before any other, and `_waits()` / `_embed_texts(urgent_only=True)` let urgent jobs go on while the pace holds (`vectors.py:~786`, `~850`). Reproduced in an in-process engine (`/tmp/repro/run.py`, real e5 model, the 11 files of 130 sections):

| condition | urgent package complete in |
|---|---|
| no backlog | 15.2 s |
| 6,172 backlog texts | 15.7 s |
| 6,300 backlog texts, pace held (`set_held(True)`) | 15.7 s |
| 6,300 backlog texts, a search running (`engine.searching()`, which holds the lane and the compaction child) | 15.7 s |
| backlog, held, and 32 busy processes on 16 cores | 42.4 s |
| through the real path (`package_evidence.index_folder` then `not_indexed`, `/tmp/repro/real.py`) | 20.8 s |
| a second, newer package of 32 files (2,272 texts) written 2 s after the first | 161.5 s |

So: the pace hold, a running search, a backlog, the queue order and CPU load do not make the 130-section package take 10 minutes. A second urgent package does make it wait 10 times longer.

## Cause

Two separate things, one proven and one not.

**Proven (explains 132236fbd6ff and the close calls): the urgent lane is one shared queue, throttled to half a core, and ranked newest write first.** `build_rank` gives every evidence item `(URGENT, -_at)` and `BuildQueue._entry` sorts by `(lane, stage, rank)`: all stage-0 whole-item vectors of every urgent item, then every item's first band of 16 sections, and so on, newest item first. Two packages gathering together, or a later write under any `.../evidence/` folder (the mark step writes `mark/*.json` there, words only, but its vectors are urgent too), put the older package's bands behind the newer one's. 132236fbd6ff was gathering at 19:02-19:12 on 11-26 while 58c088529460's mark step was writing at 19:01-19:07 and a vector commit was landing about every 15 seconds. The repro above shows the size of the effect.

**Not isolated (d30a2ddeb9cb, 11 of 11, nothing built at all): the embedding build in engine pid 14841 was making no commits, so the evidence waited until the restart.** Facts: no vector commits in the window; none in the 11-27 daytime at all; the background build absent from the 11-26 10:43 end of its last burst; the vectors present within minutes of the 22:31 restart. What it does not establish: what the build was waiting on. By code the candidates are (a) the build thread waiting on `done.wait()` in `_embed_texts` for the embedding thread (`embedder.py` `EmbeddingQueue`, which serves every query-priority batch first and has no timeout), (b) the build thread waiting for the store's commit lock in `Store.commit(prepare=...)` (`vectors.py` `_commit_jobs`) behind a flush or compaction, (c) the build thread starved in the background lane (`lanes.background()`; the comment in `embedder.py:167-173` says that class ran a batch at a third of its CPU on this Mac), (d) the evidence never having been put on the build queue in that process, so only the start-up scan could find it (`_on_apply` queues on write; `_queue_missing` only at start). The 11-27 21:29 "knowledge health could not be worked out" shows the process was unwell later that evening. None of (a) to (d) reproduced in a fresh engine, so a state that builds up over the 35 hours is likelier than any one of them. I do not know which.

## How sure

- The vectors, not the text, were what was missing, and the build made no commits during either wait: certain (feed, items, timing.json).
- The queue design and the half-core cap are slow under two packages at once and do not explain d30a: certain (repro).
- That the d30a evidence was finished by the restart: likely, not seen (vector row LSNs not readable).
- Which thing stalled the build in pid 14841: not known.

## What this does not explain

- Why d30a, a 141-text package with no other package running, got nothing for 22 minutes (two waits) while 132236fbd6ff got commits at 1 to 4 a minute.
- Why the background build made no commits for 35 hours. The pace holds only while the conversation floor is busy; held for 35 hours is possible (nothing on disk records the pace) but the urgent items should still have gone on.
- Whether the same stall caused the 11-23 failures of package-29787ef59d09 (12:54 and 13:05, both 600 s, its evidence folder no longer in the engine); I did not look.

## The fix this points to (named, not built)

1. **Say what is waiting.** When the wait ends in `Blocked`, record the engine's own build state beside it (`/v1/health` `vectors.build`: `state`, `texts_waiting`, `pass`, and the new facts below), and have `VectorIndex` expose the time of its last commit and whether the build thread is waiting and on what. Without it every future stall is guessed at, as this one was.
2. **Judge the wait by progress, not by a fixed 10 minutes.** Wait while the engine is making vectors for the package (commit count moving) and fail early, with the cause, when it is not (no commit for about 2 minutes with texts waiting). A 2,300-text package then gets the time it needs, and a stalled engine fails in 2 minutes instead of 10.
3. **A watchdog for a build that is not moving.** If urgent jobs are queued and nothing has committed for a minute or two, re-run the start-up scan (`_queue_missing`) for urgent items; that is what the restart did.
4. **Urgent per package, first in first out.** Rank evidence by the package's start (or its Work item's), not by the newest write, so a newer package or a mark write does not push an older package's bands back; and stage the package's whole set before the next package's.
5. **Do not let `mark/` writes be urgent.** `paths.is_package_evidence` covers everything under `.../evidence/`; the mark output is words-only for the run and its vectors should be background (`text_only` in `not_indexed` already treats it that way for the wait).
6. **Decide on the half-core cap for urgent evidence.** It is the reason big packages take 500 s; the cap is Tim's choice (2026-11-12) for the background, and whether evidence a run is waiting on should share it is his decision.
