"""Re-pointing an entry, and retracting a dataset under its write lock, on a local moto server.

Plan "four small lock and catalogue fixes", Step 2 (round lock-fixes-plan-1):
- a write that would move an existing entry to another remote, (endpoint_url, bucket, db_key) with the
  endpoint normalised, is refused unless the caller passes ``repoint=True``: in ``publish``, ``register`` and
  ``register_from``, before anything is written and again under the catalogue lock;
- ``deregister(delete_data=True)`` deletes the data under the dataset's own write lock, taken before the
  catalogue lock, so a live writer is never deleted under and other publishers are never stalled.

Lock settle sleeps are patched out and lock ids are sequential: moto stamps whole seconds, so two tickets can
share a second, and the id then breaks the tie. Sequential ids make the earlier contender win it, as the real
1 s settle would. (test_licence_policy.py's 0.01 s settle with random ids let a later contender win half the
ties, which made a "refuses while held" test pass or fail at random.)
"""

import itertools
import threading
import time
import types
import uuid
import warnings

import boto3
import cfdb
import ebooklet
import pytest
import s3func.locking
import s3func.s3
import urllib3

from envlib import Catalogue, ValidationError
from envlib import catalogue as cat_mod
from envlib.tests import docs_support
from envlib.tests.conftest import build_grid

pytestmark = [
    pytest.mark.filterwarnings('ignore:db_url uses plain http'),
    pytest.mark.filterwarnings('ignore:RCG source not readable yet'),
]

REPOINT = 'refusing to re-point'


@pytest.fixture(autouse=True)
def _deterministic_locks(monkeypatch):
    monkeypatch.setattr(s3func.locking, 'sleep', lambda s: None)
    ids = itertools.count(1)
    monkeypatch.setattr(
        s3func.locking,
        'uuid',
        types.SimpleNamespace(uuid4=lambda: types.SimpleNamespace(hex=f'{next(ids):013x}' + '0' * 19)),
    )


@pytest.fixture(scope='module')
def moto_url():
    docs_support._ensure_moto()
    return docs_support.STATE.moto_url


@pytest.fixture()
def s3(moto_url):
    """Fresh public-read buckets on one moto server: `s3.conn(key, ...)` has write keys."""
    client = boto3.client(
        's3', endpoint_url=moto_url, aws_access_key_id='test', aws_secret_access_key='test', region_name='us-east-1'
    )

    def new_bucket():
        name = f'repoint-{uuid.uuid4().hex[:12]}'
        client.create_bucket(Bucket=name)
        client.put_bucket_policy(
            Bucket=name,
            Policy=docs_support._PUBLIC_READ.replace('arn:aws:s3:::my-bucket/*', f'arn:aws:s3:::{name}/*'),
        )
        return name

    main = new_bucket()

    class _S3:
        bucket = main
        endpoint = moto_url

        def new_bucket(self):
            return new_bucket()

        def conn(self, key, *, bucket=None, endpoint=None, db_url=None):
            bucket = bucket or main
            endpoint = endpoint or moto_url
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                return ebooklet.S3Connection(
                    access_key_id='test',
                    access_key='test',
                    bucket=bucket,
                    endpoint_url=endpoint,
                    db_key=key,
                    db_url=db_url or f'{moto_url}/{bucket}/{key}',
                )

        def keys(self, prefix, *, bucket=None):
            got = client.list_objects_v2(Bucket=bucket or main, Prefix=prefix).get('Contents', [])
            return [o['Key'] for o in got]

    return _S3()


def _cat(tmp_path, name, *remotes):
    return Catalogue(remotes=list(remotes), cache=str(tmp_path / f'cache-{name}'))


def _grid(tmp_path, name, **meta):
    path = tmp_path / f'{name}.cfdb'
    build_grid(path, meta or None)
    return path


def _entry(rcg_conn, tmp_path, dvid):
    """The entry as the catalogue lists it (a cold read); None if the catalogue does not exist yet."""
    try:
        with ebooklet.open_rcg(rcg_conn, tmp_path / f'read-{uuid.uuid4().hex[:6]}.rcg', flag='r') as rcg:
            return rcg.get(dvid)
    except ebooklet.RemoteMissingError:
        return None


