"""A catalogue's licence policy and the migration into a policy catalogue, on a local moto server.

Plan "The software for any licence, the commons open-only" (envlib/plans/licence-plan-1.md), Decisions 3 and 4.
Each test gets its own public-read bucket on one moto server (docs_support's, stopped at session end), so the
tests never touch a real remote.
"""

import uuid
import warnings

import boto3
import cfdb
import ebooklet
import pytest
import s3func.locking

from envlib import Catalogue, ValidationError, latest_per_dataset, set_license
from envlib import catalogue as cat_mod
from envlib.tests import docs_support
from envlib.tests.conftest import build_grid

pytestmark = [
    pytest.mark.filterwarnings('ignore:db_url uses plain http'),
    pytest.mark.filterwarnings('ignore:RCG source not readable yet'),
]

REF = 'LicenseRef-acme-terms'
REF_URL = 'https://acme.example/data-terms'
REFUSED = 'refused by the catalogue: this catalogue accepts open licences only'


@pytest.fixture(autouse=True)
def _fast_lock_settle(monkeypatch):
    real = s3func.locking.sleep
    monkeypatch.setattr(s3func.locking, 'sleep', lambda s: real(min(s, 0.01)))  # the lock settle, not the subject


@pytest.fixture(scope='module')
def moto_url():
    docs_support._ensure_moto()
    return docs_support.STATE.moto_url


@pytest.fixture()
def s3(moto_url):
    """A fresh public-read bucket: `s3.conn(key)` has write keys, `s3.url(key)` is credential-free."""
    client = boto3.client(
        's3', endpoint_url=moto_url, aws_access_key_id='test', aws_secret_access_key='test', region_name='us-east-1'
    )
    bucket = f'licence-{uuid.uuid4().hex[:12]}'
    client.create_bucket(Bucket=bucket)
    client.put_bucket_policy(
        Bucket=bucket,
        Policy=docs_support._PUBLIC_READ.replace('arn:aws:s3:::my-bucket/*', f'arn:aws:s3:::{bucket}/*'),
    )

    class _S3:
        def conn(self, key):
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                return ebooklet.S3Connection(
                    access_key_id='test',
                    access_key='test',
                    bucket=bucket,
                    endpoint_url=moto_url,
                    db_key=key,
                    db_url=f'{moto_url}/{bucket}/{key}',
                )

        def url(self, key):
            return f'{moto_url}/{bucket}/{key}'

        def keys(self, prefix):
            return [o['Key'] for o in client.list_objects_v2(Bucket=bucket, Prefix=prefix).get('Contents', [])]

    return _S3()


def _cat(tmp_path, name, *remotes):
    return Catalogue(remotes=list(remotes), cache=str(tmp_path / f'cache-{name}'))


def _grid(tmp_path, name, **meta):
    path = tmp_path / f'{name}.cfdb'
    build_grid(path, meta or None)
    return path


def _entries(rcg_conn, path):
    with ebooklet.open_rcg(rcg_conn, path, flag='r') as rcg:
        return {k: v for k, v in rcg.items() if cat_mod._HEX24_RE.fullmatch(str(k))}


def _slot(rcg_conn, path):
    with ebooklet.open_rcg(rcg_conn, path, flag='r') as rcg:
        return rcg.get_metadata()


def _set_slot(rcg_conn, path, slot):
    with ebooklet.open_rcg(rcg_conn, path, flag='w') as rcg:
        rcg.set_metadata(slot)
        assert not rcg.changes().push().failures


def _commons(tmp_path, s3):
    """A catalogue holding one open dataset and declaring open-only, set by one client (cache 'trust')."""
    rcg = s3.conn('commons/catalogue')
    trust = _cat(tmp_path, 'trust', rcg)
    trust.publish(_grid(tmp_path, 'open0'), s3.conn('m/open0'), rcg)
    assert trust.set_policy(rcg, licenses='open') == {'licenses': 'open'}
    return rcg, trust


# -- the record and where it is checked --------------------------------------------------------


