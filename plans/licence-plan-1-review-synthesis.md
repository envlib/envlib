# Plan review `envlib-licence-plan-1`: synthesis

## Core

**The round.** Two arms reviewed the frozen plan, both executing on moto, an auth MongoDB 8.3 and the real
libraries:
- **Sonnet 5.5** (`--effort xhigh`), round `envlib-licence-plan-1`;
- **Fable 5.2** (`--effort high`), round `envlib-licence-plan-1b`. Its first run killed itself with a pattern kill
  that matched the brief in its own argv.

**What holds** (both arms, executed):
- the policy record in the RCG's metadata slot travels between clients and caches, and over plain HTTP;
- the record survives metadata-only pushes and other writers' pushes, from ebooklet 0.11 and 0.12 writers too;
- old readers (0.10.5, envlib 0.1.9) ignore it, and envlib-api's mirror already stores it;
- `_upsert_entry` is the only entry writer;
- the documented migration keeps the id and the exact `remote_conn`;
- the live facts are right.

**What's wrong:**
- **The API backstop** misses its own case, a listed entry re-licensed closed.
- **The credential-free `register`** can list an unverified, broken remote, because its "first registration"
  guard doesn't detect one. It also drops connection details when given a URL.
- **The re-licensing snippet** can't migrate a `LicenseRef-` dataset.
- **The refresher can't import envlib** under its existing invariant.
- **A catalogue replacement** silently deletes the policy.
- **The `"open"` default** fails 32 of the 43 existing mirror tests.

No finding was refuted. Remedies R1–R12 are below, for Mike to decide.

**Outside the plan:** two defects of the review harness surfaced in this round. They are recorded in the
harness's own tracker, not here.

---

## Arms

| Arm | Round | Exit | Wall | Executed | Notes |
|---|---|---|---|---|---|
| Sonnet 5.5 xhigh | `envlib-licence-plan-1` | 0 | 15 min | yes: moto, MongoDB 8.3, ebooklet 0.10.5–0.13.2, a spliced `sync`, live commons reads | collected envlib's tests only |
| Fable 5.2 high | `envlib-licence-plan-1` | 143 | 14 min | yes | killed itself (`killed 52`): its moto cleanup grepped `/proc/*/cmdline` and matched the brief; no report |
| Fable 5.2 high | `envlib-licence-plan-1b` | 0 | 22 min | yes: moto, `mongod --auth`, spliced `register` and `sync`, envlib 0.1.9, live commons reads | ran envlib's suite with `-x` |

## Findings and verdicts

Likelihood: ordinary, uncommon or rare, from the stated trigger.