def _where(entry):
    conn = entry['remote_conn']
    return conn.get('bucket'), conn.get('db_key')


def _published(tmp_path, s3, key='m/first'):
    """One catalogue with one dataset at `key`; returns (catalogue client, rcg conn, dataset_version_id)."""
    rcg = s3.conn('cat/catalogue')
    cat = _cat(tmp_path, 'owner', rcg)
    dvid = cat.publish(_grid(tmp_path, 'first'), s3.conn(key), rcg)['dataset_version_id']
    return cat, rcg, dvid


# -- the identity ------------------------------------------------------------------------------


def test_the_identity_normalises_the_endpoint_case_and_trailing_slash():
    a = cat_mod._remote_identity({'endpoint_url': 'HTTPS://S3.Example.com/', 'bucket': 'b', 'db_key': 'k'})
    b = cat_mod._remote_identity({'endpoint_url': 'https://s3.example.com', 'bucket': 'b', 'db_key': 'k'})
    assert a == b == ('https://s3.example.com', 'b', 'k')
    assert cat_mod._remote_identity({'endpoint_url': 'https://x', 'bucket': None, 'db_key': 'k'}) is None


def test_the_identity_drops_a_default_port():
    assert cat_mod._normalise_endpoint('https://h:443/') == cat_mod._normalise_endpoint('https://h')
    assert cat_mod._normalise_endpoint('http://h:80') == cat_mod._normalise_endpoint('http://h')
    assert cat_mod._normalise_endpoint('https://h:8443') != cat_mod._normalise_endpoint('https://h')


# -- publish -----------------------------------------------------------------------------------


def test_a_same_id_publish_to_another_key_is_refused_before_anything_is_pushed(tmp_path, s3):
    cat, rcg, dvid = _published(tmp_path, s3)
    with pytest.raises(ValidationError, match=REPOINT):
        cat.publish(_grid(tmp_path, 'second'), s3.conn('m/second'), rcg)
    assert s3.keys('m/second') == []
    assert _where(_entry(rcg, tmp_path, dvid)) == (s3.bucket, 'm/first')


def test_repoint_true_moves_the_entry_and_warns_with_the_old_remote(tmp_path, s3):
    cat, rcg, dvid = _published(tmp_path, s3)
    with pytest.warns(UserWarning, match='m/first') as record:
        cat.publish(_grid(tmp_path, 'second'), s3.conn('m/second'), rcg, repoint=True)
    assert _where(_entry(rcg, tmp_path, dvid)) == (s3.bucket, 'm/second')
    assert s3.keys('m/first')  # the old remote is left for its owner to retract
    moved = [w for w in record if 're-pointing' in str(w.message)]
    assert moved and moved[0].filename == __file__  # attributed to the caller's line, not to envlib's


def _pending_write_elsewhere(tmp_path, s3, monkeypatch):
    """P2's publish to m/second fails at the catalogue commit (its entry stays unpushed in P2's cache); then P1
    lists the same id at m/first. Returns (p2, rcg, dvid, P2's local file)."""
    rcg = s3.conn('cat/catalogue')
    p1 = _cat(tmp_path, 'p1', rcg)
    p1.publish(_grid(tmp_path, 'unrelated', version='9'), s3.conn('m/unrelated'), rcg)  # the catalogue exists
    p2 = _cat(tmp_path, 'p2', rcg)
    real = s3func.s3.S3Session.put_object
    failed = []

    def drop_the_catalogue_commit_once(self, key, *a, **k):
        if key == 'cat/catalogue' and not failed:  # the catalogue's commit PUT: nothing reaches the store
            failed.append(key)
            raise urllib3.exceptions.ProtocolError('injected: connection dropped on the catalogue commit')
        return real(self, key, *a, **k)

    monkeypatch.setattr(s3func.s3.S3Session, 'put_object', drop_the_catalogue_commit_once)
    two = _grid(tmp_path, 'two')
    with pytest.raises(Exception, match='injected'):
        p2.publish(two, s3.conn('m/second'), rcg)
    monkeypatch.setattr(s3func.s3.S3Session, 'put_object', real)
    assert failed and _entry(rcg, tmp_path, cat_mod.validate_dataset(str(two))['dataset_version_id']) is None
    dvid = p1.publish(_grid(tmp_path, 'one'), s3.conn('m/first'), rcg)['dataset_version_id']
    return p2, rcg, dvid, two


