"""
Builds plans/licence/mutants.json (plan "The software for any licence, the commons open-only", Step 4).

Each mutant names the tests that must catch it; plans/licence/mutate.py counts a kill only when one of those fails.
"""

import json
import pathlib

R = pathlib.Path(__file__).resolve().parents[2]
P = 'envlib/tests/test_licence_policy.py'
L = 'envlib/tests/test_licences.py'
CAT = 'envlib/catalogue.py'


def t(f, *names):
    return [f'{f}::{n}' for n in names]


def e(file, old, new):
    return {'file': file, 'old': old, 'new': new}


SESSION_CHECK = (
    "            ## publish pushes nothing; _upsert_entry checks again under the catalogue's write lock.\n"
    "            _check_policy(self._read_policy(rcg_remote_conn), result['metadata'])\n"
)
REGISTER_CHECK = (
    "            result = _validate_dataset(eds, validate_cv=first_time)\n"
    "            _check_policy(self._read_policy(rcg_remote_conn), result['metadata'])\n"
    "            if _apply_derived_attrs(eds, result):\n"
)
UPSERT_CHECK = "            _check_policy(_parse_policy(rcg.get_metadata()), result['metadata'])\n"

M = [
    # -- the policy --
    (
        'the check dropped from _upsert_entry',
        [e(CAT, UPSERT_CHECK, '')],
        t(P, 'test_the_authoritative_check_under_the_lock_catches_what_the_session_check_did_not_see'),
    ),
    (
        'the check dropped from the publish session',
        [e(CAT, SESSION_CHECK, '            ## (mutant: no session check)\n')],
        t(
            P,
            'test_the_check_reads_the_sessions_attrs_not_a_stale_local_file',
            'test_the_policy_travels_to_another_client_and_refuses_a_publish_before_any_push',
        ),
    ),
    (
        'the check run only on a first registration',
        [
            e(
                CAT,
                REGISTER_CHECK,
                "            result = _validate_dataset(eds, validate_cv=first_time)\n"
                "            result['_first'] = first_time\n"
                "            if first_time:\n"
                "                _check_policy(self._read_policy(rcg_remote_conn), result['metadata'])\n"
                "            if _apply_derived_attrs(eds, result):\n",
            ),
            e(
                CAT,
                UPSERT_CHECK,
                "            if result.get('_first', True):\n"
                "                _check_policy(_parse_policy(rcg.get_metadata()), result['metadata'])\n",
            ),
        ],
        t(P, 'test_every_door_refuses_a_closed_licence'),
    ),
    (
        'an unknown policy read as any',
        [
            e(
                'envlib/policy.py',
                "    if unknown:\n        msg = f'{POLICY_KEY} has keys this envlib does not know: {unknown}'\n"
                "        raise PolicyError(msg)\n",
                '    if unknown:\n        return dict(DEFAULT)\n',
            ),
            e(
                'envlib/policy.py',
                "    if not isinstance(slot, dict):\n"
                "        msg = f'the catalogue metadata slot is a {type(slot).__name__}, not a dict'\n"
                "        raise PolicyError(msg)\n",
                '    if not isinstance(slot, dict):\n        return dict(DEFAULT)\n',
            ),
        ],
        t(P, 'test_an_unreadable_policy_refuses_writes_while_readers_and_deregister_still_work'),
    ),
    (
        'set_policy without its discard',
        [
            e(
                CAT,
                '                if result.failures:\n                    rcg.changes().discard()\n',
                '                if result.failures:\n',
            )
        ],
        t(P, 'test_a_failed_set_policy_push_leaves_nothing_pending_in_the_cache'),
    ),
    (
        'set_policy without its check of existing entries',
        [e(CAT, '                if closed:\n', '                if closed and False:\n')],
        t(P, 'test_set_policy_refuses_while_a_closed_entry_exists_and_any_removes_the_record'),
    ),
    (
        'set_policy creating a missing catalogue',
        [
            e(
                CAT,
                '            _remote_metadata(rcg_conn)\n        except ebooklet.RemoteMissingError as err:',
                '            pass\n        except ebooklet.RemoteMissingError as err:',
            )
        ],
        t(P, 'test_set_policy_never_creates_a_catalogue'),
    ),
    # -- license_is_open --
    (
        'license_is_open reading through the overlay',
        [
            e(
                'envlib/vocabularies/__init__.py',
                "    with open(BUNDLE_DIR / 'license.json', encoding='utf-8') as f:",
                "    with open(_vocab_path('license'), encoding='utf-8') as f:",
            )
        ],
        t(L, 'test_license_is_open_ignores_the_user_overlay'),
    ),
    (
        'license_is_open true for an unknown name',
        [
            e(
                'envlib/vocabularies/__init__.py',
                '    return isinstance(name, str) and name in _bundled_open_licences()',
                "    return isinstance(name, str) and (name in _bundled_open_licences() or name not in _names('license'))",
            )
        ],
        t(L, 'test_license_is_open_is_false_for_anything_but_a_curated_open_name'),
    ),
    # -- the grammar --
    (
        'match for fullmatch',
        [
            e(
                'envlib/vocabularies/__init__.py',
                '_LICENSE_REF_RE.fullmatch(value) is not None',
                '_LICENSE_REF_RE.match(value) is not None',
            )
        ],
        t(L, 'test_a_malformed_licence_ref_is_refused'),
    ),
    (
        'the grammar not rechecked under validate_cv=False',
        [
            e(
                'envlib/metadata.py',
                "                if field == 'license':\n                    _check_license_ref_grammar(value)\n",
                '',
            )
        ],
        t(L, 'test_the_grammar_is_rechecked_when_stored_values_are_trusted'),
    ),
    # -- license_url and set_license --
    (
        'the license_url rule dropped under validate_cv=False',
        [
            e(
                CAT,
                '        raise ValidationError(msg)\n    meta._check_license_url()\n\n    if ds.crs is None:',
                '        raise ValidationError(msg)\n    if validate_cv:\n        meta._check_license_url()\n\n    if ds.crs is None:',
            )
        ],
        t(L, 'test_the_license_url_rules_hold_whatever_validate_cv_is'),
    ),
    (
        'set_license not deleting license_url',
        [e(CAT, "        ds.attrs.pop('envlib_license_url', None)\n", '        pass\n')],
        t(L, 'test_set_license_moves_a_licence_ref_to_an_open_licence_and_back_keeping_the_id'),
    ),
    # -- register_from --
    (
        'register_from without its bucket/db_key check',
        [
            e(
                CAT,
                "        absent = [f for f in ('bucket', 'db_key', 'db_url') if not stored_conn.get(f)]",
                "        absent = [f for f in ('db_url',) if not stored_conn.get(f)]",
            )
        ],
        t(P, 'test_register_from_refuses_an_entry_without_bucket_and_db_key'),
    ),
    (
        'register_from with a fresh created_at',
        [e(CAT, "        created_at = (entry.get('user_meta') or {}).get('created_at')", '        created_at = None')],
        t(
            P,
            'test_register_from_copies_the_connection_and_created_at_and_keeps_the_id',
            'test_register_from_keeps_the_order_of_versions_migrated_out_of_order',
        ),
    ),
    (
        'register_from not refusing pending attrs',
        [
            e(
                CAT,
                '            pending = [key for _attrs, key, _value in _derived_attr_changes(eds, result)]',
                '            pending = []',
            )
        ],
        t(P, 'test_register_from_refuses_a_dataset_whose_attrs_still_need_writing'),
    ),
    # -- the lazy import --
    (
        'an eager import restored',
        [
            e(
                'envlib/__init__.py',
                'from envlib import policy, vocabularies\n',
                'from envlib import catalogue, policy, vocabularies  # noqa: F401\n',
            )
        ],
        t(L, 'test_the_policy_and_vocabulary_modules_import_without_cfdb'),
    ),
]