| # | Finding | Arms | Likelihood | Verdict |
|---|---|---|---|---|
| 1 | API: a listed entry re-licensed closed stays listed, labelled open, and polled. The refused path keeps the old document, and the listed pass reads its old `user_meta.license`. The planned test can only pass by planting the licence in MongoDB. | both (both ran a spliced `sync`) | rare in the commons; ordinary for an own catalogue on `"open"` | **verified** (read `mirror.py:340,377`, plus two independent executions) |
| 2 | Credential-free `register`: `first_time` is "no stamped id", and `to_dict()` stamps it, so a never-published, never-fsck'd remote with a missing chunk registers with `verify_objects=False`. Only a pending `standard_name` stops it. | both (both ran it) | uncommon | **verified** (read `catalogue.py:1116`; the open item "The first `publish` skips CV validation…") |
| 3 | Credential-free `register` given a URL string writes an entry with `bucket`, `db_key` and `endpoint_url` null, overwriting a correct one; then `deregister(delete_data=True)` crashes (`UnboundLocalError`). | Fable (ran, spliced) | ordinary: a URL is what an owner sends | **verified** (read `_as_connection`, `catalogue.py:160`); the crash accepted (arm-run) |
| 4 | Migration creates a new `created_at`, so migrating versions out of order makes the older one "latest" in `query()` and on the API. | Fable (ran, spliced) | rare: no live dataset has two versions | **verified** (read `_version_key`, `catalogue.py:1310`) |
| 5 | The re-licensing snippet leaves `envlib_license_url` behind (`to_dict()` omits unset fields; `attrs.update` never deletes), and the plan's own rule then refuses the dataset everywhere. | both (ran with `doi` as stand-in) | ordinary: every `LicenseRef-` → open migration | **verified** (read `metadata.py:542-545`) |
| 6 | The refresher can't import envlib (`envlib/__init__` imports cfdb and pyproj; `test_api.py:738` forbids it). The policy is already in the mirror: `MongoStore(...).get_metadata()`. `MongoStore` is built only when `todo` is non-empty. A failed policy read has no defined meaning, and a flip costs a retire and re-mirror. A list-valued licence crashed the spliced sync. | both | certain: it blocks Decision 6 as written | **verified** (read `envlib/__init__.py`, `test_api.py:738`, `store.py:168`, `mirror.py:325`) |
| 7 | A catalogue replacement (`flag='n'`, like the October per-key republish) drops the slot. Writers stop enforcing, and an `"any"` instance stops filtering the commons. | both (Sonnet ran it) | rare; silent | **verified** (read ebooklet `utils.py`, "Never carry the OLD remote's metadata into a replacement") |
| 8 | Licence retires share the cap with real delistings: a vocabulary mistake blocks a genuine delisting, `allow-retires` passes both, and the message says "check the catalogue". | both (Fable ran it) | rare (top risk 2's own case) | **verified** (read `mirror.py:289-312`) |
| 9 | The API's open set is its own bundled envlib, so a newly curated open licence is refused, or a listed one retired on rollback, until envlib-api re-locks. The `"open"` default also delists NC entries on any existing second instance at upgrade. | both | rare | **accepted** (true by construction; no second instance exists today) |
| 10 | "A refused publish pushes nothing" is false: the early check reads the local file, the `'w'` session can pull newer attrs, and the authoritative refusal then comes after the push. | Sonnet (ran) | rare | **accepted-unverified** (arm-run; mechanism plausible from `publish`'s order) |
| 11 | An unpushed `set_metadata` in a cache overrides the remote slot for the next write from that cache, and is then pushed. | Fable (ran, real ebooklet) | rare | **accepted-unverified** (arm-run on real code) |
| 12 | Tests: the `"open"` default fails 32/43 existing mirror tests (their fixture writes no licence); the live check passes for the wrong reason (a `ValueError` about missing keys); the planned "first-time" tests can't reach `first_time=True` with the builders; the gaps listed by Fable §11. | both | certain | **accepted** (Sonnet ran 32 failed / 11 passed; read the builders) |
| 13 | `LicenseRef-` grammar: narrower than SPDX's `idstring` (refuses `LicenseRef-Proprietary`); `$` admits a trailing newline; SPDX's case rule (Fable: the prefix exact, the body case-insensitive) vs the plan's (prefix folded, body kept); the grammar not re-checked under `validate_cv=False`. | both | uncommon | **accepted-unverified** for the SPDX case rule (relayed, not fetched by me); the rest verified by reading |
| 14 | envlib 0.1.9 reads a `LicenseRef-` dataset under `validate_cv=False` and drops `license_url` on re-publish. | both (ran) | rare | **accepted** |
| 15 | Refusing `license_url` with any curated licence stops a future curated "by agreement" entry pointing at a per-dataset agreement. | Sonnet | rare: no such entry exists | **accepted** (design) |
| 16 | The Decision 5 gap (re-licensed closed while listed) is detectable from the member's attrs. | Sonnet | rare | **accepted** (design) |

## Remedies, for Mike to decide

| R | For | Proposal | Cost |
|---|---|---|---|
| R1 | #1 | In `sync`, a changed entry that is refused and currently listed is retired (as a licence retire, R6). Tests re-publish the RCG entry, never edit MongoDB. | small |
| R2 | #2, #3, #4 | Replace the credential-free `register(conn)` with `Catalogue.register_from(source_rcg, dataset_version_id, target_rcg)`. It copies the source entry's `remote_conn` and `created_at`, and refuses an id the source doesn't list or a `remote_conn` without `bucket` and `db_key`. Its verification rests on the source entry having been written by envlib (with `verify_objects` on, by default): a documented limit. A credential-free object check (HEAD each referenced object, an ebooklet helper) becomes its own item. | medium |
| R3 | #5 | A small helper on an open dataset, `envlib.set_license(ds, license, license_url=None)`, which sets both attrs and deletes a stale `envlib_license_url`. The docs use it, and the close-check starts from a `LicenseRef-`. | small |
| R4 | #6 | **The policy read:** the refresher reads the policy from the mirror (`MongoStore.get_metadata()`), every cycle, outside the `todo` branch. **The import:** envlib's `__init__` becomes lazy (PEP 562), and the policy parser goes into a cfdb-free `envlib/policy.py`, so the refresher imports `envlib.policy` and `envlib.vocabularies` without cfdb (the invariant test still passes). **A policy that can't be read or parsed in a cycle:** nothing new is listed and nothing is retired, with an alert, so there is no flip. **A non-string licence** is not open. | medium |
| R5 | #7 | The refresher alerts when the mirrored policy changes or disappears. The recovery notes (a replaced or recreated catalogue) say to re-run `set_policy`. | small |
| R6 | #8 | Licence retires are their own class: their own count against the cap, their own message and alert ("licence not open: …"). A real delisting is never blocked by them, and `allow-retires` prints what it will pass. | small |
| R7 | #9 | A release-checklist line: a licence added to the vocabulary needs envlib-api re-locked and redeployed before any producer uses it. The CHANGELOG states the `"open"` default as a breaking change. | docs only |
| R8 | #10 | `publish` checks the policy inside the member session, after `_validate_dataset` and before `eds.push()`, by a read-only RCG open. This replaces the early check. `_upsert_entry` stays authoritative. | small |
| R9 | #11 | `set_policy` discards its local changes when the push fails. | trivial |
| R10 | #12 | The mirror fixture gets an open licence by default. The live check asserts the policy message. A fixture for a true first registration deletes the stamped id. Tests for Fable's §11 gaps. | small |
| R11 | #13 | The grammar becomes SPDX's `LicenseRef-` + `idstring` (`[A-Za-z0-9.-]+`), via `fullmatch`, re-checked under `validate_cv=False`. The case rule is fetched from SPDX 3.0.1 at implementation and followed. | trivial |
| R12 | #14, #15, #16 | Documented limits: "upgrade to envlib ≥ 0.2.0 before using `LicenseRef-`"; `license_url` stays refused with curated licences until a curated entry needs it; the Decision 5 gap stays a documented limit. | docs only |

## Outside the plan: the harness

Recorded in the review harness's own tracker and `briefs/README.md` (2026-11-30).

## Applied (Mike agreed R1–R12, 2026-11-30)

| R | Where |
|---|---|
| R1 | envlib-api `mirror.sync`: a refused changed entry that is listed is retired (`licence_retired`); `test_licences.py::test_a_listed_entry_relicensed_closed_in_the_catalogue_is_delisted` re-licenses through the catalogue |
| R2 | envlib `Catalogue.register_from`; `test_licence_policy.py`'s `register_from` tests (unlisted id, no `bucket`/`db_key`, pending attrs, `created_at` copied, version order) |
| R3 | envlib `set_license`; the close-check test and the publishing page's migration start from a `LicenseRef-` |
| R4 | envlib's lazy `__init__` and `envlib/policy.py`; envlib-api reads the policy from `MongoStore.get_metadata()` every cycle; an unparsable policy blocks the cycle; `license_is_open` is `False` for a non-string |
| R5 | envlib-api alerts on every policy change; publishing page and `set_policy`'s docstring: re-run after a replacement |
| R6 | envlib-api: `licence_blocked` and `licence_retired`, their own cap check; `licence_pending` in `state` for `allow-retires`, which prints both lists |
| R7 | envlib-api README (release step) and CHANGELOG 0.8.0 (breaking default) |
| R8 | envlib `publish` and `register`: the check inside the member session, before the push |
| R9 | envlib `set_policy` discards its local changes on a failed push |
| R10 | envlib-api `World.publish` writes `CC-BY-4.0` by default; envlib's first-registration test deletes the stamped ids |
| R11 | `LicenseRef-` + SPDX `idstring`, `fullmatch`, the prefix exact (SPDX 3.0.1: "only the variable part (after `LicenseRef-`) is case insensitive"), re-checked under `validate_cv=False` |
| R12 | CHANGELOG and the publishing page |

Also found while building:
- `set_policy` created a missing catalogue (ebooklet's `flag='w'` creates one); it now checks first.
- `allow-retires` could not see a refused value's pending delisting from MongoDB, so `sync` records `licence_pending`.