def test_a_retraction_from_a_cache_with_a_pending_write_targets_what_the_catalogue_lists(tmp_path, s3, monkeypatch):
    p2, rcg, dvid, _two = _pending_write_elsewhere(tmp_path, s3, monkeypatch)
    targets = []
    monkeypatch.setattr(ebooklet.remote.S3SessionWriter, 'delete_remote', lambda self: targets.append(self.write_db_key))
    p2.deregister(dvid, rcg, delete_data=True, access_key_id='test', access_key='test', lock_timeout=5)
    assert targets == ['m/first']  # the catalogue's entry, not P2's unpushed m/second


def test_a_pending_write_in_this_cache_does_not_hide_a_repoint(tmp_path, s3, monkeypatch):
    """A producer whose catalogue push failed holds its entry unpushed in its cache; meanwhile another writer
    lists the same id elsewhere. Its retry must be compared with what the catalogue lists, not with its own
    unpushed write (code review lock-fixes-code-1, finding 2)."""
    p2, rcg, dvid, two = _pending_write_elsewhere(tmp_path, s3, monkeypatch)
    with pytest.raises(ValidationError, match=REPOINT):
        p2.publish(two, s3.conn('m/second'), rcg)
    assert _where(_entry(rcg, tmp_path, dvid)) == (s3.bucket, 'm/first')


def test_a_bucket_only_change_is_refused(tmp_path, s3):
    cat, rcg, _ = _published(tmp_path, s3)
    other = s3.new_bucket()
    with pytest.raises(ValidationError, match=REPOINT):
        cat.publish(_grid(tmp_path, 'second'), s3.conn('m/first', bucket=other), rcg)
    assert s3.keys('m/first', bucket=other) == []


## The next four write the SAME remote again, so they use register (it reads the dataset from the remote); a
## freshly built local file published onto an existing remote is refused by ebooklet (UUIDMismatchError).


def test_an_endpoint_change_is_refused(tmp_path, s3):
    cat, rcg, dvid = _published(tmp_path, s3)
    other_endpoint = s3.endpoint.replace('127.0.0.1', 'localhost')  # the same server under another name
    with pytest.raises(ValidationError, match=REPOINT):
        cat.register(s3.conn('m/first', endpoint=other_endpoint), rcg)
    assert _entry(rcg, tmp_path, dvid)['remote_conn']['endpoint_url'] == s3.endpoint


def test_an_endpoint_differing_only_by_a_trailing_slash_passes(tmp_path, s3):
    cat, rcg, dvid = _published(tmp_path, s3)
    with warnings.catch_warnings():
        warnings.simplefilter('error', UserWarning)  # no re-point warning either
        warnings.filterwarnings('ignore', 'db_url uses plain http')
        warnings.filterwarnings('ignore', 'RCG source not readable yet')
        cat.register(s3.conn('m/first', endpoint=s3.endpoint + '/'), rcg)
    assert _where(_entry(rcg, tmp_path, dvid)) == (s3.bucket, 'm/first')


def test_a_db_url_only_change_passes(tmp_path, s3):
    cat, rcg, dvid = _published(tmp_path, s3)
    url = f'{s3.endpoint.replace("127.0.0.1", "localhost")}/{s3.bucket}/m/first'
    cat.register(s3.conn('m/first', db_url=url), rcg)
    assert _entry(rcg, tmp_path, dvid)['remote_conn']['db_url'] == url