def test_the_policy_travels_to_another_client_and_refuses_a_publish_before_any_push(tmp_path, s3):
    rcg = s3.conn('commons/catalogue')
    other = _cat(tmp_path, 'other', rcg)
    other.publish(_grid(tmp_path, 'open0'), s3.conn('m/open0'), rcg)  # warms the other client's cache first
    _cat(tmp_path, 'trust', rcg).set_policy(rcg, licenses='open')

    with pytest.raises(ValidationError, match=REFUSED):
        other.publish(_grid(tmp_path, 'nc', license='CC-BY-NC-4.0'), s3.conn('m/nc'), rcg)
    assert s3.keys('m/nc') == []  # nothing pushed
    assert list(_entries(rcg, tmp_path / 'read.rcg')) == [other.datasets[0].dataset_version_id]
    other.publish(_grid(tmp_path, 'open1', version='2'), s3.conn('m/open1'), rcg)  # an open one still goes in


def test_the_check_reads_the_sessions_attrs_not_a_stale_local_file(tmp_path, s3, monkeypatch):
    """The member's remote attrs say NC while the local file still says CC-BY-4.0 (a second machine).

    The refusal must come from the check inside the session, before its push: the authoritative check under the
    catalogue's lock would refuse too, but only after the member had been pushed.
    """
    rcg, _ = _commons(tmp_path, s3)
    member = s3.conn('m/x')
    own = s3.conn('own/catalogue')
    path = _grid(tmp_path, 'x')
    owner = _cat(tmp_path, 'owner', own)
    owner.publish(path, member, own)
    stale = tmp_path / 'stale.cfdb'
    stale.write_bytes(path.read_bytes())
    with cfdb.open_edataset(member, path, flag='w') as eds:
        set_license(eds, 'CC-BY-NC-4.0')
        assert not eds.push().failures
    second = _cat(tmp_path, 'second', rcg)
    pushes = []
    real_push = ebooklet.main.Change.push
    monkeypatch.setattr(
        ebooklet.main.Change, 'push', lambda self, *a, **k: pushes.append(1) or real_push(self, *a, **k)
    )
    with pytest.raises(ValidationError, match=REFUSED):
        second.publish(stale, member, rcg)
    assert pushes == []


def test_every_door_refuses_a_closed_licence(tmp_path, s3):
    rcg, trust = _commons(tmp_path, s3)

    # register, first time: a remote pushed with plain cfdb, its ids not yet stamped
    first = _grid(tmp_path, 'first', license='CC-BY-NC-4.0')
    with cfdb.open_dataset(first, flag='w') as ds:
        del ds.attrs['envlib_dataset_version_id']
        del ds.attrs['envlib_dataset_id']
    with cfdb.open_edataset(s3.conn('m/first'), first, flag='w') as eds:
        assert not eds.push().failures
    with pytest.raises(ValidationError, match=REFUSED):
        trust.register(s3.conn('m/first'), rcg)

    # register again: ids stamped, so validate_cv=False, which never re-checks the licence's membership
    again = _grid(tmp_path, 'again', license='CC-BY-NC-4.0', version='3')
    with cfdb.open_edataset(s3.conn('m/again'), again, flag='w') as eds:
        assert not eds.push().failures
    with pytest.raises(ValidationError, match=REFUSED):
        trust.register(s3.conn('m/again'), rcg)

    # register_from another catalogue
    own = s3.conn('own/catalogue')
    owner = _cat(tmp_path, 'owner', own)
    result = owner.publish(_grid(tmp_path, 'ref', license=REF, license_url=REF_URL, version='4'), s3.conn('m/ref'), own)
    with pytest.raises(ValidationError, match=REFUSED):
        trust.register_from(own, result['dataset_version_id'], rcg)

    assert len(_entries(rcg, tmp_path / 'read.rcg')) == 1  # still only the open dataset


def test_the_authoritative_check_under_the_lock_catches_what_the_session_check_did_not_see(tmp_path, s3, monkeypatch):
    rcg, trust = _commons(tmp_path, s3)
    monkeypatch.setattr(  # the session check fooled
        Catalogue, '_read_target', lambda _self, _conn, _dvid=None: ({'licenses': 'any'}, None)
    )
    with pytest.raises(ValidationError, match=REFUSED):
        trust.publish(_grid(tmp_path, 'nc', license='CC-BY-NC-4.0'), s3.conn('m/nc'), rcg)
    assert len(_entries(rcg, tmp_path / 'read.rcg')) == 1


