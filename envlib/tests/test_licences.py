"""Licences without a catalogue: the open flags, custom LicenseRef- licences, license_url, set_license.

Plan "The software for any licence, the commons open-only" (envlib/plans/licence-plan-1.md), Decisions 1 and 2.
"""

import json
import subprocess
import sys

import cfdb
import pytest

from envlib import Metadata, ValidationError, set_license, validate_dataset
from envlib import vocabularies as voc
from envlib.tests.conftest import GRID_META, build_grid

# The curated judgement against the Open Definition 2.1, pinned: a change to it must be deliberate (top risk 2:
# CC-BY-4.0 losing its flag would delist every commons dataset from an open-only API).
OPEN = {'CC-BY-4.0', 'CC-BY-SA-4.0', 'CC0-1.0', 'ODbL-1.0', 'CC-BY-3.0', 'CC-BY-SA-3.0'}
CLOSED = {'CC-BY-NC-4.0', 'CC-BY-NC-SA-4.0'}

REF = 'LicenseRef-acme-terms'
REF_URL = 'https://acme.example/data-terms'


def _meta(**overrides):
    kwargs = dict(GRID_META)
    kwargs.update(overrides)
    return Metadata(**kwargs)


# -- the vocabulary ------------------------------------------------------------------------------


def test_the_open_set_is_pinned():
    names = set(voc.list('license'))
    assert names == OPEN | CLOSED
    assert {n for n in names if voc.license_is_open(n)} == OPEN


def test_every_entry_carries_a_boolean_open_flag_and_none_is_a_licence_ref():
    with open(voc.BUNDLE_DIR / 'license.json', encoding='utf-8') as f:
        data = json.load(f)
    assert data['_meta']['open_definition'] == '2.1'
    for entry in data['entries']:
        assert isinstance(entry.get('open'), bool), entry['name']
        assert not entry['name'].lower().startswith('licenseref-'), entry['name']


def test_copernicus_is_gone():
    assert not voc.is_valid('license', 'Copernicus-1.0')


@pytest.mark.parametrize('value', [REF, 'cc-by-4.0', 'Copernicus-1.0', None, ['CC-BY-4.0'], 42, ''])
def test_license_is_open_is_false_for_anything_but_a_curated_open_name(value):
    assert voc.license_is_open(value) is False


def test_license_is_open_ignores_the_user_overlay(monkeypatch, tmp_path):
    with open(voc.BUNDLE_DIR / 'license.json', encoding='utf-8') as f:
        data = json.load(f)
    for entry in data['entries']:
        entry['open'] = True  # an overlay relabelling the NC licences as open
    (tmp_path / 'license.json').write_text(json.dumps(data))
    monkeypatch.setattr(voc, 'USER_DIR', tmp_path)
    voc.clear_cache()
    voc._bundled_open_licences.cache_clear()  # or a warm cache would pass whatever file is read
    try:
        assert voc._vocab_path('license') == tmp_path / 'license.json'  # the overlay is live for validation
        assert voc.license_is_open('CC-BY-NC-4.0') is False
    finally:
        voc.clear_cache()
        voc._bundled_open_licences.cache_clear()


# -- LicenseRef- -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    'value', [REF, 'LicenseRef-Proprietary', 'LicenseRef-23', 'LicenseRef-MIT-Style-1', 'LicenseRef-a.b']
)
def test_a_licence_ref_in_spdx_grammar_is_accepted_as_given(value):
    meta = _meta(license=value, license_url=REF_URL)
    assert meta.license == value
    assert voc.is_license_ref(value)


@pytest.mark.parametrize(
    'value',
    [
        'licenseref-acme',  # SPDX: the prefix is a case-sensitive literal
        'LICENSEREF-acme',
        'LicenseRef-',
        'LicenseRef-a_b',
        'LicenseRef-a b',
        'DocumentRef-x:LicenseRef-y',
        'LicenseRef-é',
    ],
)
def test_a_malformed_licence_ref_is_refused(value):
    with pytest.raises(ValidationError):
        _meta(license=value)


def test_surrounding_whitespace_and_a_trailing_newline_are_stripped_not_admitted_by_the_pattern():
    assert _meta(license=REF + '\n', license_url=REF_URL).license == REF
    assert not voc.is_license_ref(REF + '\n')


@pytest.mark.parametrize('stored', [['CC-BY-4.0'], 42, {'name': 'CC-BY-4.0'}])
def test_a_licence_that_is_not_a_string_is_refused_even_when_stored_values_are_trusted(stored):
    attrs = _meta().to_dict()
    attrs['envlib_license'] = stored
    with pytest.raises(ValidationError, match='license must be a str'):
        Metadata.from_attrs(attrs, validate_cv=False)


def test_the_grammar_is_rechecked_when_stored_values_are_trusted():
    attrs = _meta().to_dict()
    attrs['envlib_license'] = 'licenseref-acme'
    with pytest.raises(ValidationError, match='LicenseRef-'):
        Metadata.from_attrs(attrs, validate_cv=False)
    attrs['envlib_license'] = 'Some-Retired-Licence'  # vocabulary drift stays trusted
    assert Metadata.from_attrs(attrs, validate_cv=False).license == 'Some-Retired-Licence'


