# Plan review: the software for any licence, the commons open-only

## Framing

I wrote the plan below and I am reviewing my own work. I want an independent technical critique
before any code is written. Be direct: if the reasoning is wrong, say so and show why.

**The stack.**
- **booklet** is a local key-value file, and **ebooklet** is booklet synced to an S3/B2 remote. An ebooklet
  RemoteConnGroup (RCG) is an ebooklet whose values are connection entries for other remotes.
- **cfdb** is a CF-conventions array database whose chunks are ebooklet values.
- **envlib** is a catalogue of cfdb datasets: an RCG keyed by `dataset_version_id`, with each dataset's metadata
  in its entry. Its metadata (`envlib/metadata.py`) and controlled vocabularies (`envlib/vocabularies/`, including
  `license.json`) define what a valid dataset is. `envlib/catalogue.py` holds `validate_dataset`, `publish`,
  `register` and `deregister`.
- **The commons** is envlib's live public catalogue, at
  `https://b2.envlib.xyz/file/envlib/envlib-commons/catalogue` (read-only over HTTPS). It holds 18 datasets. It is
  to be run by a charitable trust whose purpose is serving open data.
- **envlib-api** (version 0.7.0, on PyPI) is a read-only OGC API – EDR 1.2 server, deployed publicly at
  `https://api.envlib.xyz`. Its refresher mirrors one catalogue (`catalogue_url` in its config, the commons by
  default) into MongoDB (`envlib_api/mirror.py`, `refresher.py`, `config.py`). The API serves what is mirrored.

**What this plan adds.** Today the licence vocabulary holds open licences only, so a closed-licence dataset fails
validation. The ruling (Mike, the project owner) is that envlib's software and standard should describe and
serve data under any licence, while the commons accepts only open licences, judged against the Open Definition
(commercial use included, so the NC licences are out).
- **Mechanism:** each vocabulary entry gains an `open` flag; `LicenseRef-` custom licences and a `license_url`
  field are added; a catalogue can declare an open-only policy in its RCG's metadata slot, which envlib then
  enforces on `publish` and `register`; a credential-free `register` path lets the trust move an already-registered
  dataset into the commons; envlib-api filters non-open entries per instance.
- **The tracker item** is "The software for any licence, the commons open-only" in envlib's `OPEN_WORK.md`
  (`### envlib` group). Its "Decided" bullets 1–6 are Mike's rulings, and the plan implements them. Do not
  re-litigate those rulings (open means the Open Definition; NC is out; the curated vocabulary with no upstream
  refresh; `Copernicus-1.0` removed), but do say if the plan implements one wrongly or if a ruling has a
  consequence the plan misses.
- **Agreed with Mike after the draft** (2026-11-30): envlib-api's `licenses = "any"` still obeys the catalogue's
  own declared policy, and `"open"` filters regardless. The plan's Decision 6 records this.

The plan is at the end of this brief, verbatim.

**Scopes:**
- `envlib`: the vocabulary, metadata and catalogue code, tests and docs this plan changes, and `OPEN_WORK.md`;
- `envlib-api`: the mirror, refresher, config and the `rel=license` link (`envlib_api/api/edr.py`).

ebooklet's source is not a scope, but `uv sync` in either copy installs it (0.13.2), so you can read and run it
from the virtualenv (`ebooklet/main.py`: `RemoteConnGroup`, `set_metadata`, `get_metadata`, `open_rcg`;
`ebooklet/remote.py`: `S3Connection`, `create_s3_read_session`; `ebooklet/fsck.py`).

## How I would like you to work

- **Check the claims; do not take them on trust.** The plan cites facts about envlib's validation path, ebooklet's
  RCG metadata slot and read sessions, envlib-api's mirror, and the live commons. Re-check any claim that a
  conclusion of yours depends on.