def test_the_check_under_the_catalogue_lock_refuses_on_its_own(tmp_path, s3, monkeypatch):
    """The window between the early check and the entry write: only the authoritative check is left."""
    cat, rcg, dvid = _published(tmp_path, s3)
    monkeypatch.setattr(cat_mod, '_refuse_repoint_early', lambda *a, **k: None)
    with pytest.raises(ValidationError, match=REPOINT):
        cat.publish(_grid(tmp_path, 'second'), s3.conn('m/second'), rcg)
    assert _where(_entry(rcg, tmp_path, dvid)) == (s3.bucket, 'm/first')


def test_an_entry_stored_without_bucket_or_db_key_is_not_compared(tmp_path, s3):
    cat, rcg, dvid = _published(tmp_path, s3)
    with ebooklet.open_rcg(rcg, tmp_path / 'plant.rcg', flag='w') as raw:
        user_meta = raw.get(dvid)['user_meta']
        raw.add(ebooklet.S3Connection(db_url=f'{s3.endpoint}/{s3.bucket}/m/first'), key=dvid, user_meta=user_meta)
        assert not raw.changes().push().failures
    assert _where(_entry(rcg, tmp_path, dvid)) == (None, None)
    with pytest.warns(UserWarning, match='not compared'):
        cat.register(s3.conn('m/first'), rcg)
    assert _where(_entry(rcg, tmp_path, dvid)) == (s3.bucket, 'm/first')


# -- register and register_from ----------------------------------------------------------------


def test_register_into_a_catalogue_listing_the_id_elsewhere_is_refused(tmp_path, s3):
    cat, rcg, dvid = _published(tmp_path, s3)
    own = s3.conn('own/catalogue')
    _cat(tmp_path, 'elsewhere', own).publish(_grid(tmp_path, 'second'), s3.conn('m/second'), own)
    with pytest.raises(ValidationError, match=REPOINT):
        cat.register(s3.conn('m/second'), rcg)
    assert _where(_entry(rcg, tmp_path, dvid)) == (s3.bucket, 'm/first')
    with pytest.warns(UserWarning, match='m/first'):
        cat.register(s3.conn('m/second'), rcg, repoint=True)
    assert _where(_entry(rcg, tmp_path, dvid)) == (s3.bucket, 'm/second')


def test_register_refuses_before_writing_the_datasets_attrs(tmp_path, s3):
    """The early check runs before register stamps its self-identification attrs into the dataset."""
    cat, rcg, _dvid = _published(tmp_path, s3)
    raw = _grid(tmp_path, 'raw')
    with cfdb.open_dataset(raw, flag='w') as ds:  # build_grid stamps the derived ids; register must write them
        for key in ('envlib_dataset_version_id', 'envlib_dataset_id'):
            del ds.attrs[key]
    with cfdb.open_edataset(s3.conn('m/second'), raw, flag='w') as eds:  # pushed without envlib
        assert 'envlib_dataset_version_id' not in eds.attrs
        assert not eds.push().failures
    with pytest.raises(ValidationError, match=REPOINT):
        cat.register(s3.conn('m/second'), rcg)
    with cfdb.open_edataset(s3.conn('m/second'), tmp_path / 'cold.cfdb', flag='r') as eds:
        assert 'envlib_dataset_version_id' not in eds.attrs, 'register wrote attrs before refusing'


def test_register_from_refuses_before_taking_the_catalogue_lock(tmp_path, s3, monkeypatch):
    _cat_, rcg, dvid = _published(tmp_path, s3)
    own = s3.conn('own/catalogue')
    _cat(tmp_path, 'elsewhere', own).publish(_grid(tmp_path, 'second'), s3.conn('m/second'), own)
    trust = _cat(tmp_path, 'trust', rcg)
    calls = []
    monkeypatch.setattr(Catalogue, '_upsert_entry', lambda self, *a, **k: calls.append(a))
    with pytest.raises(ValidationError, match=REPOINT):
        trust.register_from(own, dvid, rcg)
    assert calls == []


