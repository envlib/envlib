# Code review (narrow): three fixes to the licence-policy work

## Framing

I wrote this code and its tests, and I am reviewing my own work. A first code review of this change
(round `envlib-licence-code-1`) found real defects, and I fixed them. This round looks only at the three fixes
that are new mechanism rather than a local check, before they are released. Be direct: if something is wrong,
say so and show why.

**The stack, briefly.**
- **ebooklet** is a key-value file synced to an S3/B2 remote. An RCG is an ebooklet whose values are catalogue
  entries. A write session (`ebooklet.open_rcg(conn, local_path, flag='w' | 'c')`) holds a remote lock, keeps
  pending changes in the local file's journal until `rcg.changes().push()`, and a push sends everything pending.
- **envlib** is a catalogue of cfdb datasets on an RCG (`envlib/catalogue.py`). A catalogue can declare an
  open-licences-only policy in its RCG metadata slot (`envlib/policy.py`), and envlib refuses a non-open licence
  for every writer.
- **envlib-api's refresher** mirrors one catalogue into MongoDB (`envlib_api/mirror.py`, `refresher.py`); the API
  serves what is mirrored, and an instance filters non-open entries.

The whole change is the uncommitted working trees of both repos (`git status`, `git diff HEAD`; new files are
untracked). The plan is `envlib/plans/licence-plan-1.md`. The first round's record is
`envlib/plans/licence-code-1-review-synthesis.md`: it lists the findings and, in its last table, what was applied.

## In scope

1. **The pending-changes refusal** (C1 there). `_refuse_pending` in `envlib/catalogue.py`, and its calls in
   `Catalogue._upsert_entry`, `Catalogue.deregister` and `Catalogue.set_policy`. Before a catalogue push, a write
   refuses when the local cache holds an unpushed change other than this call's own key, or an unpushed metadata
   edit (read from ebooklet's private `rcg._journal.meta_pending`). The goal: a change left by an earlier failed
   or interrupted call never rides a later push unjudged by the policy.
2. **The retry fix.** In `Catalogue._upsert_entry`, the "true no-op" shortcut no longer applies while this
   entry is still pending (`own_pending`, returned by `_refuse_pending`). Before, re-running a `publish` or
   `register` whose catalogue push failed silently did nothing, because the cache already held the entry.
3. **envlib-api's licence pass** (C4–C6 there). In `envlib_api/mirror.py`'s `sync`:
   - the licence delistings are judged after the listing loop, from the documents MongoDB now serves;
   - they are held under the removals' guards (a failed catalogue refresh, an unacknowledged catalogue uuid);
   - they have their own cap check;
   - one `allow-retires` allowance is used by one pass (`_consume_allowance`, `allowed = False`);
   - `licence_pending` (read by `licence_due`, `retire_preview` and `envlib-api allow-retires`) is written after
     the pass, and empty when not filtering.

   The related alert handling is `Refresher._handle_sync` in `envlib_api/refresher.py`.

Out of scope: everything else in the change, including the other remedies, unless one of the three depends on it.

## How I would like you to work

- **Execution means running the code under review.** Both suites run (reproduction notes below). The decisive
  experiments drive the real code against the goals above. For example:
  - can `_refuse_pending` refuse a write it should allow (a fresh cache, a cache after a successful push, a
    retry of the same write, a `deregister` retry, a cache whose remote was replaced or recreated, concurrent
    clients), so that producers are blocked? Can it allow one it should refuse (a pending deletion, a pending
    entry under another key, a metadata edit, a change made between its check and the push)?
  - does its remedy (`changes().discard()`, or deleting the cache file) work, and leave nothing behind?
  - is reading `rcg._journal.meta_pending` sound on ebooklet 0.13.2: set when it should be, cleared by a push and
    by `discard()`, and persisted across a reopen?
  - can the retry fix push something it shouldn't, bump `modified_at` wrongly, or still miss a pending entry?
  - can the licence pass leave a non-open document listed on a filtering instance, retire an open one, retire
    what the removal pass held, mis-count, or let one allowance pass both kinds of retire? Is `licence_pending`
    right after a restart?
  - can a test or mutant for these pass against the defect it names?

  A re-implementation of the logic in a script of your own is a model of your reading, not a test of the code.
  Mutating a copy to see whether a test would fire is encouraged. Run mutants with `PYTHONDONTWRITEBYTECODE=1`,
  on copies.
- **Give the evidence for every experiment.** For each experiment a finding rests on, paste its command and raw
  output.
- **Keep the severity classes apart.** "Wrong" is one class: a non-open licence reaching an open-only catalogue
  or a filtering instance; an open dataset refused or delisted; a legitimate write refused; a check that can be
  bypassed silently; a test that passes against the defect it was written for. "I would design this differently"
  is another class.
- **For each finding, state what has to happen for it to bite** (its trigger), and how often you expect that.
- Do not open git-ignored local machine configuration; it is out of scope. Never modify the repos' existing
  files; work in copies. Do not contact any S3 or B2 endpoint other than a local moto server, and never write to
  a remote. Do not expose anything you run to the public internet: no tunnels and no public listeners.

## Reproduction notes

- **envlib:** `uv sync`, then `uv run pytest envlib/tests` (a live S3 tier skips without credentials, which are not
  in your copy). The tests for this change are `envlib/tests/test_licence_policy.py` (on a local moto server) and
  `test_licences.py`. `no_proxy=127.0.0.1,localhost` avoids a loopback proxy in the environment.
- **envlib-api:** `uv sync`, then `PYTHONPATH=<absolute path of your envlib copy> ENVLIB_API_TEST_MONGO_URI=...
  uv run pytest`. envlib's new version is unreleased, so it must be on `PYTHONPATH`, as an **absolute** path. The
  MongoDB tests need an auth-enabled MongoDB, as a user that can create users and roles; without the variable
  they skip. If you cannot get one, say so, and mark any claim that depends on MongoDB as reasoning. The tests for
  this change are `envlib_api/tests/test_licences.py`.
- **Mutants:** `.venv/bin/python plans/licence/mutate.py plans/licence/mutants.json` in envlib, and
  `PYTHONPATH=<absolute envlib path> ENVLIB_API_TEST_MONGO_URI=... .venv/bin/python planning/mutate.py
  planning/mutants_licences.json` in envlib-api. Both run each mutant's named tests unmutated first.

## Deliverable

A ranked list of findings, most serious first. For each, give:
- what it is and why it matters;
- its trigger, and how often you expect it to bite;
- your confidence;
- the evidence: the file and line, or the command and its actual output.