def test_an_unreadable_policy_refuses_writes_while_readers_and_deregister_still_work(tmp_path, s3):
    rcg, trust = _commons(tmp_path, s3)
    dvid = trust.datasets[0].dataset_version_id
    slots = (
        {'envlib_policy': {'licenses': 'open', 'future_rule': 1}},  # an unknown key
        {'envlib_policy': {'licenses': 'strict'}},  # an unknown value
        {'envlib_policy': 'open'},  # a record that isn't a dict
        ['not', 'a', 'dict'],  # a slot that isn't a dict
    )
    for slot in slots:
        _set_slot(rcg, tmp_path / 'raw.rcg', slot)
        with pytest.raises(ValidationError, match='upgrade envlib'):
            trust.publish(_grid(tmp_path, 'open1', version='2'), s3.conn('m/open1'), rcg)
        with pytest.raises(ValidationError, match='upgrade envlib'):
            trust.policy(rcg)
        assert [r.dataset_version_id for r in _cat(tmp_path, 'reader', s3.url('commons/catalogue')).datasets] == [dvid]
    trust.deregister(dvid, rcg)
    assert _entries(rcg, tmp_path / 'read2.rcg') == {}


# -- set_policy ---------------------------------------------------------------------------------


def test_set_policy_refuses_while_a_closed_entry_exists_and_any_removes_the_record(tmp_path, s3):
    rcg = s3.conn('cat/catalogue')
    cat = _cat(tmp_path, 'a', rcg)
    result = cat.publish(_grid(tmp_path, 'nc', license='CC-BY-NC-SA-4.0'), s3.conn('m/nc'), rcg)
    _set_slot(rcg, tmp_path / 'raw.rcg', {'other_tool': {'keep': True}})
    with pytest.raises(ValidationError, match=result['dataset_version_id']):
        cat.set_policy(rcg, licenses='open')
    assert _slot(rcg, tmp_path / 'r1.rcg') == {'other_tool': {'keep': True}}

    cat.deregister(result['dataset_version_id'], rcg)
    assert cat.set_policy(rcg, licenses='open') == {'licenses': 'open'}
    assert _slot(rcg, tmp_path / 'r2.rcg') == {'other_tool': {'keep': True}, 'envlib_policy': {'licenses': 'open'}}
    assert cat.policy(s3.url('cat/catalogue')) == {'licenses': 'open'}  # readable credential-free

    assert cat.set_policy(rcg, licenses='any') == {'licenses': 'any'}
    assert _slot(rcg, tmp_path / 'r3.rcg') == {'other_tool': {'keep': True}}
    with pytest.raises(ValidationError, match='licenses must be one of'):
        cat.set_policy(rcg, licenses='strict')


def test_set_policy_never_creates_a_catalogue(tmp_path, s3):
    rcg = s3.conn('nowhere/catalogue')
    with pytest.raises(ValidationError, match='no catalogue'):
        _cat(tmp_path, 'a', rcg).set_policy(rcg, licenses='open')
    assert s3.keys('nowhere') == []


def test_a_failed_set_policy_push_leaves_nothing_pending_in_the_cache(tmp_path, s3, monkeypatch):
    rcg, trust = _commons(tmp_path, s3)

    def failing_push(_self, *_args, **_kwargs):
        return ebooklet.PushResult(updated=False, failures={'_metadata': 'simulated'})

    with monkeypatch.context() as m:
        m.setattr(ebooklet.main.Change, 'push', failing_push)
        with pytest.raises(RuntimeError, match='set_policy'):
            trust.set_policy(rcg, licenses='any')
    assert _slot(rcg, tmp_path / 'r.rcg') == {'envlib_policy': {'licenses': 'open'}}
    # the trust's own cache: a write session opened on it must see the remote policy, not a pending removal
    with ebooklet.open_rcg(rcg, trust._rcg_cache_path(rcg), flag='c') as session:
        assert session.get_metadata() == {'envlib_policy': {'licenses': 'open'}}