## Code review envlib-licence-code-1: the remedies' guarantees, and the guarantees both arms found untested.
M += [
    (
        'pending changes from an earlier call not refused',
        [e(CAT, '    if foreign or meta or replace:\n        what = ', '    if False:\n        what = ')],
        t(P, 'test_an_entry_left_pending_by_a_failed_push_never_rides_a_later_push'),
    ),
    (
        'a pending metadata edit not refused',
        [e(CAT, '    meta = rcg._journal.meta_pending', '    meta = False')],
        t(P, 'test_a_metadata_edit_left_by_an_interrupted_set_policy_refuses_every_write'),
    ),
    (
        'a retry of a failed write treated as a no-op',
        [e(CAT, 'and not conn_changed and not own_pending:', 'and not conn_changed:')],
        t(P, 'test_a_retry_of_the_same_failed_write_still_goes_through'),
    ),
    (
        'policy() reading the cache',
        [
            e(
                CAT,
                '            slot = _remote_metadata(_as_connection(rcg_remote_conn))',
                '            slot = self._read_policy_slot(rcg_remote_conn)',
            ),
            e(
                CAT,
                '    def policy(self, rcg_remote_conn) -> dict:',
                '    def _read_policy_slot(self, rcg_remote_conn):\n'
                '        rcg_conn = _as_connection(rcg_remote_conn)\n'
                "        with ebooklet.open_rcg(rcg_conn, self._rcg_cache_path(rcg_conn), flag='r') as rcg:\n"
                '            return rcg.get_metadata()\n\n'
                '    def policy(self, rcg_remote_conn) -> dict:',
            ),
        ],
        t(P, 'test_set_policy_recovers_a_replaced_catalogue_from_a_warm_cache'),
    ),
    (
        "set_policy comparing with the cache's slot",
        [
            e(
                CAT,
                '            slot = _remote_metadata(rcg_conn)  # again, now that the lock is held',
                '            slot = rcg.get_metadata()',
            )
        ],
        t(P, 'test_set_policy_recovers_a_replaced_catalogue_from_a_warm_cache'),
    ),
    (
        "set_policy's existence check through the cache",
        [
            e(
                CAT,
                '            _remote_metadata(rcg_conn)\n        except ebooklet.RemoteMissingError as err:',
                "            ebooklet.open_rcg(rcg_conn, cache_path, flag='r').close()\n"
                '        except ebooklet.RemoteMissingError as err:',
            )
        ],
        t(P, 'test_set_policy_refuses_a_deleted_catalogue_whatever_the_cache_holds'),
    ),
    (
        'a future created_at copied',
        [e(CAT, '            if stamp is None or stamp > limit:', '            if stamp is None:')],
        t(P, 'test_register_from_refuses_a_created_at_that_is_not_a_past_time'),
    ),
    (
        "the source's created_at beating the target's",
        [
            e(
                CAT,
                "            user_meta['created_at'] = existing_meta.get('created_at') or created_at or now",
                "            user_meta['created_at'] = created_at or existing_meta.get('created_at') or now",
            )
        ],
        t(P, 'test_register_from_keeps_the_targets_created_at_when_it_already_holds_the_entry'),
    ),
    (
        'register_from without its id check',
        [e(CAT, "        if result['dataset_version_id'] != dataset_version_id:", '        if False:')],
        t(P, 'test_register_from_refuses_a_source_entry_whose_dataset_is_another'),
    ),
    (
        'register_from checking only standard_name',
        [
            e(
                CAT,
                '            pending = [key for _attrs, key, _value in _derived_attr_changes(eds, result)]',
                "            pending = [k for _a, k, _v in _derived_attr_changes(eds, result) if k == 'standard_name']",
            )
        ],
        t(P, 'test_register_from_refuses_a_dataset_that_was_never_registered'),
    ),
    (
        'set_policy not discarding when the push raises',
        [
            e(
                CAT,
                '                except BaseException:\n                    rcg.changes().discard()\n                    raise',
                '                except BaseException:\n                    raise',
            )
        ],
        t(P, 'test_set_policy_discards_its_change_when_the_push_raises'),
    ),
    (
        "register's session check dropped",
        [
            e(
                CAT,
                "            result = _validate_dataset(eds, validate_cv=first_time)\n"
                "            _check_policy(self._read_policy(rcg_remote_conn), result['metadata'])\n"
                '            if _apply_derived_attrs(eds, result):',
                '            result = _validate_dataset(eds, validate_cv=first_time)\n            if _apply_derived_attrs(eds, result):',
            )
        ],
        t(P, 'test_a_refused_register_pushes_nothing_to_the_member'),
    ),
    (
        'license_url not written into the entry',
        [
            e(
                CAT,
                '        value = getattr(meta, f)\n        if value is not None:\n            user_meta[f] = value',
                "        value = getattr(meta, f)\n        if value is not None and f != 'license_url':\n            user_meta[f] = value",
            )
        ],
        t(P, 'test_a_custom_licence_carries_its_url_into_the_catalogue_entry'),
    ),
    (
        'an unknown value or a non-dict record read as any',
        [
            e(
                'envlib/policy.py',
                "    if not isinstance(record, dict):\n        msg = f'{POLICY_KEY} is a {type(record).__name__}, not a dict'\n"
                '        raise PolicyError(msg)\n',
                '    if not isinstance(record, dict):\n        return dict(DEFAULT)\n',
            ),
            e(
                'envlib/policy.py',
                "    licenses = record.get('licenses', 'any')\n    if licenses not in LICENSES:\n"
                "        msg = f'{POLICY_KEY}.licenses is {licenses!r}, not one of {LICENSES}'\n        raise PolicyError(msg)\n",
                "    licenses = record.get('licenses', 'any')\n    if licenses not in LICENSES:\n        return dict(DEFAULT)\n",
            ),
        ],
        t(P, 'test_an_unreadable_policy_refuses_writes_while_readers_and_deregister_still_work'),
    ),
    (
        'the submodules not lazy attributes',
        [
            e(
                'envlib/__init__.py',
                "    if name in _SUBMODULES:\n        return importlib.import_module(f'envlib.{name}')\n",
                '',
            )
        ],
        t(L, 'test_the_submodules_are_attributes_after_a_bare_import'),
    ),
    (
        "license_url's whitespace and control check dropped",
        [e('envlib/metadata.py', '    if len(v) > _LICENSE_URL_MAX or any(', '    if False and any(')],
        t(L, 'test_license_url_must_be_a_plain_http_url'),
    ),
    (
        "license_url's parse error not a ValidationError",
        [
            e(
                'envlib/metadata.py',
                "    except ValueError as err:\n        msg = f'license_url is not a URL",
                "    except KeyError as err:\n        msg = f'license_url is not a URL",
            )
        ],
        t(L, 'test_license_url_must_be_a_plain_http_url'),
    ),
    (
        'a non-string stored licence trusted',
        [e('envlib/metadata.py', '    if value is not None and not isinstance(value, str):\n', '    if False:\n')],
        t(L, 'test_a_licence_that_is_not_a_string_is_refused_even_when_stored_values_are_trusted'),
    ),
]

