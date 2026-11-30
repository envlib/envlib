# The software for any licence, the commons open-only (revised after plan review `envlib-licence-plan-1`)

## Core

**What is being decided.** envlib validates and publishes a dataset under any licence. A catalogue can declare
"open licences only", and envlib then refuses a non-open licence for anyone writing there. The commons declares
it. envlib-api filters non-open entries as a second, server-side check, per instance. This implements decisions
1–6 of the item, with remedies R1–R12 (Mike agreed them, 2026-11-30).

**The mechanism:**
```text
license.json: every entry gains "open": true|false; Copernicus-1.0 goes; NC entries are open: false
Metadata.license: a curated entry, or LicenseRef-<idstring> (never open; needs the new license_url)
envlib.set_license(ds, license, license_url=None)              # sets both attrs, deletes a stale license_url
Catalogue.set_policy(rcg, licenses='open')                     # {'envlib_policy': {...}} in the RCG metadata slot
publish/register → _check_policy(policy, meta)                 # in the session before push, and under the RCG lock
Catalogue.register_from(source_rcg, dvid, target_rcg)          # a migration: only the target's credentials
envlib-api: policy from the mirror; filter if config "open" or the catalogue declares open-only
```

**Top risks.**
1. **The policy is enforced by the client.** An envlib older than this release ignores it. That matters for the
   trust's ingest images until they're rebuilt; the API's check is the backstop.
2. **A vocabulary mistake becomes an outage.** If `CC-BY-4.0` lost `open: true`, the API would delist all 18. The
   guards: a test pins the open set, and licence retires have their own cap and alert.
3. **The policy can vanish silently:** a catalogue replacement (`flag='n'`) drops the slot. The refresher alerts on
   any change, and the recovery notes say to re-run `set_policy`.

**What the review changed** (Sonnet 5.5 and Fable 5.2, both executing; 16 findings, none refuted; synthesis
`envlib/plans/licence-plan-1-review-synthesis.md`):