def test_register_from_into_a_catalogue_listing_the_id_elsewhere_is_refused(tmp_path, s3):
    _cat_, rcg, dvid = _published(tmp_path, s3)
    own = s3.conn('own/catalogue')
    _cat(tmp_path, 'elsewhere', own).publish(_grid(tmp_path, 'second'), s3.conn('m/second'), own)
    trust = _cat(tmp_path, 'trust', rcg)
    with pytest.raises(ValidationError, match=REPOINT):
        trust.register_from(own, dvid, rcg)
    assert _where(_entry(rcg, tmp_path, dvid)) == (s3.bucket, 'm/first')
    with pytest.warns(UserWarning, match='m/first'):
        trust.register_from(own, dvid, rcg, repoint=True)
    assert _where(_entry(rcg, tmp_path, dvid)) == (s3.bucket, 'm/second')


# -- deregister(delete_data=True) under the dataset's write lock -------------------------------


def _holder(s3, key='m/first'):
    """Another writer of the dataset, holding its write lock (as an open edataset session would)."""
    session = s3.conn(key).open('w')
    lock = session.create_lock()
    assert lock.acquire(blocking=False) is True
    return session, lock


def _tickets(s3, key='m/first'):
    return [k for k in s3.keys(f'{key}.lock.')]


def test_retraction_refuses_while_another_writer_holds_the_dataset_lock(tmp_path, s3):
    cat, rcg, dvid = _published(tmp_path, s3)
    session, lock = _holder(s3)
    try:
        with pytest.raises(ValidationError, match=lock.lock_id):
            cat.deregister(dvid, rcg, delete_data=True, access_key_id='test', access_key='test', lock_timeout=1)
        assert [k for k in s3.keys('m/first/')], 'the data was deleted under a live writer'
        assert _entry(rcg, tmp_path, dvid) is not None
        assert all(lock.lock_id in k for k in _tickets(s3))  # the refused call left no ticket of its own
    finally:
        lock.release()
        session.close() if hasattr(session, 'close') else None
    cat.deregister(dvid, rcg, delete_data=True, access_key_id='test', access_key='test', lock_timeout=5)
    assert s3.keys('m/first') == []
    assert _entry(rcg, tmp_path, dvid) is None


def test_the_refusal_names_each_ticket_with_its_age_and_the_exact_remedy(tmp_path, s3):
    cat, rcg, dvid = _published(tmp_path, s3)
    session, lock = _holder(s3)
    try:
        with pytest.raises(ValidationError) as err:
            cat.deregister(dvid, rcg, delete_data=True, access_key_id='test', access_key='test', lock_timeout=1)
    finally:
        lock.release()
    msg = str(err.value)
    assert lock.lock_id in msg and ' old' in msg
    assert ".open('w').break_other_locks(timestamp=" in msg


@pytest.mark.parametrize('bad', [0, -1, None, True, float('nan')])
def test_a_lock_timeout_that_is_not_a_positive_number_is_refused_before_anything(tmp_path, s3, bad):
    cat, rcg, dvid = _published(tmp_path, s3)
    with pytest.raises((ValueError, TypeError), match='lock_timeout'):
        cat.deregister(dvid, rcg, delete_data=True, access_key_id='test', access_key='test', lock_timeout=bad)
    assert _tickets(s3) == []
    assert s3.keys('m/first/') and _entry(rcg, tmp_path, dvid) is not None


def test_a_retraction_rechecks_the_entry_after_its_wait(tmp_path, s3):
    """The entry is re-pointed while the retraction waits for the dataset lock: nothing is deleted."""
    cat, rcg, dvid = _published(tmp_path, s3)
    session, lock = _holder(s3)
    errors = []

    def retract():
        try:
            cat.deregister(dvid, rcg, delete_data=True, access_key_id='test', access_key='test', lock_timeout=8)
        except ValidationError as e:
            errors.append(e)

    t = threading.Thread(target=retract)
    t.start()
    try:
        time.sleep(1.0)
        mover = _cat(tmp_path, 'mover', rcg)
        with pytest.warns(UserWarning, match='re-pointing'):
            mover.publish(_grid(tmp_path, 'moved'), s3.conn('m/moved'), rcg, repoint=True)
    finally:
        lock.release()
        t.join()
    assert errors and 're-pointed while' in str(errors[0])
    assert s3.keys('m/first/') and s3.keys('m/moved/'), 'a remote was deleted'
    assert _where(_entry(rcg, tmp_path, dvid)) == (s3.bucket, 'm/moved')