# -- register_from ------------------------------------------------------------------------------


def _owner(tmp_path, s3, *versions, licence='CC-BY-4.0'):
    own = s3.conn('own/catalogue')
    owner = _cat(tmp_path, 'owner', own)
    results = [
        owner.publish(_grid(tmp_path, f'v{v}', version=v, license=licence), s3.conn(f'm/v{v}'), own) for v in versions
    ]
    return own, owner, results


def _stamp_created_at(rcg_conn, path, dvid, created_at):
    """Back-date a source entry, so a copied created_at can't equal a fresh one by landing in the same second."""
    with ebooklet.open_rcg(rcg_conn, path, flag='w') as session:
        entry = session.get(dvid)
        user_meta = dict(entry['user_meta'], created_at=created_at)
        session.add(ebooklet.S3Connection(**entry['remote_conn']), key=dvid, user_meta=user_meta)
        assert not session.changes().push().failures


def test_register_from_copies_the_connection_and_created_at_and_keeps_the_id(tmp_path, s3):
    rcg, trust = _commons(tmp_path, s3)
    own, _, (result,) = _owner(tmp_path, s3, '7')
    dvid = result['dataset_version_id']
    _stamp_created_at(own, tmp_path / 'stamp.rcg', dvid, '2020-01-01T00:00:00Z')
    out = trust.register_from(s3.url('own/catalogue'), dvid, rcg)  # the source read credential-free
    assert out['dataset_version_id'] == dvid
    source = _entries(own, tmp_path / 'own.rcg')[dvid]
    target = _entries(rcg, tmp_path / 'commons.rcg')[dvid]
    assert target['remote_conn'] == source['remote_conn']
    assert target['user_meta']['created_at'] == source['user_meta']['created_at'] == '2020-01-01T00:00:00Z'


def test_register_from_keeps_the_order_of_versions_migrated_out_of_order(tmp_path, s3, monkeypatch):
    rcg, trust = _commons(tmp_path, s3)
    own, _, results = _owner(tmp_path, s3, '11', '12')  # versions no other dataset here uses
    for result, created_at in zip(results, ('2020-01-01T00:00:00Z', '2021-01-01T00:00:00Z'), strict=True):
        _stamp_created_at(own, tmp_path / 'stamp.rcg', result['dataset_version_id'], created_at)
    days = iter(range(1, 29))  # a clock a day apart per call: a fresh stamp would make the LAST migration latest
    monkeypatch.setattr(cat_mod, '_utc_now_iso', lambda: f'2026-02-{next(days):02d}T00:00:00Z')
    for result in reversed(results):  # v12 first, then v11
        trust.register_from(own, result['dataset_version_id'], rcg)
    metas = [v['user_meta'] for v in _entries(rcg, tmp_path / 'c.rcg').values()]
    migrated = [m for m in metas if m['version'] in ('11', '12')]  # open0 is version '1' of the same dataset
    assert len(metas) == 3 and len(migrated) == 2
    assert [m['version'] for m in latest_per_dataset(migrated)] == ['12']


def test_register_from_refuses_an_id_the_source_does_not_list(tmp_path, s3):
    rcg, trust = _commons(tmp_path, s3)
    own, _, _ = _owner(tmp_path, s3, '1')
    with pytest.raises(ValidationError, match='lists no entry'):
        trust.register_from(own, 'f' * 24, rcg)


def test_register_from_refuses_an_entry_without_bucket_and_db_key(tmp_path, s3):
    rcg, trust = _commons(tmp_path, s3)
    own, _, (result,) = _owner(tmp_path, s3, '1')
    dvid = result['dataset_version_id']
    with ebooklet.open_rcg(own, tmp_path / 'edit.rcg', flag='w') as session:  # an entry written from a bare URL
        entry = session.get(dvid)
        session.add(ebooklet.S3Connection(db_url=s3.url('m/v1')), key=dvid, user_meta=entry['user_meta'])
        assert not session.changes().push().failures
    with pytest.raises(ValidationError, match=r"no \['bucket', 'db_key'\]"):
        trust.register_from(own, dvid, rcg)


