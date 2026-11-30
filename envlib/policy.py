"""A catalogue's declared policy: what a catalogue (an RCG) accepts.

The policy lives in the RCG's metadata slot as ``{'envlib_policy': {'licenses': 'open'}}``. Today it has one
rule, ``licenses``: ``'open'`` (only licences that envlib's vocabulary judges open under the Open Definition) or
``'any'`` (the default, and what an absent record means). envlib enforces it for every writer; envlib-api reads it
from its mirror of the catalogue.

Writers fail closed: a policy this envlib version doesn't understand (an unknown key or value, or a slot that
isn't a dict) refuses the write, so a newer rule is never silently ignored by an older writer. Readers of the
catalogue's entries never parse it.

This module imports nothing heavy (no cfdb, pyproj or shapely), so services that must stay light can use it.
"""

from __future__ import annotations

from envlib import vocabularies

POLICY_KEY = 'envlib_policy'
LICENSES = ('open', 'any')
DEFAULT = {'licenses': 'any'}


class PolicyError(ValueError):
    """The catalogue's policy record is not one this envlib version understands."""


def parse(slot) -> dict:
    """The policy an RCG metadata slot declares, as ``{'licenses': 'open' | 'any'}``.

    ``None``, or a dict without ``envlib_policy``, declares nothing (``'any'``). Raises :class:`PolicyError` on a
    record this version doesn't understand.
    """
    if slot is None:
        return dict(DEFAULT)
    if not isinstance(slot, dict):
        msg = f'the catalogue metadata slot is a {type(slot).__name__}, not a dict'
        raise PolicyError(msg)
    record = slot.get(POLICY_KEY)
    if record is None:
        return dict(DEFAULT)
    if not isinstance(record, dict):
        msg = f'{POLICY_KEY} is a {type(record).__name__}, not a dict'
        raise PolicyError(msg)
    unknown = sorted(set(record) - {'licenses'})
    if unknown:
        msg = f'{POLICY_KEY} has keys this envlib does not know: {unknown}'
        raise PolicyError(msg)
    licenses = record.get('licenses', 'any')
    if licenses not in LICENSES:
        msg = f'{POLICY_KEY}.licenses is {licenses!r}, not one of {LICENSES}'
        raise PolicyError(msg)
    return {'licenses': licenses}


def with_licenses(slot, licenses: str):
    """The metadata slot to store for ``licenses``, keeping any other keys; None when nothing is left.

    Raises :class:`PolicyError` if the current slot isn't understood, or ``licenses`` isn't one of
    :data:`LICENSES`.
    """
    if licenses not in LICENSES:
        msg = f'licenses must be one of {LICENSES}, not {licenses!r}'
        raise PolicyError(msg)
    parse(slot)  # refuse to rewrite a record we don't understand
    out = dict(slot or {})
    if licenses == 'any':
        out.pop(POLICY_KEY, None)
    else:
        out[POLICY_KEY] = {'licenses': licenses}
    return out or None


def licence_refusal(policy: dict, license) -> str | None:  # noqa: A002 - the field's own name
    """Why ``policy`` refuses a dataset under ``license``, or None when it accepts it."""
    if policy.get('licenses') == 'open' and not vocabularies.license_is_open(license):
        return (
            "this catalogue accepts open licences only (the Open Definition, as envlib's vocabulary judges it), "
            f'and {license!r} is not one'
        )
    return None
