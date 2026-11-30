# Code review `envlib-licence-code-1`: synthesis

## Core

**The round.** Sonnet 5.5 (`--effort xhigh`) and Fable 5.2 (`--effort high`), blind and in parallel, on the
uncommitted envlib and envlib-api trees. Both executed: moto, MongoDB 8.3.7, node, both suites, both mutant
sets. Both reproduced the author's numbers: 282, 66 and 1,101 tests; 17 and 10 mutants, each killed for the right
reason.

**What held** (both executed):
- every check on the incoming entry, from any cache staleness tried;
- a real race (Fable, 8 trials, 0 violations);
- old readers;
- the mirror's policy read and its alert on a replacement;
- `set_license`;
- no spelling opens a closed licence, and the overlay can't make one open.

**What's wrong:** the policy can be bypassed or lost through **cache state**.
- **Pending changes ride later pushes:** an entry left pending by a failed push, or a metadata edit left by a
  killed `set_policy`, goes out unchecked with the cache's next push. Both arms put a closed entry into an
  open-only catalogue this way.
- **A warm cache stands in for the remote:**
  - after a replacement, re-running `set_policy`, the documented recovery, is a silent no-op, and `policy()`
    reports "open";
  - after a deletion, `set_policy` recreates the catalogue.
- **envlib-api:**
  - it keeps serving a listed closed document when its open replacement can't be listed;
  - its licence pass skips the recreated-catalogue guard;
  - one `allow-retires` passes delistings that came due after it was run;
  - several alerts repeat or are masked.
- **Test gaps:** 19 of Fable's 41 extra envlib mutants and 11 of its envlib-api mutants survive.

No finding was refuted. Remedies C1–C14 are below, for Mike to decide.

---

## Arms