def test_the_shared_target_guard_compares_normalised_endpoints(tmp_path, s3):
    cat, rcg, dvid = _published(tmp_path, s3)
    with ebooklet.open_rcg(rcg, tmp_path / 'plant.rcg', flag='w') as raw:
        user_meta = dict(raw.get(dvid)['user_meta'])
        other = s3.conn('m/first', endpoint=s3.endpoint + '/')  # the same remote, spelled with a trailing slash
        raw.add(other, key='f' * 24, user_meta={**user_meta, 'dataset_version_id': 'f' * 24})
        assert not raw.changes().push().failures
    with pytest.raises(ValidationError, match='references the same remote'):
        cat.deregister(dvid, rcg, delete_data=True, access_key_id='test', access_key='test', lock_timeout=5)
    assert s3.keys('m/first/')


def test_the_dataset_lock_is_released_when_the_delete_fails(tmp_path, s3, monkeypatch):
    cat, rcg, dvid = _published(tmp_path, s3)
    taken = []
    real = ebooklet.remote.S3SessionWriter.create_lock

    def spy(self, *a, **k):
        lk = real(self, *a, **k)
        taken.append(lk)  # keeps it referenced: only an explicit release can remove its ticket
        return lk

    def broken(self):
        raise RuntimeError('injected: delete_remote failed')

    monkeypatch.setattr(ebooklet.remote.S3SessionWriter, 'create_lock', spy)
    monkeypatch.setattr(ebooklet.remote.S3SessionWriter, 'delete_remote', broken)
    with pytest.raises(RuntimeError, match='injected'):
        cat.deregister(dvid, rcg, delete_data=True, access_key_id='test', access_key='test', lock_timeout=5)
    assert [lk for lk in taken if lk._key == 'm/first']
    assert _tickets(s3) == []


def test_retraction_releases_the_dataset_lock_it_took(tmp_path, s3, monkeypatch):
    cat, rcg, dvid = _published(tmp_path, s3)
    taken = []
    real = ebooklet.remote.S3SessionWriter.create_lock

    def spy(self, *a, **k):
        lock = real(self, *a, **k)
        taken.append(lock)  # also keeps it referenced, so its finalizer cannot release it for us
        return lock

    monkeypatch.setattr(ebooklet.remote.S3SessionWriter, 'create_lock', spy)
    cat.deregister(dvid, rcg, delete_data=True, access_key_id='test', access_key='test', lock_timeout=5)
    member = [lk for lk in taken if lk._key == 'm/first']
    assert member, 'deregister took no lock on the dataset'
    assert _tickets(s3) == []  # released while still referenced: an explicit release, not the finalizer


def test_a_retraction_waiting_for_the_dataset_lock_does_not_stall_other_publishers(tmp_path, s3):
    cat, rcg, dvid = _published(tmp_path, s3)
    session, lock = _holder(s3)
    errors = []

    def retract():
        try:
            cat.deregister(dvid, rcg, delete_data=True, access_key_id='test', access_key='test', lock_timeout=4)
        except ValidationError as e:
            errors.append(e)

    t = threading.Thread(target=retract)
    t.start()
    try:
        time.sleep(1.0)  # the retraction is now waiting for the dataset lock
        publisher = _cat(tmp_path, 'publisher', rcg)
        start = time.monotonic()
        publisher.publish(_grid(tmp_path, 'other', version='2'), s3.conn('m/other'), rcg)
        took = time.monotonic() - start
    finally:
        t.join()
        lock.release()
    assert errors, 'the retraction should have been refused while the writer held the lock'
    assert took < 2.5, f'an unrelated publish waited {took:.1f}s for the catalogue lock'
