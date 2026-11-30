# Code review `envlib-licence-code-2` (narrow): synthesis

**The round.** Fable 5.2 (`--effort high`), alone, on Mike's go (2026-11-30). In scope were three fixes from
round `envlib-licence-code-1`: the pending-changes refusal, the retry fix, and envlib-api's `sync` licence pass.
It ran 50 minutes, executing:
- envlib's suite: 308 passed;
- envlib-api on MongoDB 8.3.7;
- both recorded mutant sets, all killed;
- 24 mutants of its own;
- a real SIGKILL of `set_policy`;
- three concurrent publishers.

**What held:** no false refusals in ordinary multi-client use; replaced and rolled-back remotes reconcile;
concurrency holds; the retry fix and `modified_at` hold; `meta_pending` is sound on ebooklet 0.13.2, across a
kill.

| # | Finding | Likelihood | Verdict | Applied |
|---|---|---|---|---|
| 1 | A `deregister` whose catalogue push failed could not be retried ("no catalogue entry"), and then blocked the cache. | rare | verified (read `deregister`) | the retry finishes a pending deletion; a pending write of the same key still goes through the lookup |
| 2 | An unpushed `flag='n'` replacement passed `_refuse_pending`, and the next publish replaced the catalogue and erased its policy. | very rare | verified (read; `journal.replace_pending`) | refused too |
| 3 | envlib-api: a removal within the cap consumed the allowance meant for the licence pass. | rare | verified (read `mirror.py`) | consumed only by the pass that needs it (an empty catalogue, or over the cap) |
| T | Six surviving mutants: a pending deletion, the deregister retry, the no-op shortcut, the failed-refresh hold, `licence_pending` after delisting, licence-blocked clearing | — | accepted (arm-run) | a test for each; each mutant joined the lists |
| D | Design notes: "retry that call" was wrong for `set_policy`; `policy-unreadable` was cleared by a failed cycle; `allow-retires` didn't say one allowance passes one pass | — | verified | message, clearing and CLI line fixed |
| D | Design notes left as they are: the refusal comes after the member push; a deleted catalogue with a warm cache is refused with the "unpushed changes" reason; one failed push blocks the cache; a recreated catalogue listing everything is adopted and delisted in one cycle; `licence_pending` can go stale across an early return | — | accepted | none (agreed with Mike) |

After the fixes, both runners first ran each named test set unmutated:
- envlib: 40 of 40 mutants killed;
- envlib-api: 34 of 34 killed.