| Arm | Exit | Wall | Executed | Notes |
|---|---|---|---|---|
| Sonnet 5.5 xhigh | 0 | 23 min | moto, MongoDB 8.3.7, node 26, both suites, both mutant sets (patched to print each kill's `E` lines), experiments E1–E7 and X1–X4, the SPDX annex | no subagents |
| Fable 5.2 high | 0 | 40 min | moto, MongoDB 8.3.7, node 26, both suites, both mutant sets, 41 extra envlib mutants and 18 extra envlib-api ones, experiments e1–e9 and X1–X9, a real race | delegated the envlib mechanical checks to one fork, and re-ran its two headline results itself |

The test credentials were held out of the scope for the round, and restored afterwards.

## Findings and verdicts

| # | Finding | Arms | Likelihood | Verdict |
|---|---|---|---|---|
| 1 | **Pending changes in a cache ride the next push unchecked.** A closed entry left pending by a failed push enters the catalogue after it declares open-only (both arms). A metadata edit left by a killed `set_policy` makes the checks read the local slot, and its later push erases the remote policy or declares open-only over a closed entry with no scan. | both (both ran it) | rare (a failed or killed push first) | **verified** (read: every write path pushes the whole journal; `_raise_on_push_failure` says the changes are kept) |
| 2 | **The documented recovery is a silent no-op from a warm cache.** ebooklet keeps a cached slot when the remote has no metadata section (`utils.py:620`), so after a replacement `set_policy('open')` sees "open", pushes nothing, and says it succeeded. `policy()` says "open" too, so the plan's live check would pass wrongly. A fresh client then publishes NC. | Fable (ran it) | uncommon: every recovery from a cache that held the policy | **verified** (read `utils.py:620` and `catalogue.py:1301`) |
| 3 | **`set_policy` recreates a deleted catalogue from a warm cache,** its cached entries included: `flag='r'` raises `RemoteMissingError` only when neither the remote nor a local file exists. | both (both ran it) | rare | **verified** (read ebooklet `utils.py:421`) |
| 4 | **`register_from` copies `bucket`, `db_key`, `endpoint_url` and `created_at` unverified.** Only `db_url` is read. A hand-edited source entry can point the commons entry's delete target elsewhere, or pin a version as latest with a future or non-date `created_at`. When the target already holds the entry, its `created_at` wins, which is undocumented and untested. | Fable (ran it); Sonnet (precedence) | rare | **verified** (read: the read session uses `db_url` alone; `catalogue.py:1399`) |
| 5 | **envlib-api keeps serving a listed closed document while its open replacement can't be listed** (a failed re-point, refresh or acknowledgement), with no licence alert. | Sonnet (ran it) | rare | **accepted-unverified** (arm-run; the mechanism matches `mirror.py:393`) |
| 6 | **envlib-api's licence pass skips the recreated-catalogue guard:** removals are held, licence delistings applied. | Fable (ran it) | rare | **verified** (read: the licence pass checks neither `uuid` nor `catalogue_ok`) |
| 7 | **`allow-retires`:** one allowance also passes licence delistings that came due after the operator looked; `licence_pending` is written before the retires and only while filtering, so it goes stale; its consumption moved after `verify()`, so a failed `verify()` leaves it live. | both (both ran it) | rare | **verified** (read `mirror.py:388-410`) |
| 8 | **Alerts:** an unreadable policy reuses the `('blocked',)` key, so it's masked by any outstanding block; an early-returning or failed cycle clears the refused and licence-blocked keys, so they re-alert; a fresh database alerts "any → open" on its first cycle. | both (both ran it) | occasional | **verified** (read `refresher.py:197-230`) |
| 9 | **The lazy `__init__`** drops `envlib.catalogue` and `envlib.metadata` as attributes after a bare `import envlib` (order-dependent). Nothing in the two repos relies on it, and the CHANGELOG doesn't say. | both | rare | **accepted** (both arms ran it) |
| 10 | **Docs:** the recovery note (#2); "the commons declares it" isn't true until step 7; "a refused publish pushes nothing" holds only for the session check; `register_from` needs `db_url`, which is undocumented and has the wrong reason in its message; the migration example uses the owner's credentialed connection as the source; the upgrade limit is in the CHANGELOG only; the architecture plan still says open-only at lines 94, 308, 327, 332, 524 and 698. | both | — | **verified** (grep and read) |
| 11 | **Untested guarantees:** an unknown policy value, a non-dict record, `register_from`'s id check, unstamped ids, `created_at` precedence, the discard on a raised push, nothing left pending after a refusal, a refused `register` pushing nothing, `license_url` reaching the entry; in envlib-api, the licence class's own count, the cap's boundary, an open new value not retired, the recreated guard, the alert clearing, the link's checks and the CLI output. | both (ran extra mutants) | — | **accepted** (arm-run mutants; their names match the untested lines) |
| 12 | **The mutant runners** count any FAILED or ERROR line naming the test, and never run the tests unmutated first. With a dead loopback proxy, a comment-only mutant was "killed". The recorded kills are genuine. | Fable (ran counter-examples) | — | **accepted** (read `plans/licence/mutate.py:57-63`) |
| 13 | **`license_url`** stores CR/LF, TAB, NUL and any length as given; `http://[::1` raises a bare `ValueError`. | Fable (ran it) | rare | **verified** (read `metadata.py:219-231`) |
| 14 | **A non-string licence** reaches a no-policy catalogue (pre-existing) and crashes `Catalogue.licenses` and `/catalogue/distinct/license` for every reader. The new `"any"` test asserts that such an entry gets listed. A stored `'cc-by-4.0'` (lowercase, hand-written attrs) is refused by an open-only catalogue. ruff isn't clean on the new tests. | Fable, Sonnet | rare | **accepted** (Fable ran it end to end; ruff re-run by me: 10 new findings) |

## Remedies, for Mike to decide

| C | For | Proposal | Cost |
|---|---|---|---|
| C1 | #1 | Before every catalogue push (`_upsert_entry`, `deregister`, `set_policy`), judge **every** pending entry against the remote's policy, and refuse a pending metadata edit this call didn't make, naming the remedy (discard it, or delete the cache file). A test for each arm's scenario: a failed push, and a killed `set_policy`. | medium |
| C2 | #2, #3 | **Read the remote, never the cache, for anything about the policy.** `policy()`, `set_policy`'s existence check and its comparison, and both checks read through a fresh, cold read-only open (a temporary cache file). A missing remote then raises, and a replaced one reads "no policy". `set_policy` pushes whenever the remote differs. The cost is one extra small catalogue download per publish, register and policy call. Tests: a warm cache after a replacement, and after a deletion. | medium |
| C3 | #4 | `register_from` refuses a `created_at` that isn't an ISO time, or is later than now. When the target already holds the entry, the target's `created_at` stands (envlib's "set once" rule), documented and tested. The connection fields stay copied as given, as a **documented limit**: the commons registers from catalogues it trusts, and `deregister(delete_data=True)` needs the target bucket's own credentials. | small |
| C4 | #5 | After the listing loop, any listed document still not open is retired, as a licence retire. | small |
| C5 | #6 | The licence pass is held under the same guards as removals (a failed catalogue refresh, an unacknowledged uuid), with the reason in `licence_blocked`. | small |
| C6 | #7 | `allow-retires` records the licence ids it printed; an over-cap licence pass may pass only those. `licence_pending` is written after the pass and cleared when filtering is off. The allowance is consumed where it's used, in each pass. | small |
| C7 | #8 | An unreadable policy gets its own alert key. Keys are cleared only by a cycle that ran its check. The first observation of a policy on a fresh database is recorded without an alert. | small |
| C8 | #9 | `catalogue` and `metadata` join the lazy names (as submodules), so `envlib.catalogue` works after a bare `import envlib`; a test pins it. | trivial |
| C9 | #10 | Fix each doc point. The migration example reads the source catalogue credential-free, by URL. The "commons declares it" line stays: it is true from step 7, the day of the release. | small |
| C10 | #11 | A test for each listed guarantee, each shown to kill the arms' surviving mutant (the mutants join the JSON lists). | medium |
| C11 | #12 | Both runners first run the named tests unmutated and require them to pass, else report BASELINE FAILED. A crash in a named test still counts as a kill (the mutant was detected). | small |
| C12 | #13 | `license_url`: refuse control characters and whitespace, at most 2,048 characters, and a `ValidationError` for an unparsable URL. | trivial |
| C13 | #14 | A non-string licence is malformed, not a licence choice. envlib-api refuses it on every instance (as a value failure), `license_links` tolerates it, and the `"any"` test stops endorsing it. The lowercase stored licence stays a documented limit (fail-safe, hand-written attrs only). ruff gets cleaned. | small |
| C14 | — | Add C1–C3's cases and envlib-api's new tests to the mutant sets, re-run both sets, and re-mutate after each fix. | (part of C10) |

## Decided and applied (Mike, 2026-11-30)

Mike agreed the remedies with three trimmed, as rare cases that needed new machinery: C1 became a loud refusal
rather than a judgement of every pending entry; C2 reads the remote only where a stale cache is unsafe
(`policy()` and `set_policy`), since for the write checks a stale cache can only be stricter; and C6 dropped
"pass only the printed ids" for a documented limit.

| C | Where |
|---|---|
| C1 | envlib `_refuse_pending`, called before every catalogue push (`_upsert_entry`, `deregister`, `set_policy`): an unpushed change other than this call's own key, or an unpushed metadata edit, refuses with the remedy. Tests: a failed push's pending closed entry; an interrupted `set_policy`; a retry of the same write |
| C1, found while testing | a re-run of a publish or register whose catalogue push failed was a silent no-op (the cache already held the entry). The no-op shortcut now skips an entry still pending. Pre-existing |
| C2 | envlib `_remote_metadata` (a cold read-only open of a throwaway cache) for `policy()`, `set_policy`'s existence check and its comparison. Tests: a warm cache after a replacement, and after a deletion |
| C3 | `register_from` refuses a `created_at` that isn't a past ISO time; the target's own `created_at` stands; the connection fields are a documented limit ("Register from catalogues you trust") |
| C4 | envlib-api judges licence delistings after the listing, from what is served |
| C5 | the licence pass is held under the removals' guards (a failed refresh, an unacknowledged uuid) |
| C6 | `licence_pending` is written after the pass and empty when not filtering; one allowance is used by one pass |
| C7 | `policy_unreadable` has its own alert key; refused and licence-blocked keys clear only after a cycle that ran the licence pass; a fresh database records its first policy silently |
| C8 | `envlib.catalogue` and `envlib.metadata` resolve lazily as attributes |
| C9 | the publishing page (the wording of the policy and the refusal, the recovery note, the pending-changes refusal, the upgrade limit, `register_from`'s `db_url`, `created_at` and trust); the example reads the source catalogue by URL; the architecture plan's open-only lines |
| C10 | envlib's licence tests 52 → 78 cases, envlib-api's 14 → 31; each surviving mutant of both arms that still applies joined the mutant lists |
| C11 | both runners run the named tests unmutated first (BASELINE FAILED otherwise), checked with a dead loopback proxy |
| C12 | `license_url`: no whitespace or control characters, at most 2,048 characters, a `ValidationError` when unparsable |
| C13 | envlib refuses a non-string licence even under `validate_cv=False`; envlib-api treats one as a malformed entry on every instance; `license_links` tolerates it; ruff is clean on the new files |

Mutants after the fixes: envlib 35 of 35, envlib-api 29 of 29, KILLED by their named tests after a passing baseline.