def test_a_closed_licence_validates_like_any_other(tmp_path):
    for i, licence in enumerate(sorted(CLOSED)):
        path = tmp_path / f'nc{i}.cfdb'
        build_grid(path, {'license': licence})
        assert validate_dataset(path)['metadata'].license == licence


# -- license_url --------------------------------------------------------------------------------


def test_a_licence_ref_needs_license_url():
    meta = _meta(license=REF)
    assert 'license_url' in meta.missing_fields()
    with pytest.raises(ValidationError, match='license_url'):
        meta.to_dict()
    assert _meta(license=REF, license_url=REF_URL).to_dict()['envlib_license_url'] == REF_URL


def test_license_url_beside_a_curated_licence_is_refused():
    with pytest.raises(ValidationError, match='license_url is only for'):
        _meta(license_url=REF_URL).to_dict()


@pytest.mark.parametrize(
    'url',
    [
        'ftp://acme.example/x',
        'acme.example/x',
        'https://u:p@acme.example/x',
        '',
        'https://acme.example/a\r\nX-Injected: 1',  # code review envlib-licence-code-1 (Fable)
        'https://acme.example/\x00',
        'https://acme.example/a b',
        'https://acme.example/a\tb',  # inside: surrounding whitespace is stripped, as for every field
        'http://[::1',
        'https://acme.example/' + 'a' * 2048,
    ],
)
def test_license_url_must_be_a_plain_http_url(url):
    with pytest.raises(ValidationError, match='license_url'):
        _meta(license=REF, license_url=url)


@pytest.mark.parametrize('validate_cv', [True, False])
def test_the_license_url_rules_hold_whatever_validate_cv_is(tmp_path, validate_cv):
    path = tmp_path / 'g.cfdb'
    build_grid(path)
    with cfdb.open_dataset(path, flag='w') as ds:
        ds.attrs['envlib_license_url'] = REF_URL  # beside CC-BY-4.0
    with pytest.raises(ValidationError, match='license_url is only for'):
        validate_dataset(path, validate_cv=validate_cv)
    with cfdb.open_dataset(path, flag='w') as ds:
        ds.attrs['envlib_license'] = REF
        del ds.attrs['envlib_license_url']
    with pytest.raises(ValidationError, match='license_url'):
        validate_dataset(path, validate_cv=validate_cv)


# -- set_license ---------------------------------------------------------------------------------


def test_set_license_moves_a_licence_ref_to_an_open_licence_and_back_keeping_the_id(tmp_path):
    path = tmp_path / 'g.cfdb'
    build_grid(path, {'license': REF, 'license_url': REF_URL})
    before = validate_dataset(path)['dataset_version_id']

    with cfdb.open_dataset(path, flag='w') as ds:
        set_license(ds, 'cc-by-4.0')
        assert ds.attrs['envlib_license'] == 'CC-BY-4.0'
        assert 'envlib_license_url' not in ds.attrs  # the stale URL is deleted, not left behind
    result = validate_dataset(path)
    assert result['metadata'].license == 'CC-BY-4.0'
    assert result['dataset_version_id'] == before

    with cfdb.open_dataset(path, flag='w') as ds:
        set_license(ds, REF, REF_URL)
    assert validate_dataset(path)['metadata'].license_url == REF_URL


def test_set_license_refuses_without_touching_the_attrs(tmp_path):
    path = tmp_path / 'g.cfdb'
    build_grid(path)
    with cfdb.open_dataset(path, flag='w') as ds:
        before = dict(ds.attrs.items())
        for args in ((REF,), ('CC-BY-4.0', REF_URL), ('Not-A-Licence',), (None,)):
            with pytest.raises(ValidationError):
                set_license(ds, *args)
        assert dict(ds.attrs.items()) == before


# -- the light import ----------------------------------------------------------------------------


def test_the_policy_and_vocabulary_modules_import_without_cfdb():
    """envlib-api's refresher must not import cfdb or pyproj (its test_api.py:738), and it uses these two."""
    code = (
        'import sys, envlib.policy, envlib.vocabularies; '
        'print(sorted(m for m in ("cfdb", "pyproj", "ebooklet", "shapely", "envlib.catalogue") if m in sys.modules))'
    )
    cmd = [sys.executable, '-c', code]  # this interpreter, a fixed command
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603
    assert out == '[]'


def test_the_submodules_are_attributes_after_a_bare_import():
    """Code review envlib-licence-code-1: the lazy __init__ dropped `envlib.catalogue` after `import envlib`."""
    code = 'import envlib; print(envlib.catalogue.PUBLIC_RCG_URL is not None, envlib.metadata.IDENTITY_FIELDS[0])'
    cmd = [sys.executable, '-c', code]  # this interpreter, a fixed command
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603
    assert out == 'True feature'


def test_the_package_names_still_resolve():
    import envlib  # noqa: PLC0415 - the lazy names are the point of the test

    for name in envlib.__all__:
        assert getattr(envlib, name) is not None, name
    with pytest.raises(AttributeError):
        envlib.no_such_name  # noqa: B018