def test_register_from_refuses_a_dataset_whose_attrs_still_need_writing(tmp_path, s3):
    rcg, trust = _commons(tmp_path, s3)
    own, _, (result,) = _owner(tmp_path, s3, '1')
    local = tmp_path / 'edit.cfdb'
    with cfdb.open_edataset(s3.conn('m/v1'), local, flag='w') as eds:
        del eds['temperature'].attrs['standard_name']  # what a first registration would populate
        assert not eds.push().failures
    with pytest.raises(ValidationError, match=r"\['standard_name'\]"):
        trust.register_from(own, result['dataset_version_id'], rcg)
    assert len(_entries(rcg, tmp_path / 'c.rcg')) == 1


# -- the close-check, end to end ----------------------------------------------------------------


def test_a_closed_dataset_moves_into_the_open_catalogue_once_relicensed(tmp_path, s3):
    """The item's close-check: closed in its own catalogue, refused by the commons, re-licensed, migrated."""
    rcg, trust = _commons(tmp_path, s3)
    own = s3.conn('own/catalogue')
    owner = _cat(tmp_path, 'owner', own)
    member = s3.conn('m/closed')
    ## version='2': another dataset than the commons' open0, which _commons published under the default identity
    ## (licence is not an identity field); the same id at m/closed would be a re-point, refused first.
    path = _grid(tmp_path, 'closed', license=REF, license_url=REF_URL, version='2')
    dvid = owner.publish(path, member, own)['dataset_version_id']
    with pytest.raises(ValidationError, match=REFUSED):
        trust.register_from(own, dvid, rcg)

    with cfdb.open_edataset(member, path, flag='w') as eds:
        set_license(eds, 'CC-BY-4.0')
        assert not eds.push().failures
    assert owner.register(member, own)['dataset_version_id'] == dvid  # the owner's own entry follows
    out = trust.register_from(own, dvid, rcg)

    assert out['dataset_version_id'] == dvid
    entry = _entries(rcg, tmp_path / 'c.rcg')[dvid]['user_meta']
    assert entry['license'] == 'CC-BY-4.0'
    assert 'license_url' not in entry


# -- code review envlib-licence-code-1: cache state, register_from's inputs, untested guarantees -----------


def _failing_rcg_push(monkeypatch, *, raises=False):
    """Make the next catalogue (RCG) push fail, as a dropped connection would; member pushes still work."""
    real = ebooklet.main.Change.push

    def push(self, *args, **kwargs):
        if isinstance(self._ebooklet, ebooklet.RemoteConnGroup):
            monkeypatch.setattr(ebooklet.main.Change, 'push', real)  # once
            if raises:
                msg = 'simulated: the catalogue push dropped'
                raise ConnectionError(msg)
            return ebooklet.PushResult(updated=False, failures={'x': 'simulated'})
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ebooklet.main.Change, 'push', push)


def _nothing_pending(rcg_conn, path):
    with ebooklet.open_rcg(rcg_conn, path, flag='c') as session:
        changes = session.changes()
        return not list(changes.iter_changes()) and not changes.pending_deletes and not session._journal.meta_pending


def test_an_entry_left_pending_by_a_failed_push_never_rides_a_later_push(tmp_path, s3, monkeypatch):
    """Both review arms: a closed entry pending in a producer's cache entered an open-only catalogue later."""
    rcg = s3.conn('commons/catalogue')
    trust = _cat(tmp_path, 'trust', rcg)
    trust.publish(_grid(tmp_path, 'open0'), s3.conn('m/open0'), rcg)
    producer = _cat(tmp_path, 'producer', rcg)
    _failing_rcg_push(monkeypatch)
    with pytest.raises(RuntimeError, match='partially failed'):
        producer.publish(_grid(tmp_path, 'nc', license='CC-BY-NC-4.0', version='2'), s3.conn('m/nc'), rcg)
    trust.set_policy(rcg, licenses='open')

    open1 = _grid(tmp_path, 'open1', version='3')
    with pytest.raises(ValidationError, match='unpushed changes from an earlier call'):
        producer.publish(open1, s3.conn('m/open1'), rcg)
    with pytest.raises(ValidationError, match='unpushed changes from an earlier call'):
        producer.deregister(trust.datasets[0].dataset_version_id, rcg)
    assert sorted(e['user_meta']['license'] for e in _entries(rcg, tmp_path / 'r1.rcg').values()) == ['CC-BY-4.0']

    with ebooklet.open_rcg(rcg, producer._rcg_cache_path(rcg), flag='w') as session:  # the remedy the message names
        session.changes().discard()
    producer.publish(open1, s3.conn('m/open1'), rcg)
    assert sorted(e['user_meta']['license'] for e in _entries(rcg, tmp_path / 'r2.rcg').values()) == ['CC-BY-4.0'] * 2