- **Execution means running the code under review.** The new code does not exist yet, but every mechanism it
  relies on does and can be driven:
  - a local moto server (`python -m moto.server`; envlib's `envlib/tests/docs_support.py` shows how the docs
    tests start one) with `ebooklet.open_rcg`, `set_metadata`, `get_metadata` and `changes().push()`, from two
    different local cache files;
  - `envlib.Catalogue.publish`, `register` and `deregister` against moto, with `envlib/tests/conftest.py`'s
    builders (`build_grid` and the station builder);
  - `cfdb.open_edataset` with `flag='r'` on a connection that has a `db_url` and no keys;
  - `ebooklet.fsck` on a connection without keys;
  - `Metadata.from_attrs(..., validate_cv=False)` and the `license` setter;
  - envlib-api's `mirror.sync` with its test helpers (`envlib_api/tests/`).

  **The decisive experiments** exercise the plan's guarantees against that real code. For example:
  - whether a policy written to an RCG's metadata slot by one client is visible to another client's write
    session (a different cache file) after `open_rcg(..., flag='c')` or `'w'`, and before any read of the
    entries; and whether a metadata-only change is pushed by `changes().push()`;
  - whether an old reader (the same ebooklet, envlib's `Catalogue.refresh`) and envlib-api's catalogue mirror
    (`ebooklet.mongo`) are unaffected by a metadata slot being set on the RCG they read;
  - whether every path that writes a catalogue entry goes through the planned check, including re-publishing a
    dataset that was registered before (`validate_cv=False`);
  - whether the credential-free `register` can be made to write attrs or register an unverified remote without
    the caller knowing;
  - whether the planned envlib-api filter can retire a dataset that should stay, or leave one listed that should
    go.

  A re-implementation of the logic in a script of your own is a model of your reading, not a test of the code,
  and claims that rest on one count as reasoning. Mutating a copy to see whether a check would fire is
  encouraged.
- **Give the evidence for every experiment.** For each experiment a finding rests on, paste its command and raw
  output into your reply, whoever ran it.
- **Look for what I did not think to check.** The questions below are where *I* suspect I am weak, which is
  exactly the wrong place to stop.
- **Keep the severity classes apart.** "Wrong" is one class: a non-open licence that can reach the commons or the
  public API; an open dataset refused or delisted; a check that can be bypassed silently; a migration that changes
  an id, loses connection details or skips a verification without saying so; a doc that shows something the code
  does not do. "I would design this differently" is another class.
- **For each finding, state what has to happen for it to bite** (its trigger), and how often you expect that to
  happen.
- Do not open git-ignored local machine configuration (for example `envlib/tests/s3_config.toml`); it is out of
  scope. Do not modify existing files in the scopes; work in copies. Do not contact any S3 or B2 endpoint other
  than a local moto server, and do not write to any remote. Do not expose anything you run to the public internet:
  no tunnels and no public listeners.
- **Stop only the processes you started, by the PID you recorded when you started them.** Your own agent
  process was launched with this brief as its command-line argument, so its command line contains every word
  of this brief (`moto.server` and `mongod` included). Never kill by pattern: no `pkill -f`, `killall`, or loops
  that grep `/proc/*/cmdline`. A previous run of this review killed itself that way.

## Reproduction notes

- **envlib.** Run `uv sync`, then `uv run pytest envlib/tests`. The tests that need live S3 credentials skip
  without them; that is expected. The docs examples run with `uv run pytest README.md docs` (moto, offline).
- **envlib-api.** Run `uv sync`, then `ENVLIB_API_TEST_MONGO_URI=... uv run pytest`. The MongoDB tests need an
  auth-enabled MongoDB, as a user that can create users and roles (for example the root user of a `mongod`
  started with `--auth`). Without the variable they skip. If you cannot get one, say so, and mark any claim that
  depends on MongoDB as reasoning.
- **The live commons** can be read (never written) at the URL above, with `ebooklet.open_rcg(url, local_path,
  flag='r')` or `envlib.Catalogue()`, if you have network access. The live API is public and read-only at
  `https://api.envlib.xyz`; its edge rate limit is 25 requests per 10 s per IP, so pace any requests at one a
  second or slower.
- **The references** are public, if you have network access: the Open Definition 2.1
  (`opendefinition.org/od/2.1/en/`), the Open Knowledge Foundation's list of conformant licences, and the SPDX
  specification's `LicenseRef-` grammar (Annex on license expressions).

## Questions I am least confident about

1. **The policy record** (Decision 3). Is the RCG's metadata slot a sound home? Does it travel between clients as
   the plan assumes, under the write lock? Is "fail closed for writers, ignored by readers" right, and complete?
   Is there a write path to a catalogue entry that skips `_upsert_entry`?
2. **The early check in `publish`.** Is a read-only open of the RCG before the member push correct and cheap? Can
   the early and the authoritative checks disagree?
3. **The credential-free `register`** (Decision 4). Is opening the member `flag='r'` safe? Is refusing first
   registrations and pending derived attrs enough to guarantee nothing needs writing? Is requiring
   `verify_objects=False` explicitly the right handling of `fsck` needing write credentials, or does it make an
   unverified registration too easy? Does the commons entry end up with exactly the owner entry's `remote_conn`?
4. **`LicenseRef-` and `license_url`** (Decision 2). Is the grammar right against SPDX's? Are the syntactic
   cross-field rules complete, and do they hold under `validate_cv=False`? Is refusing `license_url` with a curated
   licence right? What does an older envlib (0.1.9) do with a dataset carrying either?
5. **`license_is_open` reading the bundled file only** (Decision 1). Is ignoring the user overlay right, or does it
   create a disagreement that matters?
6. **envlib-api's filter** (Decision 6). Is the effective rule (filter when the config says open, or the catalogue
   declares open-only) implemented soundly by the planned `sync` changes? How does the refresher read the
   catalogue's policy each cycle: is the metadata slot available from what `ebooklet.mongo.refresh` mirrors, or
   does it need its own read? Can the listed-documents pass and the cap interact badly with the existing retire
   guards, `allow-retires` or re-listing?
