"""envlib: a distributed database and catalogue for environmental data.

The package's names are imported lazily (PEP 562), so ``import envlib.vocabularies`` or ``import envlib.policy``
loads neither cfdb nor pyproj: a light service (envlib-api's refresher) can use them. ``from envlib import
Catalogue`` works as before; it imports ``envlib.catalogue`` on first use.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

from envlib import policy, vocabularies

if TYPE_CHECKING:  # pragma: no cover - static analysis only
    from envlib.catalogue import (
        QUERYABLE_FIELDS,
        Catalogue,
        DatasetRef,
        distinct_values,
        latest_per_dataset,
        match_entries,
        set_license,
        validate_dataset,
        version_key,
    )
    from envlib.metadata import (
        Metadata,
        PublishIntegrityError,
        ValidationError,
        canonical_station_point,
        compute_station_id,
    )

__version__ = '0.2.0'

_LAZY = {
    'QUERYABLE_FIELDS': 'envlib.catalogue',
    'Catalogue': 'envlib.catalogue',
    'DatasetRef': 'envlib.catalogue',
    'distinct_values': 'envlib.catalogue',
    'latest_per_dataset': 'envlib.catalogue',
    'match_entries': 'envlib.catalogue',
    'set_license': 'envlib.catalogue',
    'validate_dataset': 'envlib.catalogue',
    'version_key': 'envlib.catalogue',
    'Metadata': 'envlib.metadata',
    'PublishIntegrityError': 'envlib.metadata',
    'ValidationError': 'envlib.metadata',
    'canonical_station_point': 'envlib.metadata',
    'compute_station_id': 'envlib.metadata',
}

_SUBMODULES = ('catalogue', 'metadata')  # attributes of the package once imported; lazily, as before

__all__ = [
    'QUERYABLE_FIELDS',
    'Catalogue',
    'DatasetRef',
    'Metadata',
    'PublishIntegrityError',
    'ValidationError',
    'canonical_station_point',
    'compute_station_id',
    'distinct_values',
    'latest_per_dataset',
    'match_entries',
    'policy',
    'set_license',
    'validate_dataset',
    'version_key',
    'vocabularies',
]


def __getattr__(name):
    if name in _SUBMODULES:
        return importlib.import_module(f'envlib.{name}')
    module = _LAZY.get(name)
    if module is None:
        msg = f'module {__name__!r} has no attribute {name!r}'
        raise AttributeError(msg)
    value = getattr(importlib.import_module(module), name)
    globals()[name] = value  # later lookups skip __getattr__
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY) | set(_SUBMODULES))