def test_a_retry_of_the_same_failed_write_still_goes_through(tmp_path, s3, monkeypatch):
    rcg = s3.conn('cat/catalogue')
    cat = _cat(tmp_path, 'a', rcg)
    path = _grid(tmp_path, 'g')
    _failing_rcg_push(monkeypatch)
    with pytest.raises(RuntimeError, match='partially failed'):
        cat.publish(path, s3.conn('m/g'), rcg)
    dvid = cat.publish(path, s3.conn('m/g'), rcg)['dataset_version_id']  # its own key is pending: allowed
    assert list(_entries(rcg, tmp_path / 'r.rcg')) == [dvid]


def test_a_metadata_edit_left_by_an_interrupted_set_policy_refuses_every_write(tmp_path, s3):
    """Fable and Sonnet: a pending slot edit made the checks read the local slot, and its push erased the policy."""
    rcg, trust = _commons(tmp_path, s3)
    with ebooklet.open_rcg(rcg, trust._rcg_cache_path(rcg), flag='w') as session:
        session.set_metadata(None)  # set_policy('any') killed before its push
    with pytest.raises(ValidationError, match='the catalogue metadata'):
        trust.publish(_grid(tmp_path, 'nc', license='CC-BY-NC-4.0', version='2'), s3.conn('m/nc'), rcg)
    with pytest.raises(ValidationError, match='the catalogue metadata'):
        trust.set_policy(rcg, licenses='open')
    assert _slot(rcg, tmp_path / 'r.rcg') == {'envlib_policy': {'licenses': 'open'}}
    assert len(_entries(rcg, tmp_path / 'r.rcg')) == 1


def test_a_refused_write_leaves_nothing_pending_in_the_cache(tmp_path, s3):
    rcg, trust = _commons(tmp_path, s3)
    own, _, (result,) = _owner(tmp_path, s3, '5', licence='CC-BY-NC-4.0')
    with pytest.raises(ValidationError, match=REFUSED):
        trust.register_from(own, result['dataset_version_id'], rcg)
    assert _nothing_pending(rcg, trust._rcg_cache_path(rcg))


def test_set_policy_recovers_a_replaced_catalogue_from_a_warm_cache(tmp_path, s3):
    """Fable: a replacement drops the record, the warm cache kept it, and the documented recovery did nothing."""
    rcg, trust = _commons(tmp_path, s3)
    entries = _entries(rcg, tmp_path / 'before.rcg')
    with ebooklet.open_rcg(rcg, tmp_path / 'replacement.rcg', flag='n') as session:
        for key, entry in entries.items():
            session.add(ebooklet.S3Connection(**entry['remote_conn']), key=key, user_meta=entry['user_meta'])
        assert not session.changes().push().failures
    assert _slot(rcg, tmp_path / 'r1.rcg') is None
    assert trust.policy(rcg) == {'licenses': 'any'}, 'policy() must report the catalogue, not the cache'

    assert trust.set_policy(rcg, licenses='open') == {'licenses': 'open'}
    assert _slot(rcg, tmp_path / 'r2.rcg') == {'envlib_policy': {'licenses': 'open'}}
    with pytest.raises(ValidationError, match=REFUSED):
        _cat(tmp_path, 'fresh', rcg).publish(_grid(tmp_path, 'nc', license='CC-BY-NC-4.0'), s3.conn('m/nc'), rcg)