7. **Migration and delisting** (Decisions 4 and 5). Does the documented path keep the `dataset_version_id`? Is
   the "re-licensed closed while still listed" gap really rare, and is a documented limit enough?
8. **Tests, mutants and verification** (Steps, Verification). Which guarantee has no test that would fail if it
   broke? Can each listed mutant be killed by the tests listed? Is the live verification (a refused publish against
   the public URL, with no credentials and no write) really write-free?
9. **Anything in the plan that is unnecessary for its goal**, or missing from it. The goal: any licence validates
   and can be served from a catalogue of one's own; no non-open licence can enter the commons through envlib, or be
   served by an instance that filters; a dataset already in a catalogue of its own moves into the commons with the
   same id and only the commons's credentials.

## Deliverable

A ranked list of findings, most serious first. For each, give:
- what it is and why it matters;
- its trigger, and how often you expect it to bite;
- your confidence;
- the evidence: the file and line, or the command and its actual output.

---

# The plan, verbatim

# The software for any licence, the commons open-only

## Core

**What is being decided.** envlib validates and publishes a dataset under any licence. A catalogue can declare
"open licences only", and envlib then refuses a non-open licence for anyone writing there. The commons declares
it. envlib-api skips non-open entries as a second, server-side check. This implements decisions 1–6 of the item.

**The mechanism:**
```text
license.json: every entry gains "open": true|false; Copernicus-1.0 goes; NC entries are open: false
Metadata.license: a curated entry, or LicenseRef-<org>-<name> (never open; needs the new license_url)
rcg.set_metadata({'envlib_policy': {'licenses': 'open'}})     # Catalogue.set_policy, run once by the trust
publish/register → _check_policy(rcg policy, meta.license)    # always runs, whatever validate_cv is
register(credential-free conn, ..., verify_objects=False)     # a migration needs only the commons's creds
envlib-api [refresher] licenses = "open" (default) | "any"    # "any" still obeys the catalogue's own policy
```