| Before | After | Why (finding) |
|---|---|---|
| A credential-free `register(conn)`, refusing a "first registration" | `register_from(source_rcg, dvid, target_rcg)`: copies the source entry's `remote_conn` and `created_at`, refuses an id the source doesn't list (R2) | `to_dict()` stamps the id, so a never-verified broken remote registered; a URL dropped `bucket`/`db_key`; a migration reset `created_at` and could invert versions (#2–#4) |
| The re-licensing snippet | `envlib.set_license(ds, …)`, which deletes a stale `license_url`; the close-check starts from a `LicenseRef-` (R3) | `attrs.update` never deletes, so the plan's own rule refused the migrated dataset (#5) |
| The early check by a read-only RCG open, before the member opens | A check inside the member session, after validation and before `push` (R8) | A stale local file passed the early check, and the refusal came after the push (#10) |
| The refresher reads the policy through `Catalogue.policy` and `license_is_open` | It reads the policy from the mirror (`MongoStore.get_metadata()`), every cycle. `envlib.policy` and `envlib.vocabularies` become importable without cfdb (a lazy `envlib/__init__`). An unreadable policy lists and retires nothing, and alerts (R4) | The refresher's invariant forbids importing cfdb; a failed read had no meaning; a list-valued licence crashed `sync` (#6) |
| A refused changed entry is skipped; a listed pass reads MongoDB | A refused changed entry that is listed is retired (R1) | The listed document keeps the old licence, so the backstop missed its own case (#1) |
| Licence retires share the cap and the message | Their own class: their own count, message and alert, never blocking a real delisting; `allow-retires` says what it passes (R6) | A vocabulary mistake blocked a genuine delisting, and one `allow-retires` passed both (#8) |
| No alert on policy changes | The refresher alerts when the mirrored policy changes or disappears; the recovery notes say to re-run `set_policy` (R5) | A replacement drops the slot silently (#7) |
| — | `set_policy` discards its local changes when the push fails (R9) | A pending local edit overrode the remote policy (#11) |
| `^LicenseRef-[A-Za-z0-9.]+-[A-Za-z0-9.-]+$`, the prefix folded | SPDX's `LicenseRef-` + `idstring`, by `fullmatch`, with SPDX 3.0.1's case rule, also re-checked under `validate_cv=False` (R11) | Narrower than SPDX; `$` admits a newline; the case rule (#13) |
| Tests as listed | The mirror fixture gets an open licence by default; the live check asserts the policy message; a first-registration fixture deletes the stamped id; the gaps the review listed (R10) | 32/43 mirror tests failed under the default; checks that pass for the wrong reason (#12) |
| — | A release-checklist line and a breaking-default CHANGELOG note (R7); documented limits (R12) | The API's open set is its own release's (#9); 0.1.9 drops `license_url`; the curated-licence `license_url` refusal; the re-licensed-while-listed gap (#14–#16) |

---

## Context

- **The tracker item** is "The software for any licence, the commons open-only" in `envlib/OPEN_WORK.md`
  (`### envlib`). Its "Decided" bullets 1–6 are Mike's rulings of 2026-11-29 and 2026-11-30.
- **Agreed after the draft** (2026-11-30): `licenses = "any"` still obeys the catalogue's own policy, and `"open"`
  filters regardless. A second instance for other catalogues already exists as a deployment option
  (`catalogue_url`, `[mongo] database`).
- **The facts** (ran or read; both arms re-ran most of them):
  - **Live:** the commons RCG's metadata slot is `None`; its format is 2 (per-key); all 18 entries are
    `CC-BY-4.0`, each `remote_conn` holding exactly `bucket`, `db_key`, `db_url` and `endpoint_url`.
  - **The vocabulary** has nine entries: eight SPDX and `Copernicus-1.0`. The loader prefers a user overlay, which
    `refresh` never writes. envlib-api reads the bundled file (`edr.py:93`).
  - **Validation:** `license` is a CV field, so `validate_cv=False` trusts it. `publish` and `register` use
    `validate_cv=first_time`, and `first_time` is "no stamped id", which `to_dict()` always stamps. So a licence
    in attrs reaches an entry unchecked, even "Proprietary, all rights reserved" (Fable ran it).
  - **ebooklet 0.13.2:**
    - the RCG metadata slot travels between clients and caches on `'r'`, `'w'` and `'c'`, and over HTTP;
    - a metadata-only push commits, and other writers' pushes keep the slot (also from ebooklet 0.11 and 0.12);
    - 0.10.5 readers read the RCG;
    - a replacement (`flag='n'`) drops the slot;
    - an unpushed local edit overrides the remote;
    - `fsck` needs write credentials;
    - a `db_url` connection reads over HTTP.
  - **envlib-api:**
    - `ebooklet.mongo.refresh` mirrors the slot, so `MongoStore(db, 'catalogue', reader).get_metadata()` returns
      it from the same commit as the membership;
    - the refresher imports neither cfdb nor fastapi (`test_api.py:738`);
    - `envlib/__init__` imports `catalogue`, and with it cfdb and pyproj;
    - a changed key's MongoDB document is replaced only after the member refresh (`mirror.py:340,377`).
  - **The suite:** 236 tests in 292 s, mostly the live tests on `achelous`. The mirror tests: 43 in 24 s with
    MongoDB.

## Decisions

1. **The vocabulary** (decisions 1, 3 and 6).
   - **Each entry gains `open`,** judged against the Open Definition 2.1:
     - `true`: `CC-BY-4.0`, `CC-BY-SA-4.0`, `CC0-1.0`, `ODbL-1.0`, `CC-BY-3.0`, `CC-BY-SA-3.0`;
     - `false`: `CC-BY-NC-4.0`, `CC-BY-NC-SA-4.0`.
   - **The header:** `_meta` gains `"open_definition": "2.1"`; `source` drops "open-access licenses only".
   - **`Copernicus-1.0` is removed.** The "envlib extensions" concept stays; no closed extension is added now.
   - **`vocabularies.license_is_open(name) -> bool`:**
     - it reads the bundled file only, never the overlay;
     - it is `False` for a `LicenseRef-`, an unknown name, a non-string or a missing flag.
   - **A test pins the open set.** Every entry carries a boolean `open`, and no curated name starts with
     `LicenseRef-`.
2. **Custom licences** (decision 3; R3, R11).
   - **The setter** accepts a curated name as today, or SPDX's `LicenseRef-` + `idstring` (`[A-Za-z0-9.-]+`), by
     `fullmatch`.
     - The case rule follows SPDX 3.0.1, fetched at implementation and cited in the code.
     - The grammar is re-checked under `validate_cv=False`, because a grammar never drifts.
   - **A new General field, `license_url`:** a plain http(s) URL without userinfo. It is not an identity field.
   - **The cross-field rules are syntactic, and run whatever `validate_cv` is:**
     - a `LicenseRef-` without `license_url` is reported by `missing_fields()`;
     - `license_url` with a curated licence is refused in `to_dict()` and `_validate_dataset`.
   - **`envlib.set_license(ds, license, license_url=None)`** works on an open dataset. It validates through
     `Metadata`, sets `envlib_license`, and sets or deletes `envlib_license_url`. It is the one way the docs change
     a licence.
   - **envlib-api's `rel=license` link** uses `license_url` for a `LicenseRef-`.
3. **The catalogue's policy** (decision 2; R5, R8, R9).
   - **The record:** `{'envlib_policy': {'licenses': 'open'}}` in the RCG's metadata slot. Other keys are kept. A
     slot that isn't a dict, or holds an unknown policy key or value, refuses every write ("this envlib does not
     understand the catalogue's policy; upgrade envlib"). Readers never parse it.
   - **A cfdb-free parser:** the parser lives in `envlib/policy.py`, which imports nothing heavy.
   - **`Catalogue.set_policy(rcg_remote_conn, *, licenses)`:**
     - it takes `'open'` or `'any'`, where `'any'` removes the record;
     - setting `'open'` refuses, listing the entries, while any entry's licence is not open;
     - it never creates an RCG;
     - a failed push discards its local changes.
   - **`Catalogue.policy(rcg_remote_conn) -> dict`** reads the record, over a public URL too.
   - **Where it is checked,** both times by one helper, `_check_policy(policy, meta)`:
     - in `publish`, inside the member session, after `_validate_dataset` and before `eds.push()`. It reads the
       RCG `flag='r'`, and a missing RCG means no policy. So a refused publish pushes nothing;
     - in `_upsert_entry`, under the RCG's write lock. This is the authoritative check, and it covers every entry
       write.
4. **The migration** (the item's "For the plan"; decision 5; R2).
   - **`Catalogue.register_from(source_rcg, dataset_version_id, target_rcg, **open_kwargs)`:**
     1. it reads the source entry. It refuses an id the source doesn't list, or a `remote_conn` without `bucket`
        and `db_key`;
     2. it opens the member `flag='r'` from that `remote_conn` and validates (`validate_cv=False`). It refuses if
        any derived attr would change, because writing attrs needs the owner;
     3. it writes the entry under the target's policy, with `user_meta['created_at']` carried from the source.
   - **So a migration needs only the target's credentials,** and the entry's connection is copied, never retyped.
   - **Its verification** rests on the source entry having been written by envlib's `publish` or `register`, which
     run `fsck` by default. This is a documented limit. A credential-free object check (HEAD each referenced object,
     an ebooklet helper) becomes its own item.
   - **`register(conn)` is unchanged:** it still needs the owner's credentials.
   - **The documented path:**
     1. the owner calls `set_license` and pushes;
     2. the owner updates their own entry (`register`);
     3. the trust calls `register_from(owner_rcg, dvid, commons)`;
     4. the owner decides whether to deregister from their own catalogue (decision 5), only after step 3, since
        step 3 reads that entry.
5. **Leaving the commons** (decision 4). The trust deregisters on the owner's request, at any time, and asks for no
   reason.
   - **Why the trust acts:** owners don't hold the commons's write credentials.
   - **Deleting the data** stays with the owner, through `delete_remote()`.
   - **To re-license a commons dataset closed,** ask for the delisting first. Until then the entry still says
     open. This is a documented limit (rare).
   - **The channel and response time** become an envlib-trust item. Until then, the docs say to open an issue on
     envlib's GitHub repository.
6. **The API** (agreed with Mike, 2026-11-30; R1, R4, R5, R6).
   - **The setting:** `[refresher] licenses = "open"` (the default) or `"any"`. An unknown value is refused at load.
   - **The effective rule:** filter when the config says `"open"`, or when the catalogue declares open-only.
   - **The policy** is read every cycle from the mirror, `MongoStore(db, CATALOGUE_ID, reader).get_metadata()`,
     outside the `todo` branch, and parsed by `envlib.policy`.
   - **The import:** `envlib/__init__.py` becomes lazy (PEP 562 `__getattr__`), so importing `envlib.policy` or
     `envlib.vocabularies` loads no cfdb, and `test_api.py:738` still passes. `license_is_open` comes from
     `envlib.vocabularies`.
   - **A policy that can't be read or parsed** in a cycle: nothing new is listed and nothing is retired, with an
     alert.
   - **When filtering:**
     - a new or changed entry whose licence is not open is never refreshed or listed (`out['refused']`). If it is
       currently listed, it is retired;
     - each cycle, listed documents are also checked from MongoDB, which covers documents listed before the
       upgrade. A non-open one is retired.
   - **Licence retires are their own class:**
     - their own count against `max_retires_per_cycle`;
     - their own blocked message ("licence not open: …") and alert;
     - a real delisting is never blocked by them;
     - `allow-retires` prints what it will pass.
   - **Alerts:** once per refused key, and whenever the mirrored policy changes or disappears.
   - **A second instance** for other catalogues sets `"any"`. The README's "A second instance" section gains the
     key.
7. **Docs** (R7, R12).
   - **`vocabularies.md`:** the licence paragraph is rewritten (open flags, `LicenseRef-`, `license_url`).
   - **`publishing.md`** gains three sections:
     - "A catalogue's licence policy", with the recovery note: re-run `set_policy` after replacing or recreating
       the catalogue;
     - "Moving a dataset into the commons": `set_license`, then `register_from`, run as a docs test on moto from a
       `LicenseRef-` start;
     - "Leaving the commons".
   - **`data-model.md`:** the General Metadata line gains `license_url`.
   - **Copernicus examples:** the quickstart and `producing-datasets.md` use `CC-BY-4.0`, keeping the Copernicus
     attribution.
   - **The architecture plan:** lines 332 and 602 are updated.
   - **The documented limits:**
     - migration verification rests on the source entry;
     - the re-licensed-while-listed gap;
     - upgrade to envlib ≥ 0.2.0 before using `LicenseRef-`, because 0.1.9 drops `license_url`;
     - `license_url` refused with curated licences until a curated entry needs it.
   - **The CHANGELOG:**
     - envlib **0.2.0**;
     - envlib-api **0.8.0**, whose `"open"` default is marked breaking for any instance serving non-open entries.
   - **envlib-api's release checklist** gains a line: a licence added to envlib's vocabulary needs envlib-api
     re-locked and redeployed before any producer uses it.

## Steps

1. **envlib, the vocabulary and `Metadata`:**
   - **The files:** `license.json`, `license_is_open`, the grammar, `license_url`, its rules and `set_license`.
   - **Copernicus:** its uses in the tests (`test_vocabularies.py:108,110`, `test_metadata.py:88,253`,
     `test_catalogue.py:262,404`, `conftest.py:41`, `docs_support.py:466`) become `CC-BY-4.0`.
   - **Tests:**
     - the pinned open set;
     - the overlay ignored, using an overlay marking NC open;
     - the grammar, including a trailing newline, `LicenseRef-Proprietary` and the case rule;
     - both `license_url` rules under `validate_cv=True` and `False`;
     - `set_license`, from `LicenseRef-` to open and back;
     - a non-string licence;
     - a closed licence that validates.
2. **envlib, `policy.py`, the lazy `__init__`, the policy and `register_from`.** The tests run on a local moto
   server, through a session fixture reusing `docs_support`'s moto helpers, not the live bucket.
   - **The import:** importing `envlib.policy` and `envlib.vocabularies` loads no cfdb, checked in a subprocess.
   - **Across clients:** the policy is set with cache A and refused with cache B, B's cache warmed before the
     policy is set.
   - **Every door refuses:** `publish`, first `register`, re-`register` (`validate_cv=False`) and `register_from`.
   - **Session versus local file:** a refused publish leaves the member unpushed, including when the local file is
     stale and the session's attrs differ.
   - **`set_policy`:**
     - it refuses while a closed entry exists; `'any'` removes the record; it never creates an RCG;
     - a failed push leaves the remote and the cache unchanged;
     - a slot that isn't a dict, or holds an unknown key, refuses writes while `Catalogue()` still reads.
   - **`register_from`:**
     - it refuses an unlisted id, an incomplete `remote_conn` and a pending derived attr;
     - it keeps the id, `remote_conn` and `created_at`;
     - two versions migrated out of order keep their order.
   - **`deregister`** still works under an unknown policy.
   - **The close-check end to end:** a `LicenseRef-` dataset published to its own RCG is refused by a policy RCG,
     then `set_license`, `register`, `register_from`, with the same id.
3. **envlib docs** (Decision 7), then `mkdocs build --strict` and the docs tests.
4. **Mutants** for envlib, on copies with `PYTHONDONTWRITEBYTECODE=1`. Each must fail a named test, and any fix is
   re-mutated.
   - **The policy:**
     - the check dropped from `_upsert_entry`;
     - the check dropped from the session before push;
     - the check run only on a first registration;
     - an unknown policy read as `'any'`;
     - `set_policy` without its discard;
     - `set_policy` without its check of existing entries.
   - **`license_is_open`:** reading through the overlay; `True` for an unknown name.
   - **The grammar:** `match` for `fullmatch`; not re-checked under `validate_cv=False`.
   - **`license_url` and `set_license`:** the `license_url` rule dropped under `validate_cv=False`; `set_license`
     not deleting `license_url`.
   - **`register_from`:** without its `bucket`/`db_key` check; with a fresh `created_at`; writing attrs.
   - **The lazy `__init__`:** an eager import restored.
5. **envlib-api:**
   - **The code:**
     - the `licenses` key;
     - the policy read from the mirror;
     - the refused and listed paths;
     - the licence-retire class;
     - the alerts (refused, policy changed);
     - the `license_url` link.
   - **Tests** in the mirror suite, whose fixture gets an open licence by default:
     - a planted non-open new entry is never listed or refreshed;
     - a listed entry re-licensed closed **in the RCG** is retired;
     - three non-open listed entries with a cap of 2 are blocked with the licence message, while a real
       deregistration in the same cycle still retires;
     - `"any"` on a catalogue without a policy lists closed entries;
     - `"any"` on an open-only catalogue refuses them;
     - an unreadable policy lists and retires nothing and alerts;
     - a policy change alerts;
     - a list-valued licence is refused without stopping the cycle;
     - an unknown config value is refused at load;
     - the refresher still imports no cfdb.
   - **Mutants:**
     - the listed pass dropped;
     - a refused listed entry not retired;
     - the licence class merged into removals;
     - `"any"` ignoring the catalogue's policy;
     - an unknown policy read as none;
     - an unreadable policy read as `"any"`.
6. **The release** (yours):
   - envlib 0.2.0 to PyPI;
   - envlib-api re-locked (`uv lock --upgrade-package envlib`), with its envlib floor raised in the same commit;
   - envlib-api 0.8.0, then the image, the tag bump and the redeploy;
   - the standard A/B benchmark for envlib-api.
7. **Set the commons's policy** (yours, with the commons's credentials; I give the command, and it doesn't read
   the secrets file in the session). `set_policy` checks that all 18 entries are open first.
8. **The trackers:**
   - the item moves to Done;
   - an envlib-trust item, "The delisting procedure: channel and response time";
   - an envlib item, "A credential-free object check for `register_from`" (ebooklet + envlib);
   - a note on the ingestion item about the rebuild on envlib 0.1.9: the trust's producers enforce the policy once
     rebuilt on envlib ≥ 0.2.0;
   - the plan record and the review synthesis go into `envlib/plans/`.

## Verification

1. **Hermetic:**
   - the envlib suite and the envlib-api suite pass, with runtimes before and after reported, and any new test over
     1 s named;
   - every mutant fails its named test;
   - `mkdocs build --strict` is clean, and the docs tests pass.
2. **Live, after step 7:**
   - `Catalogue.policy(PUBLIC_RCG_URL)` over the public URL returns `{'licenses': 'open'}`;
   - a `publish` of a scratch `CC-BY-NC-4.0` dataset to the commons, through a credential-free commons URL and a
     member on local moto, is refused with **the policy message**, and nothing is written to the commons;
   - `Catalogue()` still lists 18 entries;
   - the deployed refresher reports 18 listed, nothing refused, and the policy mirrored.

**Not verified:** a planted non-open entry in the live commons. It can't be planted with the new envlib, and planting
one by hand would put a closed entry in public. The mirror tests cover it.

## Review

- **Plan review `envlib-licence-plan-1`:** done, with Sonnet 5.5 (`-1`) and Fable 5.2 (`-1b`, after the first run
  killed itself), on Mike's go. Mike agreed remedies R1–R12 on 2026-11-30.
- **The code review** gets its own ask. Its triggers: a correctness gate is the deliverable, and the same author
  writes the check and the checked.
- **Before any launch:** move `envlib/tests/s3_config.toml` out of the scope for the round's duration (the harness
  item "Git-ignored secrets INSIDE an approved scope…").