def test_set_policy_refuses_a_deleted_catalogue_whatever_the_cache_holds(tmp_path, s3):
    rcg, trust = _commons(tmp_path, s3)
    with rcg.open('w') as session:
        session.delete_remote()
    assert s3.keys('commons/catalogue') == []
    with pytest.raises(ValidationError, match='no catalogue'):
        trust.set_policy(rcg, licenses='open')
    assert s3.keys('commons/catalogue') == [], 'a policy must never recreate a catalogue'
    assert trust.policy(rcg) == {'licenses': 'any'}


def test_set_policy_discards_its_change_when_the_push_raises(tmp_path, s3, monkeypatch):
    rcg, trust = _commons(tmp_path, s3)
    _failing_rcg_push(monkeypatch, raises=True)
    with pytest.raises(ConnectionError):
        trust.set_policy(rcg, licenses='any')
    assert _slot(rcg, tmp_path / 'r.rcg') == {'envlib_policy': {'licenses': 'open'}}
    assert _nothing_pending(rcg, trust._rcg_cache_path(rcg))


def test_a_refused_register_pushes_nothing_to_the_member(tmp_path, s3, monkeypatch):
    rcg, trust = _commons(tmp_path, s3)
    path = _grid(tmp_path, 'first', license='CC-BY-NC-4.0', version='2')
    with cfdb.open_dataset(path, flag='w') as ds:  # never registered: register would write the ids into it
        del ds.attrs['envlib_dataset_version_id']
        del ds.attrs['envlib_dataset_id']
    with cfdb.open_edataset(s3.conn('m/first'), path, flag='w') as eds:
        assert not eds.push().failures
    pushes = []
    real_push = ebooklet.main.Change.push
    monkeypatch.setattr(
        ebooklet.main.Change, 'push', lambda self, *a, **k: pushes.append(1) or real_push(self, *a, **k)
    )
    with pytest.raises(ValidationError, match=REFUSED):
        trust.register(s3.conn('m/first'), rcg)
    assert pushes == []


def test_register_from_refuses_a_source_entry_whose_dataset_is_another(tmp_path, s3):
    rcg, trust = _commons(tmp_path, s3)
    own, _, (one, two_) = _owner(tmp_path, s3, '21', '22')
    with ebooklet.open_rcg(own, tmp_path / 'edit.rcg', flag='w') as session:  # entry 21 now points at 22's data
        entry = session.get(one['dataset_version_id'])
        other = session.get(two_['dataset_version_id'])
        session.add(
            ebooklet.S3Connection(**other['remote_conn']), key=one['dataset_version_id'], user_meta=entry['user_meta']
        )
        assert not session.changes().push().failures
    with pytest.raises(ValidationError, match='identifies as'):
        trust.register_from(own, one['dataset_version_id'], rcg)


def test_register_from_refuses_a_dataset_that_was_never_registered(tmp_path, s3):
    rcg, trust = _commons(tmp_path, s3)
    own, _, (result,) = _owner(tmp_path, s3, '23')
    with cfdb.open_edataset(s3.conn('m/v23'), tmp_path / 'edit.cfdb', flag='w') as eds:
        del eds.attrs['envlib_dataset_version_id']
        del eds.attrs['envlib_dataset_id']
        assert not eds.push().failures
    with pytest.raises(ValidationError, match='envlib_dataset_version_id'):
        trust.register_from(own, result['dataset_version_id'], rcg)


@pytest.mark.parametrize('created_at', ['2999-01-01T00:00:00Z', 'yesterday', {'not': 'a date'}, 20200101])
def test_register_from_refuses_a_created_at_that_is_not_a_past_time(tmp_path, s3, created_at):
    rcg, trust = _commons(tmp_path, s3)
    own, _, (result,) = _owner(tmp_path, s3, '24')
    _stamp_created_at(own, tmp_path / 'stamp.rcg', result['dataset_version_id'], created_at)
    with pytest.raises(ValidationError, match='created_at'):
        trust.register_from(own, result['dataset_version_id'], rcg)