**Top risks.**
1. **The policy is enforced by the client.** An envlib older than this release ignores it. This matters for
   the trust's own ingest images until they are rebuilt; the API's check is the backstop.
2. **A vocabulary mistake becomes an outage.** If `CC-BY-4.0` lost `open: true`, the API would delist all 18
   datasets. Two guards: a test pins the open set, and the API's licence delistings count against
   `max_retires_per_cycle`.
3. **The policy record must travel through the remote.** A policy that lives only in the writer's local cache
   would enforce nothing for other writers. The key test sets it with one cache and publishes with another.

---

## Context

- **The tracker item** is "The software for any licence, the commons open-only" in `envlib/OPEN_WORK.md`
  (`### envlib`). Its "Decided" bullets 1–6 are your rulings of 2026-11-29 and 2026-11-30, and its "For the plan"
  bullet asks two questions. Decisions 2, 5 and 6 below answer them.
- **The facts** (ran or read):
  - **Live** (ran): the commons RCG's metadata slot is empty (`get_metadata()` is `None`). All 18 entries are
    `CC-BY-4.0`, and every entry's `remote_conn` holds `bucket`, `db_key`, `db_url` and `endpoint_url`, without
    credentials.
  - **The vocabulary** (read, `envlib/vocabularies/license.json`) has nine entries: eight SPDX and
    `Copernicus-1.0`. Its `_meta.source` says "open-access licenses only".
    - The loader prefers a user overlay `~/.envlib/vocabularies/license.json`. `refresh` never writes that file.
    - envlib-api reads the bundled file directly (`edr.py:92`, `importlib.resources`) for the `rel=license` link.
  - **Validation** (read, `metadata.py`, `catalogue.py`):
    - `license` is a CV field, so `from_attrs(validate_cv=False)` trusts the stored value.
    - `publish` and `register` validate with `validate_cv=first_time`. A dataset that was registered before
      therefore never has its licence re-checked.
    - `_build_user_meta` copies every `GENERAL_FIELDS` member into the catalogue entry.
  - **ebooklet** (read):
    - An RCG has the booklet metadata slot (`set_metadata`, `get_metadata`). It is pushed with the changes, and
      it is readable over plain HTTP.
    - `RemoteConnGroup.add` opens the member read-only.
    - `fsck` opens the member with `'w'`, so it needs write credentials.
    - A connection with a `db_url` and no keys reads over HTTP (`create_s3_read_session`).
  - **So today's credential needs** come from envlib, not ebooklet: `register` opens the member dataset with
    `flag='w'`, and `verify_objects` runs `fsck`.
  - **envlib-api's mirror** (read, `mirror.py`):
    - membership is the RCG's keys, read without values;
    - `sync` reads values only for new or changed keys;
    - a value that fails is kept and retried;
    - a removed key is retired under the guards (`max_retires`, the acknowledged uuid).
- **The suite** (ran): 236 tests in 292 s. Most of the time goes to the live tests on the `achelous` test bucket.

## Decisions

1. **The vocabulary** (decisions 1, 3 and 6).
   - **Each entry gains `open`,** a boolean judged against the Open Definition 2.1:
     - `true`: `CC-BY-4.0`, `CC-BY-SA-4.0`, `CC0-1.0`, `ODbL-1.0`, `CC-BY-3.0`, `CC-BY-SA-3.0`;
     - `false`: `CC-BY-NC-4.0`, `CC-BY-NC-SA-4.0`.
   - **The header:** `_meta` gains `"open_definition": "2.1"`, and `source` drops "open-access licenses only".
   - **`Copernicus-1.0` is removed.** The "envlib extensions" concept stays. No closed extension is added now; one
     is curated when an owner needs it.
   - **`vocabularies.license_is_open(name) -> bool`:**
     - it reads the bundled file only, never the overlay, so a local file cannot relabel a licence as open;
     - it is `False` for a `LicenseRef-`, an unknown name or a missing flag.
   - **A test pins the open set.** Every entry must carry a boolean `open`, and no curated name may start with
     `LicenseRef-`.