## Code review envlib-licence-code-2 (Fable): its surviving mutants, and one per fix.
M += [
    (
        'a pending deletion not refused',
        [
            e(
                CAT,
                "    pending = {c['key'] for c in changes.iter_changes()} | set(changes.pending_deletes)",
                "    pending = {c['key'] for c in changes.iter_changes()}",
            )
        ],
        t(P, 'test_a_deregister_whose_push_failed_is_finished_by_its_retry'),
    ),
    (
        "deregister's own key not exempted",
        [
            e(
                CAT,
                '            _refuse_pending(rcg, self._rcg_cache_path(rcg_conn), own_keys=(dataset_version_id,))\n            if dataset_version_id in rcg.changes().pending_deletes:',
                '            _refuse_pending(rcg, self._rcg_cache_path(rcg_conn))\n            if dataset_version_id in rcg.changes().pending_deletes:',
            )
        ],
        t(P, 'test_a_deregister_whose_push_failed_is_finished_by_its_retry'),
    ),
    (
        'a deregister retry not finished',
        [e(CAT, '            if dataset_version_id in rcg.changes().pending_deletes:', '            if False:')],
        t(P, 'test_a_deregister_whose_push_failed_is_finished_by_its_retry'),
    ),
    (
        'the no-op shortcut never taken',
        [e(CAT, '    return pending & set(own_keys)', '    return set(own_keys)')],
        t(P, 'test_an_unchanged_republish_is_a_no_op'),
    ),
    (
        'a pending replacement not refused',
        [e(CAT, '    replace = rcg._journal.replace_pending', '    replace = False')],
        t(P, 'test_an_unpushed_replacement_of_the_catalogue_refuses_every_write'),
    ),
]

out = []
for name, edits, tests in M:
    for ed in edits:
        n = (R / ed['file']).read_text().count(ed['old'])
        assert n == 1, (name, ed['file'], n)
    out.append({'name': name, 'edits': edits, 'tests': tests})
(R / 'plans' / 'licence' / 'mutants.json').write_text(json.dumps(out, indent=2) + '\n')
print(f'{len(out)} mutants')