def test_register_from_keeps_the_targets_created_at_when_it_already_holds_the_entry(tmp_path, s3, monkeypatch):
    rcg, trust = _commons(tmp_path, s3)
    own, _, (result,) = _owner(tmp_path, s3, '25')
    dvid = result['dataset_version_id']
    monkeypatch.setattr(cat_mod, '_utc_now_iso', lambda: '2026-03-01T00:00:00Z')
    trust.register(s3.conn('m/v25'), rcg)  # registered directly first
    _stamp_created_at(own, tmp_path / 'stamp.rcg', dvid, '2020-01-01T00:00:00Z')
    trust.register_from(own, dvid, rcg)
    assert _entries(rcg, tmp_path / 'r.rcg')[dvid]['user_meta']['created_at'] == '2026-03-01T00:00:00Z'


def test_a_custom_licence_carries_its_url_into_the_catalogue_entry(tmp_path, s3):
    own, owner, _ = _owner(tmp_path, s3)
    dvid = owner.publish(_grid(tmp_path, 'ref', license=REF, license_url=REF_URL), s3.conn('m/ref'), own)[
        'dataset_version_id'
    ]
    meta = _entries(own, tmp_path / 'r.rcg')[dvid]['user_meta']
    assert (meta['license'], meta['license_url']) == (REF, REF_URL)


# -- code review envlib-licence-code-2 (Fable) -------------------------------------------------------------


def test_a_deregister_whose_push_failed_is_finished_by_its_retry(tmp_path, s3, monkeypatch):
    rcg = s3.conn('cat/catalogue')
    cat = _cat(tmp_path, 'a', rcg)
    one = cat.publish(_grid(tmp_path, 'one'), s3.conn('m/one'), rcg)['dataset_version_id']
    two_ = cat.publish(_grid(tmp_path, 'two', version='2'), s3.conn('m/two'), rcg)['dataset_version_id']
    _failing_rcg_push(monkeypatch)
    with pytest.raises(RuntimeError, match='partially failed'):
        cat.deregister(one, rcg)
    assert sorted(_entries(rcg, tmp_path / 'r1.rcg')) == sorted([one, two_]), 'the removal never reached the remote'

    # the pending deletion is another call's change for any other write from this cache
    with pytest.raises(ValidationError, match=f'unpushed changes from an earlier call \\({one}\\)'):
        cat.publish(_grid(tmp_path, 'three', version='3'), s3.conn('m/three'), rcg)

    cat.deregister(one, rcg)  # the retry finishes it
    assert list(_entries(rcg, tmp_path / 'r2.rcg')) == [two_]
    assert _nothing_pending(rcg, cat._rcg_cache_path(rcg))


def test_an_unpushed_replacement_of_the_catalogue_refuses_every_write(tmp_path, s3):
    rcg, trust = _commons(tmp_path, s3)
    with ebooklet.open_rcg(rcg, trust._rcg_cache_path(rcg), flag='n'):
        pass  # opened for replacement, closed without a push
    with pytest.raises(ValidationError, match='a replacement of the whole catalogue'):
        trust.publish(_grid(tmp_path, 'open9', version='9'), s3.conn('m/open9'), rcg)
    assert _slot(rcg, tmp_path / 'r.rcg') == {'envlib_policy': {'licenses': 'open'}}
    assert len(_entries(rcg, tmp_path / 'r.rcg')) == 1


def test_an_unchanged_republish_is_a_no_op(tmp_path, s3, monkeypatch):
    """The retry fix must leave the true no-op alone: nothing pushed, modified_at kept."""
    rcg = s3.conn('cat/catalogue')
    cat = _cat(tmp_path, 'a', rcg)
    path = _grid(tmp_path, 'g')
    monkeypatch.setattr(cat_mod, '_utc_now_iso', lambda: '2026-01-01T00:00:00Z')
    dvid = cat.publish(path, s3.conn('m/g'), rcg)['dataset_version_id']
    monkeypatch.setattr(cat_mod, '_utc_now_iso', lambda: '2026-06-01T00:00:00Z')
    cat.publish(path, s3.conn('m/g'), rcg)
    assert _entries(rcg, tmp_path / 'r.rcg')[dvid]['user_meta']['modified_at'] == '2026-01-01T00:00:00Z'