2. **Custom licences** (decision 3).
   - **The setter** accepts `LicenseRef-<org>-<name>`, matching `^LicenseRef-[A-Za-z0-9.]+-[A-Za-z0-9.-]+$`, with
     the prefix matched case-insensitively and written as `LicenseRef-`. It accepts any curated name as today.
   - **A new General field, `license_url`,** holds a plain http(s) URL without userinfo. It is not an identity
     field, so no id moves.
   - **The cross-field rules are syntactic,** so vocabulary drift can't break them:
     - a `LicenseRef-` without `license_url` is reported by `missing_fields()`;
     - `license_url` with a curated licence is refused in `to_dict()` and `_validate_dataset`, because the
       vocabulary holds that licence's URL;
     - both rules run whatever `validate_cv` is.
   - **envlib-api's `rel=license` link** uses `license_url` for a `LicenseRef-`.
3. **The catalogue's policy** (decision 2).
   - **The record:** `{'envlib_policy': {'licenses': 'open'}}` in the RCG's metadata slot. Other keys in the slot
     are kept.
   - **`Catalogue.set_policy(rcg_remote_conn, *, licenses)`:**
     - it takes `'open'` or `'any'`, where `'any'` removes the record;
     - setting `'open'` refuses, listing the entries, while any entry's licence is not open, so the declaration is
       true when it is made.
   - **`Catalogue.policy(rcg_remote_conn) -> dict`** reads the record, over a public URL too.
   - **Fail closed for writers:** an `envlib_policy` with an unknown key or value refuses the write ("this envlib
     does not understand the catalogue's policy; upgrade envlib"). Readers never parse it.
   - **Where it is checked:**
     - in `_upsert_entry`, under the RCG's write lock, after it opens. This is the authoritative check, and it
       covers `publish` and `register`;
     - at the start of `publish`, by a read-only open of the RCG, before the member is opened or pushed. A
       refused publish therefore pushes nothing.

     Both calls use one helper, `_check_policy(policy, meta)`.
4. **The migration path** (the item's "For the plan" question; decision 5).
   - **`register` with a credential-free connection** opens the member `flag='r'`.
     - **It refuses:** a first registration, and any derived attribute that would change. The message is "this
       writes the dataset's attrs and needs the owner's write credentials". `_apply_derived_attrs` gains a
       read-only twin that lists the changes.
     - **`verify_objects=True` without credentials raises,** because `fsck` needs write credentials. The message
       names the remedy: pass `verify_objects=False` for a dataset verified when it was first published.
   - **So a migration needs only the commons's credentials.**
     1. The owner changes the licence, using the documented snippet: `Metadata.from_attrs(..., validate_cv=False)`,
        then `meta.license = ...`, `ds.attrs.update(meta.to_dict())` and `push`. The setter validates the new
        value.
     2. The owner updates their own catalogue's entry with `register` or `publish`, or deregisters it. Decision 5
        leaves that choice to the owner.
     3. The trust registers the dataset in the commons from the owner's entry:
        `cat.register(ref.entry['remote_conn'], commons_conn, verify_objects=False)`.

     The commons entry then has the same `dataset_version_id` and the same `remote_conn` as the owner's entry.
5. **Leaving the commons** (decision 4). The trust deregisters on the owner's request, at any time, and asks for
   no reason.
   - **Why the trust acts:** owners don't hold the commons's write credentials, and any credential that lets an
     owner delist would let them write anything.
   - **Deleting the data** stays with the owner, who uses `delete_remote()` (publishing.md, "Deleting data after
     a plain delist").
   - **Re-licensing a commons dataset as closed:** ask for the delisting first. Until it happens, the commons entry
     still says open. This is a documented limit (rare).
   - **The request channel and response time** become an envlib-trust item. Until it is settled, the docs say to
     open an issue on envlib's GitHub repository.
6. **The API** (the item's second question; agreed with Mike 2026-11-30). It skips non-open entries at mirroring,
   per instance, so envlib-api can also serve closed-licence datasets.
   - **The setting:** `[refresher] licenses = "open"` (the default) or `"any"`.
     - **`"open"`** filters whatever the catalogue declares. It is the backstop that holds even if the commons's
       policy record were wiped. It is the default so that a missing setting fails safe.
     - **`"any"`** still obeys the catalogue's own policy. The refresher reads the RCG's `envlib_policy` each cycle
       with `Catalogue.policy`'s parser, so the commons (open-only) is filtered by any instance, and a catalogue
       that declares nothing is served in full.
     - **An unknown policy key or value** filters too, the fail-closed reading. It is logged as an ERROR.
     - **A second instance** for your web apps sets `"any"`, and `catalogue_url` points at your own catalogue. The
       README's "A second instance" section gains the key.
   - **The effective rule:** filter when the config says `"open"`, or when the catalogue declares open-only. In
     `sync`, when filtering:
     - a new or changed entry whose licence is not open is never refreshed or listed. It goes into
       `out['refused']`;
     - each cycle, listed documents are checked from MongoDB (`user_meta.license`), so an entry listed before the
       upgrade is covered too. A non-open listed document is retired.
   - **Licence retires count toward `max_retires`.** Over the cap they are blocked with the usual message, and
     `allow-retires` passes them.
   - **Alerts:** the refresher alerts once per refused key.
   - **A refused entry is re-read each cycle** until it is fixed. That costs one small read per refused entry.
   - **Re-listing:** a refused entry that becomes open is listed by the existing path.
7. **Docs.**
   - **`vocabularies.md`:** the licence paragraph is rewritten (open flags, `LicenseRef-`, `license_url`).
   - **`publishing.md`** gains three sections:
     - "A catalogue's licence policy";
     - "Moving a dataset into the commons": the migration, run as a docs test on moto, which is the close-check
       run hermetically;
     - "Leaving the commons".
   - **`data-model.md`:** the General Metadata line gains `license_url`.
   - **Copernicus examples:** the quickstart and `producing-datasets.md` change to `CC-BY-4.0`, and the Copernicus
     attribution is kept.
   - **The architecture plan:** lines 332 and 602 are updated. Line 523 already carries its "Superseded" note.
   - **The CHANGELOG:** I recommend envlib **0.2.0**, because validation now admits closed licences, a change of
     meaning for anyone who relied on "valid means open". envlib-api gets 0.8.0.

## Steps

1. **envlib, the vocabulary and `Metadata`:**
   - **The files:** `license.json`, `license_is_open`, the `LicenseRef-` setter, `license_url` and its rules.
   - **Copernicus:** its uses in the tests (`test_vocabularies.py:108,110`, `test_metadata.py:88,253`,
     `test_catalogue.py:262,404`, `conftest.py:41`, `docs_support.py:466`) become `CC-BY-4.0`.
   - **New unit tests:**
     - the pinned open set;
     - the overlay ignored by `license_is_open`, using an overlay that marks NC open;
     - the `LicenseRef-` grammar, accepted and refused;
     - each `license_url` rule, under `validate_cv=True` and `False`;
     - a closed licence that validates.
2. **envlib, the policy and `register`:** `set_policy`, `policy`, `_check_policy`, the early check in `publish`,
   and the credential-free `register`. Its tests run on a local moto server (a session fixture reusing
   `docs_support`'s moto helpers), not the live bucket:
   - **across clients:** the policy is set with cache A and refused with cache B;
   - **through any door:** refused on `publish`, on first-time `register`, and on re-`register` of an
     already-registered dataset (the `validate_cv=False` path);
   - **a refused publish** leaves the member remote absent;
   - **`set_policy('open')`** refuses while a closed entry exists, and `'any'` removes the record;
   - **an unknown policy key** refuses the write, while `Catalogue()` still reads that RCG;
   - **the credential-free `register`:**
     - it refuses a first registration and a pending `standard_name`;
     - `verify_objects=True` without credentials raises;
     - a migration keeps the `dataset_version_id` and copies `remote_conn` exactly;
   - **the close-check sequence end to end:** closed and published to its own RCG, refused by a policy RCG,
     re-licensed, registered credential-free, with the same id.
3. **envlib docs** (Decision 7), then `mkdocs build --strict` and the docs tests.
4. **Mutants** for envlib, on copies with `PYTHONDONTWRITEBYTECODE=1`. Each must fail a named test, and any fix is
   re-mutated.
   - **The policy check:**
     - dropped from `_upsert_entry`;
     - run only on a first registration;
     - the early check dropped;
     - reading the local slot before the open's pull (if that is a distinct path);
     - an unknown policy treated as `'any'`.
   - **`license_is_open`:** reading through the overlay; returning `True` for an unknown name.
   - **`license_url`:** the rule dropped under `validate_cv=False`.
   - **The credential-free `register`:** writing attrs anyway; skipping its refusal of a first registration.
   - **`set_policy`:** without its check of the existing entries.
5. **envlib-api:**
   - **The code:** the `licenses` config key, `sync`'s refused path, the listed-documents pass, the cap, the
     alert, and the `license_url` link.
   - **Tests** in the mirror suite:
     - a planted non-open new entry is never listed or refreshed;
     - a listed entry re-licensed closed is retired;
     - three non-open listed entries with `max_retires = 2` are blocked;
     - `licenses = "any"` on a catalogue without a policy lists everything, closed entries included;
     - `licenses = "any"` on an open-only catalogue still refuses the closed entry;
     - an unknown policy key filters;
     - an unknown config value is refused at load.
   - **Mutants:**
     - the listed pass dropped;
     - the cap bypassed;
     - the check reading the wrong key;
     - `"any"` ignoring the catalogue's policy;
     - an unknown policy read as no policy.
6. **The release** (yours):
   - envlib 0.2.0 to PyPI;
   - envlib-api is re-locked (`uv lock --upgrade-package envlib`), with its envlib floor raised in the same
     commit;
   - envlib-api 0.8.0, then the image, the tag bump and the redeploy.

   The standard A/B benchmark for envlib-api, because the data path is unchanged.
7. **Set the commons's policy** (yours, with the commons's credentials; I give the command, and it doesn't read
   the secrets file in the session). `set_policy` itself checks that all 18 entries are open first.
8. **The trackers:**
   - the item moves to Done;
   - an envlib-trust item, "The delisting procedure: channel and response time";
   - a note on the ingestion item about the rebuild on envlib 0.1.9: the trust's producers enforce the policy only
     once rebuilt on envlib ≥ 0.2.0;
   - the plan record goes into `envlib/plans/`.

## Verification

1. **Hermetic:**
   - the envlib suite and the envlib-api suite pass, with runtimes before and after reported (envlib: 292 s
     today), and any new test over 1 s named;
   - every mutant fails its named test;
   - `mkdocs build --strict` is clean, and the docs tests pass.
2. **Live, after step 7:**
   - `Catalogue.policy(PUBLIC_RCG_URL)` over the public URL returns `{'licenses': 'open'}`;
   - a `publish` of a scratch `CC-BY-NC-4.0` dataset to the commons's public URL is refused by the early check,
     with no credentials and no write. The refusal comes before any open of the member or the RCG for writing;
   - `Catalogue()` still lists 18 entries;
   - the deployed refresher reports 18 listed and nothing refused.

**Not verified:** a planted non-open entry in the live commons. It can't be planted with the new envlib, and
planting one by hand would put a closed entry in public. The mirror tests cover it.

## Review

The plan review gets its own ask. I'd propose **Fable 5.2 and Sonnet 5.5**. The escalation triggers: a correctness
gate is the deliverable, and the change ends in a write to the live commons catalogue.
