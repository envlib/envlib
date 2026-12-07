# Publishing & Registration

## publish() — the primary flow

`publish()` takes a validated local cfdb file, pushes it to *your* S3 storage, and writes the catalogue entry:

<!-- invisible-code-block: python
from envlib.tests.docs_support import make_era5_temp, s3_conns
make_era5_temp('era5_temp_v1.cfdb')
data_conn, rcg_conn = s3_conns('datasets/era5_temp_v1.cfdb')
-->

```python
import envlib

cat = envlib.Catalogue(remotes=[rcg_conn])
cat.publish('era5_temp_v1.cfdb', data_conn, rcg_conn)
```

Internally, in order: validate → write the derived attributes into the file (`envlib_dataset_id`, `envlib_dataset_version_id`, and the auto-populated `standard_name`) → push the cfdb data → verify the pushed objects → write the catalogue entry → push the catalogue. The data goes up **before** the entry, so the catalogue never references incomplete data.

- `data_conn` is where the dataset lives (an `ebooklet.S3Connection` with your credentials). Set its `db_url` to the dataset's public HTTPS location if you host it publicly — that URL rides into the entry as `data_url` so consumers can open the dataset credential-free. It must be a *plain* public URL: no `user:pass@`, no query string (presigned URLs are rejected — their signatures must never land in a catalogue).
- `rcg_conn` is the catalogue's own S3 location. A catalogue that doesn't exist yet is created on first publish.
- `group_bytes` sets the S3 object layout: chunks are packed, in the order they were written, into group objects of up to that many bytes (default 32 MiB, the setting for most datasets, including ones that grow by appending); `group_bytes=None` stores one object per chunk (e.g. small frozen datasets). Continuously updated station datasets are grouped too, with small groups (a power of two at most half of one time block across all stations; `envlib_ingest_base.tsortho.group_bytes_for` computes it) and a file written block by block, so each update re-uploads only the current block's groups. Omitted, an existing remote keeps its layout and the `group_bytes` it records from its last push (see [cfdb's S3 guide](https://mullenkamp.github.io/cfdb/guide/s3-remote/)). The mode itself (grouped or one object per chunk) is set when a dataset is first published: asking an existing remote for the other mode is ignored with a warning, so changing it takes `deregister(..., delete_data=True)` and a fresh publish.
- **Datasets published by envlib <= 0.1.7 with `num_groups`** (hash-grouped) cannot be opened by envlib 0.1.8 / ebooklet 0.11, not even to read: they raise `UnsupportedFormatError`. To move one, open it `'w'` with ebooklet < 0.11 and `load_items()` so the local file holds every value, `delete_remote()`, then `publish()` the local file again.

**Failure handling & object verification**: if publish dies between the data push and the catalogue write, just run it again — the data push is idempotent and the entry write is an upsert. A *partial* push failure (some objects could not be transferred) raises a `RuntimeError` naming the failed keys rather than claiming success; the pending changes are retained, so fixing the cause and re-running completes it. Re-run promptly: the groups that did upload are already committed, so until the re-run, readers of the dataset see the new data with gaps (missing labels or values). If the local file changed meanwhile (a validation gate of your own, for example), re-validate first.

By default (`verify_objects=True`), publish also **verifies the pushed remote before writing the catalogue entry** — it fscks the member store and raises `PublishIntegrityError` if the committed index references objects that aren't actually there (a *silent over-claim*: e.g. a storage layer that reported success for an upload that never durably landed). This keeps a broken dataset from ever being advertised. Unlike a partial-push `RuntimeError`, this is **not** healed by a plain re-run (the push changelog is a timestamp diff, empty once the bad generation is committed) — recover by retracting (`deregister(..., delete_data=True)`) and doing a full republish. Because the check **lists** the member store, the member credentials must allow **LIST** (`ListBucket` on S3, `listFiles` on B2) alongside PUT/GET/HEAD/DELETE — a write-only key fails loud here. Pass `verify_objects=False` to skip it. (A reader that opens a still-inconsistent remote gets `RemoteIntegrityError`; the verify is what stops most of those from being published in the first place.)

**Updating a dataset** is the same call: append new time steps to your local file, `publish()` again. The catalogue entry's extents refresh; `modified_at` bumps *only if something actually changed* (a byte-identical re-publish is a no-op and leaves `modified_at` alone, so it stays a meaningful recency signal). `created_at` is set once, at first registration, forever.

**Moving a dataset to another remote** (another bucket, key or endpoint) needs `repoint=True`. A catalogue that already lists the dataset's `dataset_version_id` at a different remote refuses `publish`, `register` and `register_from` otherwise: two producers that happen to share an identity would flip the entry between two datasets. The check runs before anything is pushed, and again under the catalogue's lock. "The same remote" means the same endpoint (compared without case, a default port or a trailing slash), bucket and `db_key`; a changed `db_url` alone is not a move. With `repoint=True` the entry moves and a warning names the old remote, which stays where it was for its owner to retract.

**Watching a large push**: the upload narrates itself on the `ebooklet.push` logger — per-group records with cumulative rate and ETA, plus exact upfront totals. Opt in before calling `publish()`:

```python
import logging
logging.basicConfig()
logging.getLogger('ebooklet.push').setLevel(logging.INFO)
```

## register() — data pushed outside envlib

If a pipeline already manages the S3 side (or you're cataloguing data that is already on S3), `register()` does everything publish does *except* the data push:

```python
cat.register(data_conn, rcg_conn)
```

`data_conn` must carry write credentials: first registration writes the self-identification attributes (and any derived `standard_name`) into the remote dataset — a small metadata-only push.

## Concurrent producers

Multiple producers registering into one shared catalogue is safe: the catalogue holds an exclusive lock from open through push, so a second writer blocks (up to ~5 minutes) and then lands its entry on top of the refreshed index.

!!! danger "Never force the lock on a shared catalogue"
    `force_lock=True` bypasses that serialization and **will destroy the other writer's entries**. Use it only when you are certain the competing lock is dead (a crashed process), never against a live shared catalogue.

## Deregistration

Two alternatives: call one or the other, not both (once delisted, the entry is gone, so a retract after it
raises `ValidationError`).

<!-- invisible-code-block: python
dataset_version_id = envlib.validate_dataset('era5_temp_v1.cfdb')['dataset_version_id']
-->

```python
# EITHER delist: remove the catalogue entry, keep the data
cat.deregister(dataset_version_id, rcg_conn)
```

<!-- invisible-code-block: python
cat.register(data_conn, rcg_conn)
-->

```python
# OR retract: remove the entry AND delete the dataset's objects
cat.deregister(dataset_version_id, rcg_conn,
               delete_data=True,
               access_key_id='...', access_key='...')
```

**Delist** (the default) removes only the catalogue entry — the hosted data stays up for existing consumers; the dataset just stops being discoverable. This is also step one of fixing a typo'd identity field: deregister, fix the file's attributes, re-register (a new id).

**Retract** (`delete_data=True`) is for data known to be wrong: it also deletes the hosted cfdb file, using the owner credentials you inject. Before deleting anything, envlib verifies that **no other catalogue entry references the same storage target** — if one does (say you re-published a corrected version to the same S3 path), the call refuses rather than destroy the other entry's data.

The deletion runs under the **dataset's own write lock**, so a producer in the middle of a write session is never deleted under. The dataset lock is taken before the catalogue's, so other producers are not held up while a retraction waits. It waits up to `lock_timeout` seconds (default `envlib.catalogue.DEREGISTER_LOCK_TIMEOUT`, 120); then nothing is deleted, and the refusal names each lock ticket in the way with its age. If one belongs to a producer that crashed, break it with the dataset's connection and write keys, `S3Connection(...).open('w').break_other_locks(timestamp=...)` (the refusal gives the cutoff), then retry.

!!! warning "Stop the dataset's producers before retracting"
    The lock covers one write session, not a whole producer run. A scheduled update that merges in one session and publishes in a second can let a retraction in between; its publish then finds the remote gone and recreates the dataset from its working cache, which may hold only part of the data, under the same id. Scale the producer's schedule to zero first, retract, then remove or re-point the producer.

### Deleting data after a plain delist

Once an entry is delisted, envlib no longer tracks the dataset — so removing the hosted data later happens one of two ways:

1. **Re-register, then retract** *(recommended)*: `cat.register(...)` the still-live remote back into the catalogue, then `deregister(..., delete_data=True)`. The shared-target safety check stays in force.
2. **Direct storage deletion**: open the remote with your own credentials and call ebooklet's `delete_remote()` (or delete the objects at the bucket level). envlib is not involved and no safety check applies.

There is no tombstone: after retraction the id simply resolves to nothing. If you've published DOIs pointing at a dataset, prefer delisting over retraction.

## A catalogue's licence policy

envlib describes and publishes data under any licence: an open one from the [licence vocabulary](vocabularies.md#the-vocabularies), a closed one such as `CC-BY-NC-4.0`, or a custom `LicenseRef-<name>` with a `license_url`. A catalogue can declare that it accepts **open licences only**, judged against the [Open Definition](https://opendefinition.org/od/2.1/en/) (commercial use included). envlib (from 0.2.0) then refuses any other licence there, whoever writes. The public envlib commons declares it.

```python
>>> cat.set_policy(rcg_conn, licenses='open')
{'licenses': 'open'}
>>> cat.policy(rcg_conn)
{'licenses': 'open'}
```

The check runs on every `publish`, `register` and `register_from`, whether or not the dataset was registered before. A `publish` refused by the policy pushes nothing, unless the policy was declared while it ran: then the data reaches your storage, but no entry is written. `licenses='any'` removes the declaration.

- **Setting `'open'` is refused while any entry's licence is not open,** so the declaration is true when it is made.
- **The record lives in the catalogue's metadata.** A catalogue that is replaced or recreated loses it, so run `set_policy` again after either. `set_policy` and `policy` read the catalogue's own record, never your client's cached copy, so this works from any client.
- **A write refuses while your client's cached catalogue holds unpushed changes from an earlier call** (a push that failed, say), because the next push would send them unchecked. Retry that call, or discard them as the message says.
- **An envlib that doesn't understand a catalogue's policy refuses to write there,** and asks you to upgrade. Reading is never affected.
- **envlib older than 0.2.0 ignores the policy,** and drops `license_url` when it re-publishes a dataset, so upgrade before using a custom licence. The [envlib API](https://api.envlib.xyz) checks licences as well, so a non-open entry is not served from the commons either way.

## Moving a dataset into the commons

`license` is not an identity field, so a dataset keeps its `dataset_version_id` when its licence changes. A dataset published under a closed licence in a catalogue of its own can therefore join the commons later, as the same dataset. Here an owner's dataset is under a custom licence in their own catalogue:

<!-- invisible-code-block: python
from envlib.tests.docs_support import make_era5_temp, public_url, s3_conns
make_era5_temp('era5_temp_v2.cfdb', version='2', license='LicenseRef-acme-terms', license_url='https://acme.example/terms')
acme_conn, own_conn = s3_conns('datasets/era5_temp_v2.cfdb', rcg_key='acme/catalogue.rcg')
own_url = public_url('acme/catalogue.rcg')
-->

```python
owner = envlib.Catalogue(remotes=[own_conn])
dataset_version_id = owner.publish('era5_temp_v2.cfdb', acme_conn, own_conn)['dataset_version_id']
```

The commons reads the owner's catalogue by its public URL (`own_url`), with no credentials of the owner's, and refuses it:

```python
>>> cat.register_from(own_url, dataset_version_id, rcg_conn)  # doctest: +ELLIPSIS
Traceback (most recent call last):
...
envlib.metadata.ValidationError: refused by the catalogue: this catalogue accepts open licences only ...
```

The owner changes the licence with `envlib.set_license`, pushes, and re-registers in their own catalogue. `set_license` also removes the old `license_url`, which `ds.attrs.update(meta.to_dict())` would leave behind. Then the commons registers the dataset from the owner's catalogue entry:

```python
import cfdb

with cfdb.open_edataset(acme_conn, 'era5_temp_v2.cfdb', flag='w') as ds:
    envlib.set_license(ds, 'CC-BY-4.0')
    ds.push()
owner.register(acme_conn, own_conn)
cat.register_from(own_url, dataset_version_id, rcg_conn)
```

```python
>>> [ref.dataset_version_id for ref in cat.datasets] == [dataset_version_id]
True
```

- **Only the commons's credentials are needed** for `register_from`. It reads the source catalogue and the dataset read-only, through the entry's `db_url`, which the entry must therefore have (with its `bucket` and `db_key`, which a later delete or re-point uses).
- **It copies the source entry's connection and `created_at`,** so the new entry points at the same data and the dataset's versions keep their order. A `created_at` that isn't a past ISO time is refused. If the commons already holds the entry, its own `created_at` stands.
- **It trusts the copied connection:** it reads only `db_url`, so `bucket`, `db_key` and `endpoint_url` are copied as the source entry states them. Register from catalogues you trust.
- **It refuses a dataset whose attributes still need writing** (one never registered, or one with a `standard_name` to fill in). Only the owner can write those, with `register`.
- **It does not re-verify the hosted objects:** that takes the owner's credentials. It relies on the source entry, which `publish` and `register` write only after verifying the remote (`verify_objects=True`, the default).
- **Afterwards the owner decides** whether the dataset stays in their own catalogue. Deregister it there only after `register_from`, which reads that entry.

## Leaving the commons

An owner can take a dataset out of the commons at any time, for any reason: a licence released by mistake, for example. The trust that runs the commons holds its write credentials, so it deregisters the entry on the owner's request. For now, ask by opening an issue on [envlib's GitHub repository](https://github.com/envlib/envlib/issues). Deleting the hosted data stays with the owner, through [direct storage deletion](#deleting-data-after-a-plain-delist).

To re-license a commons dataset under a closed licence, ask for the delisting **first**. Until it is delisted, the commons entry still shows the open licence it was registered under.
