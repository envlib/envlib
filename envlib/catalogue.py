"""envlib Catalogue: RCG-backed dataset discovery, validation, publish/register/deregister.

The Catalogue wraps one or more ebooklet RemoteConnGroups (RCGs). Each RCG entry
is keyed by ``dataset_version_id`` and carries envlib's Identity/General/State/Provenance
metadata in ``user_meta`` (plain, unprefixed keys) plus the credential-free
member connection details. The cfdb file's ``ds.attrs`` (``envlib_``-prefixed)
is the authoritative metadata store; RCG entries are a derived index.
"""

from __future__ import annotations

import datetime
import os
import pathlib
import re
import tempfile
import urllib.parse
import warnings
from collections.abc import Iterable
from hashlib import blake2b

import cfdb
import ebooklet
import numpy as np
import pyproj
import shapely
import shapely.affinity

from envlib import policy as _policy
from envlib import vocabularies
from envlib.metadata import (
    GENERAL_FIELDS,
    IDENTITY_FIELDS,
    Metadata,
    PublishIntegrityError,
    ValidationError,
    compute_station_id,
)

# The public envlib commons catalogue (read-only, credential-less HTTPS; a
# custom domain fronting the hosting bucket, so the URL outlives any bucket
# move). The env var below overrides it (stand-ins, testing, mirrors).
PUBLIC_RCG_URL: str | None = 'https://b2.envlib.xyz/file/envlib/envlib-commons/catalogue'
PUBLIC_RCG_ENV_VAR = 'ENVLIB_PUBLIC_RCG_URL'
DEFAULT_CACHE_DIR = '~/.envlib/cache'
## How long deregister(delete_data=True) waits for a dataset's write lock: one healthy write session is 16-49 s
## (measured on the GDC and FENZ ingests, 2026-12-07), so 120 s covers one session ahead of it in the queue.
DEREGISTER_LOCK_TIMEOUT = 120

STATION_ID_VAR = 'station_id'

# "Argument not given" for publish()'s group_bytes: only a given value is
# forwarded, so ebooklet's own default applies otherwise.
_NOT_GIVEN = object()

# cfdb dataset types, grouped by the structure envlib cares about. Defined once because every
# check below used exact string equality against a single value, which is how a new dataset type
# silently skips a guard -- most dangerously _check_stations.
GRID_TYPES = ('grid', 'grid_forecast')
TS_TYPES = ('ts_ortho', 'ts_forecast')
FORECAST_TYPES = ('ts_forecast', 'grid_forecast')
FORECAST_REF_COORD = 'forecast_reference_time'
FORECAST_PERIOD_COORD = 'forecast_period'

_HEX24_RE = re.compile(r'[0-9a-f]{24}')
_CREATED_AT_SKEW = datetime.timedelta(minutes=5)  # register_from: clocks may differ this much
_FRACTION_RE = re.compile(r'(?<=:\d\d)\.(\d{1,5})(?!\d)')
_EPSG_4326 = pyproj.CRS.from_epsg(4326)
_FULL_CIRCLE_DEG = 360.0
_BBOX_LEN = 4  # w, s, e, n
_MAX_LAT = 90.0

QUERYABLE_FIELDS = frozenset(IDENTITY_FIELDS) | {'license', 'dataset_type', 'dataset_version_id', 'dataset_id'}


def _raise_on_push_failure(result, context: str):
    """ebooklet's push() returns a PushResult; result.failures maps failed
    keys to error strings (the pending changes are retained by ebooklet for
    retry). A partial failure must never pass silently: publish/deregister
    would claim success while the remote is not fully updated."""
    if result.failures:
        msg = (
            f'{context}: the push partially failed and the remote was NOT fully updated. '
            f'Failed keys: {result.failures}. The pending changes are retained - fix the '
            'cause (see the ebooklet operations guide, docs/ops.md, for the recovery '
            'recipes) and retry.'
        )
        raise RuntimeError(msg)


def _verify_remote_objects(member_conn: ebooklet.S3Connection) -> None:
    """Confirm the just-pushed remote's committed index matches the objects
    actually in the store, BEFORE the catalogue entry is written.

    A push can report success while some objects never durably landed (a
    2xx-without-persist), leaving the index referencing objects the store does
    not have - a silent over-claim that only surfaces later as a reader's
    RemoteIntegrityError. fsck lists the remote and compares it to the index; any
    mismatch means we must NOT advertise the dataset. Raises PublishIntegrityError
    (a plain re-run does NOT heal it - see the message)."""
    rep = ebooklet.fsck(member_conn, check_objects=True)
    problems = []
    if not rep.db_object_exists:
        problems.append('no db object was committed')
    if rep.claimed_but_missing:
        problems.append(f'{len(rep.claimed_but_missing)} referenced object(s) missing from the store')
    if rep.unmanifested_group_ids:
        problems.append(f'{len(rep.unmanifested_group_ids)} index group(s) absent from the manifest')
    if problems:
        raise PublishIntegrityError(
            f'refusing to register {member_conn.db_key!r}: the pushed remote is inconsistent '
            f'({"; ".join(problems)}). A plain re-run will NOT heal this - the push changelog is a '
            'timestamp diff (empty once the bad generation is committed) and a fresh rebuild raises '
            'UUIDMismatchError; recover by retracting the dataset (deregister with delete_data=True) '
            f'and doing a full republish. Missing sample: {list(rep.claimed_but_missing)[:10]}'
        )


def _public_rcg_url() -> str | None:
    return os.environ.get(PUBLIC_RCG_ENV_VAR) or PUBLIC_RCG_URL


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _dt64_to_iso(value) -> str:
    """numpy datetime64 (UTC by convention) -> ISO8601 Z string.

    Whole-second when there is no sub-second component, otherwise a fractional
    suffix with trailing zeros stripped. Sub-microsecond precision truncates.
    """
    micros = int(value.astype('datetime64[us]').astype('int64'))
    dt = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(microseconds=micros)
    if dt.microsecond == 0:
        return dt.strftime('%Y-%m-%dT%H:%M:%SZ')
    frac = f'{dt.microsecond:06d}'.rstrip('0')
    return dt.strftime('%Y-%m-%dT%H:%M:%S') + f'.{frac}Z'


def _pad_fraction(text: str) -> str:
    """Pad a 1-5 digit fractional second to 6 digits.

    `_dt64_to_iso` strips trailing zeros ('...00.5Z'), and Python 3.10's fromisoformat accepts
    only 3 or 6 fractional digits (plan review edr-api-plan-5).
    """
    return _FRACTION_RE.sub(lambda m: '.' + m.group(1).ljust(6, '0'), text, count=1)


def _parse_iso(value) -> datetime.datetime:
    """Parse an ISO8601 string (Z-suffixed or naive-as-UTC) or pass a datetime through."""
    if isinstance(value, datetime.datetime):
        dt = value
    else:
        dt = datetime.datetime.fromisoformat(_pad_fraction(str(value).replace('Z', '+00:00')))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def _as_connection(remote_conn) -> ebooklet.S3Connection:
    if isinstance(remote_conn, ebooklet.S3Connection):
        return remote_conn
    if isinstance(remote_conn, dict):
        return ebooklet.S3Connection(**remote_conn)
    if isinstance(remote_conn, str):
        return ebooklet.S3Connection(db_url=remote_conn)
    msg = f'remote_conn must be an ebooklet.S3Connection, dict, or URL str, not {type(remote_conn).__name__}.'
    raise TypeError(msg)


def _conn_cache_key(remote_conn) -> str:
    if isinstance(remote_conn, str):
        key = remote_conn
    else:
        conn = _as_connection(remote_conn)
        key = f'{conn.endpoint_url}|{conn.bucket}|{conn.db_key}|{conn.db_url}'
    return blake2b(key.encode('utf-8'), digest_size=8).hexdigest()


def _normalise_endpoint(url):
    """An endpoint URL compared as the same service: scheme and host lowercased, the scheme's default port
    (443, 80) and a trailing slash dropped."""
    if not url:
        return None
    parts = urllib.parse.urlsplit(str(url).strip())
    scheme, netloc = parts.scheme.lower(), parts.netloc.lower()
    default = {'https': ':443', 'http': ':80'}.get(scheme)
    if default and netloc.endswith(default):
        netloc = netloc[: -len(default)]
    return urllib.parse.urlunsplit((scheme, netloc, parts.path.rstrip('/'), '', ''))


def _remote_identity(remote_conn):
    """Where a member dataset's data lives: ``(endpoint, bucket, db_key)``, the endpoint normalised.

    THE one definition of "the same remote" in envlib: the re-point check and deregister's shared-target guard
    both use it, so they cannot drift apart. ``db_url`` is not part of it (a public URL can change while the data
    stays put). None when ``bucket`` or ``db_key`` is missing, which makes an entry not comparable.
    """
    conn = remote_conn if isinstance(remote_conn, dict) else _as_connection(remote_conn).to_dict()
    bucket, db_key = conn.get('bucket'), conn.get('db_key')
    if not bucket or not db_key:
        return None
    return (_normalise_endpoint(conn.get('endpoint_url')), bucket, db_key)


def _describe_remote(identity) -> str:
    endpoint, bucket, db_key = identity
    return f'{bucket}/{db_key} at {endpoint}'


def _check_repoint(where, dataset_version_id, stored_conn, member_conn, repoint, *, early=False):
    """Refuse a write that would move an existing entry to another remote, unless ``repoint`` asks for it.

    ``stored_conn`` is the entry's ``remote_conn`` (None or {} when the catalogue does not list the id yet). Called
    twice per write: ``early`` (before anything is written, from a read) and again under the catalogue write lock.
    Only the second one warns, so a moved or uncomparable entry is reported once. Its warnings name the caller's
    line: ``_check_repoint`` <- ``_upsert_entry`` <- ``publish``/``register``/``register_from`` <- caller.
    """
    if not stored_conn:
        return
    old = _remote_identity(stored_conn)
    new = _remote_identity(member_conn)
    if old is None:
        if not early:
            warnings.warn(
                f'{where}: the catalogue entry {dataset_version_id} was stored without a bucket or db_key, so its '
                'remote is not compared with this write; the entry now takes this remote.',
                UserWarning,
                stacklevel=4,
            )
        return
    if old == new:
        return
    if repoint:
        if not early:
            warnings.warn(
                f'{where}: re-pointing {dataset_version_id} from {_describe_remote(old)} to '
                f'{_describe_remote(new) if new else member_conn}. The old remote is left in place; its owner can '
                'retract it.',
                UserWarning,
                stacklevel=4,
            )
        return
    msg = (
        f'{where}: refusing to re-point {dataset_version_id}: the catalogue lists it at {_describe_remote(old)}, '
        f'not at {_describe_remote(new) if new else member_conn}. Pass repoint=True to move the entry (the old '
        'remote is left in place).'
    )
    raise ValidationError(msg)


def _refuse_repoint_early(where, dataset_version_id, stored_conn, member_conn, repoint):
    """The early re-point check, before anything is written (a separate name, so a test can remove it alone)."""
    _check_repoint(where, dataset_version_id, stored_conn, member_conn, repoint, early=True)


def _validate_data_url(db_url) -> str | None:
    """Validate a member db_url as a plain public http(s) URL for the catalogue entry.

    No userinfo (user:pass@) and no query string — a presigned URL's signature
    must never ride into the public catalogue. Returns None when db_url is None.
    """
    if db_url is None:
        return None
    parsed = urllib.parse.urlsplit(db_url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        msg = f'data_url must be a plain http(s) URL; got {db_url!r}.'
        raise ValidationError(msg)
    if parsed.username is not None or parsed.password is not None:
        msg = f'data_url must not carry userinfo (user:pass@); got {db_url!r}.'
        raise ValidationError(msg)
    if parsed.query:
        msg = f'data_url must not carry a query string (presigned URLs are not public URLs); got {db_url!r}.'
        raise ValidationError(msg)
    return db_url


###################################################
# bbox helpers (EPSG:4326, GeoJSON antimeridian convention: min_lon > max_lon
# means the box crosses 180°)


def _wrap_lon(lon: float) -> float:
    half_circle = _FULL_CIRCLE_DEG / 2
    wrapped = ((lon + half_circle) % _FULL_CIRCLE_DEG) - half_circle
    # keep the east edge at +180 rather than wrapping it to -180
    if wrapped == -half_circle and lon > 0:
        return half_circle
    return wrapped


def _wrap_lon_extent(west: float, east: float, x_step: float | None) -> tuple:
    """Wrap a native-geographic lon extent into [-180, 180] preserving crossing structure.

    A full-circle source (e.g. ERA5 cell centers 0..359.75 with 0.25 step)
    stores [-180, 180]; a regional 170..190 grid stores (170, -170) — the
    crossing convention — NOT the naive min/max of the wrapped corners.
    """
    span = east - west + (x_step or 0.0)
    if span >= _FULL_CIRCLE_DEG - 1e-9:
        return -180.0, 180.0
    w = _wrap_lon(west)
    e = _wrap_lon(east)
    return w, e


def _smallest_lon_arc(lons) -> tuple:
    """(west, east) of the shortest arc of longitude holding every value in `lons`.

    The arc is the circle minus its largest gap between neighbouring longitudes, taken on the
    longitudes normalised to [-180, 180), so 0..360 input and a station at exactly 180 are placed
    correctly. Each end comes back as the value given (a longitude within [-180, 180] unchanged).
    When the largest gap is the one across 180 (or ties with it), west <= east after the wrap;
    otherwise the arc crosses 180 (west > east, the GeoJSON convention).
    """
    normalised = {}
    for lon in lons:
        normalised.setdefault((float(lon) + 180.0) % 360.0 - 180.0, float(lon))
    ordered = sorted(normalised)
    if len(ordered) == 1:
        lon = normalised[ordered[0]]
        return lon, lon
    gap, i = max((ordered[k + 1] - ordered[k], k) for k in range(len(ordered) - 1))
    across_180 = ordered[0] + _FULL_CIRCLE_DEG - ordered[-1]
    if across_180 >= gap:
        return normalised[ordered[0]], normalised[ordered[-1]]
    return normalised[ordered[i + 1]], normalised[ordered[i]]


def _query_bbox(bbox) -> list:
    """A query bbox in envlib's convention, or ValueError.

    Accepts (west, south, east, north) with longitudes in -360..360, so 0..360 boxes work as they do
    in a ``geometry`` (code review edr-api-code-5): a box whose east lies up to 360 degrees east of
    its west, taken mod 360. A full-width box becomes -180..180; otherwise an edge outside
    [-180, 180] is wrapped into it, so west > east means the box crosses 180.
    """
    try:
        w, s, e, n = (float(v) for v in bbox)
    except (TypeError, ValueError) as err:
        msg = f'bbox must be four numbers (west, south, east, north); got {bbox!r}.'
        raise ValueError(msg) from err
    if not all(np.isfinite((w, s, e, n))):
        msg = f'bbox values must be finite; got {bbox!r}.'
        raise ValueError(msg)
    if not (-_MAX_LAT <= s <= n <= _MAX_LAT):
        msg = f'bbox latitudes must satisfy -90 <= south <= north <= 90; got {bbox!r}.'
        raise ValueError(msg)
    if abs(w) > _FULL_CIRCLE_DEG or abs(e) > _FULL_CIRCLE_DEG:
        msg = f'bbox longitudes must be within -360..360; got {bbox!r}.'
        raise ValueError(msg)
    width = e - w if w <= e else e - w + _FULL_CIRCLE_DEG
    if not (0.0 <= width <= _FULL_CIRCLE_DEG):
        msg = f'bbox: east must lie 0 to 360 degrees east of west; got {bbox!r}.'
        raise ValueError(msg)
    if width == _FULL_CIRCLE_DEG:
        return [-180.0, s, 180.0, n]
    half = _FULL_CIRCLE_DEG / 2
    return [_wrap_lon(w) if abs(w) > half else w, s, _wrap_lon(e) if abs(e) > half else e, n]


def _split_bbox(bbox) -> list:
    """Split an antimeridian-crossing bbox into 1-2 conventional boxes."""
    min_lon, min_lat, max_lon, max_lat = bbox
    if min_lon > max_lon:
        return [(min_lon, min_lat, 180.0, max_lat), (-180.0, min_lat, max_lon, max_lat)]
    return [(min_lon, min_lat, max_lon, max_lat)]


def _boxes_intersect(a, b) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _bbox_intersects(stored, query) -> bool:
    return any(_boxes_intersect(s, q) for s in _split_bbox(stored) for q in _split_bbox(query))


def _geometry_shifts(geometry) -> list:
    """The geometry and its copies 360 degrees east and west, so a geometry drawn in 0..360 (or
    -360..0) longitudes finds what its -180..180 twin finds (plan review edr-api-plan-5)."""
    return [geometry, *(shapely.affinity.translate(geometry, xoff=shift) for shift in (360.0, -360.0))]


def _geometry_intersects(stored, geometries) -> bool:
    """Whether a stored bbox intersects any of `geometries` (from _geometry_shifts)."""
    return any(shapely.box(*part).intersects(g) for part in _split_bbox(stored) for g in geometries)


_GEOD = pyproj.Geod(ellps='WGS84')


def _bbox_within_radius(stored, lon: float, lat: float, radius_km: float) -> bool:
    """Great-circle distance from a point to the nearest edge/corner of the bbox.

    Longitude candidates at ±360 handle proximity across the antimeridian
    (clamping in linear lon space alone would pick the wrong side).
    """
    for min_lon, min_lat, max_lon, max_lat in _split_bbox(stored):
        near_lat = min(max(lat, min_lat), max_lat)
        for cand in (lon, lon - 360.0, lon + 360.0):
            near_lon = min(max(cand, min_lon), max_lon)
            _, _, dist_m = _GEOD.inv(cand, lat, near_lon, near_lat)
            if dist_m <= radius_km * 1000.0:
                return True
    return False


###################################################
# Dataset validation + State Metadata extraction


def _coord_by_axis(ds, axis: str):
    for coord in ds.coords:
        ax = coord.axis
        if ax is not None and ax.value == axis:
            return coord
    return None


def _reproject_points(points, crs) -> list:
    if crs.equals(_EPSG_4326):
        return list(points)
    transformer = pyproj.Transformer.from_crs(crs, _EPSG_4326, always_xy=True)
    out = []
    for p in points:
        x, y = transformer.transform(p.x, p.y)
        out.append(shapely.Point(x, y))
    return out


# CF time-unit names -> numpy datetime64/timedelta64 unit codes. CF's canonical unit for
# forecast_period is seconds, but any of these is legal and producers use whatever matches
# their lead resolution.
#
# Bare 'm' is deliberately ABSENT: in CF/udunits it means metres, so accepting it as minutes
# would silently misread a lead by 60x. Producers must write 'min'.
#
# Month and year are absent because numpy refuses to add them to a datetime64[m] at all
# (UFuncTypeError) -- they are not fixed-length. Week IS fixed-length and numpy supports it;
# it is omitted only because no forecast product uses weekly leads, and the refusal is loud.
_CF_TIME_UNITS = {
    'second': 's', 'seconds': 's', 'sec': 's', 'secs': 's', 's': 's',
    'minute': 'm', 'minutes': 'm', 'min': 'm', 'mins': 'm',
    'hour': 'h', 'hours': 'h', 'hr': 'h', 'hrs': 'h', 'h': 'h',
    'day': 'D', 'days': 'D', 'd': 'D',
}


def _cf_unit_to_np(units: str) -> str:
    """Map a CF time-unit name to a numpy timedelta64 unit code."""
    key = str(units).strip().lower()
    if key not in _CF_TIME_UNITS:
        msg = (
            f'unsupported time unit {units!r}; expected one of '
            f'{sorted(set(_CF_TIME_UNITS))}.'
        )
        raise ValueError(msg)
    return _CF_TIME_UNITS[key]


def _forecast_time_range(ds) -> tuple:
    """
    VALID-time bounds for a forecast dataset: first init -> last init + longest lead.

    Valid rather than init range because these two fields feed exactly one consumer --
    _time_overlaps, behind Catalogue.query(start_date=, end_date=) -- and a user asking "does
    this cover my period?" means valid time. For measured data valid time IS observation time,
    so the catalogue stays semantically uniform. (Consequence: time_end sits in the future and
    corresponds to no coordinate value in the file; it is a bound, not an index.)

    WARNING -- the arithmetic below must NOT be written as `frt[-1] + lead.max()`. cfdb has no
    timedelta dtype, so forecast_period is a bare integer and numpy evaluates the sum in the
    DATETIME's storage unit: against a datetime64[m] axis that silently adds minutes instead of
    hours. The units attr is the only thing that says what a lead value means.
    """
    for name in (FORECAST_REF_COORD, FORECAST_PERIOD_COORD):
        if name not in ds.coord_names:
            msg = (
                f'{ds.dataset_type!r} datasets must have a {name!r} coordinate; '
                f'got {tuple(ds.coord_names)}.'
            )
            raise ValidationError(msg)

    frt = ds[FORECAST_REF_COORD]
    if frt.dtype.kind != 'M':
        msg = f'{FORECAST_REF_COORD!r} must be datetime64, not {frt.dtype.name!r}.'
        raise ValidationError(msg)
    frt_values = frt.data
    if len(frt_values) == 0:
        msg = f'{FORECAST_REF_COORD!r} must have at least one value.'
        raise ValidationError(msg)

    period = ds[FORECAST_PERIOD_COORD]
    period_values = period.data
    if len(period_values) == 0:
        msg = f'{FORECAST_PERIOD_COORD!r} must have at least one value.'
        raise ValidationError(msg)

    units = period.attrs.get('units')
    if not units:
        msg = (
            f'{FORECAST_PERIOD_COORD!r} must declare a CF "units" attribute (e.g. "h"). '
            f'Without it the lead time is a dimensionless integer and the valid-time range '
            f'cannot be computed.'
        )
        raise ValidationError(msg)

    ## Integer only. A float lead silently truncates through int() -- a 1.5 h lead becomes
    ## 1 h and the catalogue understates the range by 30 minutes with no warning. cfdb-vars
    ## declares this coordinate int32; a producer using the generic constructor can still
    ## make it float, so refuse loudly rather than round.
    if period_values.dtype.kind not in ('i', 'u'):
        msg = (
            f'{FORECAST_PERIOD_COORD!r} must be an integer dtype, not '
            f'{period_values.dtype.name!r}. A fractional lead cannot be represented exactly '
            f'against the {FORECAST_REF_COORD!r} axis and would be silently truncated.'
        )
        raise ValidationError(msg)

    try:
        np_unit = _cf_unit_to_np(units)
        min_lead = np.timedelta64(int(np.min(period_values)), np_unit)
        max_lead = np.timedelta64(int(np.max(period_values)), np_unit)
    except (TypeError, ValueError) as err:
        msg = f'could not interpret {FORECAST_PERIOD_COORD!r} units {units!r}: {err}'
        raise ValidationError(msg) from err

    ## BOTH ends come from the leads, not just the end. Using frt[0] alone was wrong in two
    ## ways: a negative lead (an assimilation window) INVERTED the range -- start > end, which
    ## _time_overlaps then answers nonsensically -- and a day-2-only product (leads 24-48 h)
    ## claimed a full extra day of coverage that does not exist in the file.
    return (
        _dt64_to_iso(frt_values[0] + min_lead),
        _dt64_to_iso(frt_values[-1] + max_lead),
    )


def _extract_state(ds, meta: Metadata) -> dict:
    """Extract State Metadata (bbox, time range, steps, dataset_type) from an open dataset."""
    dataset_type = ds.dataset_type
    crs = ds.crs

    if dataset_type in FORECAST_TYPES:
        time_start, time_end = _forecast_time_range(ds)
    else:
        time_coord = ds.get('time') if 'time' in ds.coord_names else None
        if time_coord is None or len(time_coord.data) == 0:
            msg = 'every envlib dataset must have a time coordinate with at least one value.'
            raise ValidationError(msg)
        if time_coord.dtype.kind != 'M':
            msg = f'the time coordinate must be datetime64, not {time_coord.dtype.name!r}.'
            raise ValidationError(msg)
        time_values = time_coord.data
        time_start = _dt64_to_iso(time_values[0])
        time_end = _dt64_to_iso(time_values[-1])

    state: dict = {
        'dataset_type': dataset_type,
        'time_start': time_start,
        'time_end': time_end,
    }

    x_step = y_step = None
    bounds_crs = crs  # the CRS of west/south/east/north below (stations are reprojected first)
    ## Both grid types: the else-branch below assumes a station geometry coordinate, so exact
    ## equality here would route grid_forecast into it and fail with a message about ts_ortho.
    if dataset_type in GRID_TYPES:
        x_coord = _coord_by_axis(ds, 'x')
        y_coord = _coord_by_axis(ds, 'y')
        if x_coord is None or y_coord is None:
            msg = 'grid datasets must have x and y axis coordinates (set via create.crs.from_user_input).'
            raise ValidationError(msg)
        x_data = x_coord.data
        y_data = y_coord.data
        if len(x_data) == 0 or len(y_data) == 0:
            msg = 'grid x/y coordinates must be non-empty.'
            raise ValidationError(msg)
        west, east = float(x_data.min()), float(x_data.max())
        south, north = float(y_data.min()), float(y_data.max())
        if x_coord.step is not None:
            x_step = float(x_coord.step)
        if y_coord.step is not None:
            y_step = float(y_coord.step)
    else:
        geom_coord = _geometry_coord(ds)
        points = geom_coord.data
        if len(points) == 0:
            msg = f'{dataset_type} datasets must have at least one station point.'
            raise ValidationError(msg)
        ## The stations in EPSG:4326 whatever their CRS (as their ids are derived), then the
        ## shortest arc of longitude holding them, crossing 180 when that is shorter: min/max gave a
        ## 350-degree box for Canterbury plus the Chathams (plan review edr-api-plan-5), and the
        ## arc must not depend on the CRS (code review edr-api-code-5).
        stations_4326 = _reproject_points(points, crs)
        west, east = _smallest_lon_arc([p.x for p in stations_4326])
        ys = [p.y for p in stations_4326]
        south, north = float(min(ys)), float(max(ys))
        bounds_crs = _EPSG_4326

    if bounds_crs.is_geographic:
        # native-geographic source: transform_bounds is an identity no-op for
        # longitude conventions, so apply envlib's own structure-preserving
        # wrap (0-360 grids -> [-180, 180] / the crossing convention).
        if not bounds_crs.equals(_EPSG_4326):
            transformer = pyproj.Transformer.from_crs(crs, _EPSG_4326, always_xy=True)
            west, south, east, north = transformer.transform_bounds(west, south, east, north, densify_pts=21)
        min_lon, max_lon = _wrap_lon_extent(west, east, x_step)
        min_lat, max_lat = south, north
    else:
        transformer = pyproj.Transformer.from_crs(crs, _EPSG_4326, always_xy=True)
        min_lon, min_lat, max_lon, max_lat = transformer.transform_bounds(west, south, east, north, densify_pts=21)

    state['bbox'] = [min_lon, min_lat, max_lon, max_lat]
    if x_step is not None:
        state['x_step'] = x_step
    if y_step is not None:
        state['y_step'] = y_step

    # identity cross-checks that involve state
    if dataset_type in TS_TYPES and meta.spatial_resolution != 'point':
        msg = f"{dataset_type} datasets must use spatial_resolution='point'."
        raise ValidationError(msg)

    ## dataset_type is STATE metadata, not identity -- it is not one of the 11 hashed fields,
    ## so it cannot distinguish two datasets on its own. method IS an identity field and the
    ## vocabulary already carries 'forecast', so requiring it here is what stops a forecast
    ## dataset from hashing to the same dataset_version_id as its measured counterpart.
    ## (It does NOT separate ts_forecast from grid_forecast -- that is handled at the write
    ## path, in Catalogue._upsert_entry.)
    if dataset_type in FORECAST_TYPES and meta.method != 'forecast':
        msg = (
            f"{dataset_type} datasets must use method='forecast' (got {meta.method!r}); "
            f"otherwise a forecast dataset and its measured counterpart collide on "
            f"dataset_version_id."
        )
        raise ValidationError(msg)
    return state


def _geometry_coord(ds):
    coord = _coord_by_axis(ds, 'xy')
    if coord is None:
        msg = (
            f"{ds.dataset_type} datasets must have a point geometry coordinate with the 'xy' "
            'axis (create.coord.point + create.crs.from_user_input(xy_coord=...)).'
        )
        raise ValidationError(msg)
    if coord.dtype.kind != 'G':
        msg = f'the xy coordinate {coord.name!r} is not a geometry coordinate.'
        raise ValidationError(msg)
    return coord


def _check_stations(ds):
    """ts_ortho / ts_forecast: station_id must exist and match recomputation from the stored geometry."""
    geom_coord = _geometry_coord(ds)
    if STATION_ID_VAR not in ds.data_var_names:
        msg = f'{ds.dataset_type} datasets must carry a {STATION_ID_VAR!r} station attribute variable (shape (geometry,)).'
        raise ValidationError(msg)
    sid_var = ds[STATION_ID_VAR]
    if tuple(sid_var.coord_names) != (geom_coord.name,):
        msg = (
            f'{STATION_ID_VAR!r} must be aligned to the geometry coordinate '
            f'({geom_coord.name!r},); got {tuple(sid_var.coord_names)}.'
        )
        raise ValidationError(msg)
    points = _reproject_points(geom_coord.data, ds.crs)
    expected = [compute_station_id(p) for p in points]
    stored = [str(v) for v in sid_var.data]
    if stored != expected:
        first_bad = next(i for i, (s, e) in enumerate(zip(stored, expected, strict=True)) if s != e)
        bad_point = points[first_bad]
        msg = (
            f'{STATION_ID_VAR!r} values do not match the envlib derivation (first mismatch at index '
            f'{first_bad}: stored {stored[first_bad]!r}, derived {expected[first_bad]!r} from the '
            f'STORED geometry ({bad_point.x}, {bad_point.y})). The stored GEOMETRY is the usual '
            f'culprit here, not the id: a store may re-round a point as it writes it (cfdb encodes '
            f'point coordinates at 5 decimal places), so a point that derived the stored id before '
            f'the write no longer derives it after. Pass station points through '
            f'envlib.canonical_station_point BEFORE writing them to the geometry coordinate, so '
            f'what is stored is already canonical and the round-trip is stable.'
        )
        raise ValidationError(msg)


def _decide_standard_name(ds, meta: Metadata) -> dict:
    """Decide the standard_name action for the primary variable (never writes).

    Returns {'action': 'keep'|'populate'|'absent'|'uncurated', 'value': str|None}.
    """
    dv = ds[meta.variable]
    current = dv.attrs.get('standard_name')
    if current is not None:
        if not vocabularies.is_valid('standard_name', current):
            msg = f'standard_name {current!r} on {meta.variable!r} is not a valid CF standard name.'
            raise ValidationError(msg)
        return {'action': 'keep', 'value': current}
    try:
        candidates = vocabularies.get_cf_standard_names(meta.variable, meta.feature)
    except ValueError:
        candidates = None  # variable/feature not in the current vocabulary (drift) -> treat as uncurated
    if candidates is None:
        warnings.warn(
            f'({meta.variable!r}, {meta.feature!r}) has no curated CF standard_name mapping yet; '
            f'standard_name left unset. Set it explicitly if a CF name applies.',
            stacklevel=3,
        )
        return {'action': 'uncurated', 'value': None}
    if not candidates:
        return {'action': 'absent', 'value': None}  # curated: no applicable standard name
    return {'action': 'populate', 'value': candidates[0]}


def _validate_dataset(ds, *, validate_cv: bool) -> dict:
    """Validate an open cfdb file against envlib requirements; extract everything.

    Returns {'metadata', 'dataset_version_id', 'dataset_id', 'state', 'standard_name'}.
    Raises ValidationError on any failure. Never modifies the dataset.
    """
    meta = Metadata.from_attrs(ds.attrs, validate_cv=validate_cv)
    missing = meta.missing_fields()
    if missing:
        msg = f'dataset attrs are missing required envlib metadata fields: {missing}.'
        raise ValidationError(msg)
    meta._check_license_url()

    if ds.crs is None:
        msg = 'every envlib dataset must have a CRS (ds.create.crs.from_user_input(...)).'
        raise ValidationError(msg)

    if meta.variable not in ds.data_var_names:
        msg = (
            f'the primary data variable must be named after Metadata.variable '
            f'({meta.variable!r}); data variables present: {list(ds.data_var_names)}.'
        )
        raise ValidationError(msg)
    dv = ds[meta.variable]
    units = dv.attrs.get('units') or dv.units
    if not units:
        msg = f'the primary data variable {meta.variable!r} must carry a units attribute.'
        raise ValidationError(msg)

    ancillary = dv.attrs.get('ancillary_variables')
    if ancillary:
        for name in str(ancillary).split():
            if name not in ds.data_var_names:
                msg = f'declared ancillary variable {name!r} is not a data variable in the dataset.'
                raise ValidationError(msg)

    ## Both ts types. This is the guard the forecast<->measured join depends on: it verifies
    ## each station_id is reproducible from the geometry stored beside it, and that join is
    ## nothing but those two hashes colliding at 5 dp.
    if ds.dataset_type in TS_TYPES:
        _check_stations(ds)

    state = _extract_state(ds, meta)
    standard_name = _decide_standard_name(ds, meta)

    return {
        'metadata': meta,
        'dataset_version_id': meta.dataset_version_id,
        'dataset_id': meta.dataset_id,
        'state': state,
        'standard_name': standard_name,
    }


def _derived_attr_changes(ds, result: dict) -> list:
    """The derived attrs a registration would write: ``[(attrs, key, value), ...]``, empty when none.

    The self-identification ids and the auto-populated standard_name. Reads only, so it also serves a
    read-only session (``register_from``), which must refuse rather than write.
    """
    changes = []
    meta = result['metadata']
    id_attrs = (
        ('envlib_dataset_version_id', result['dataset_version_id']),
        ('envlib_dataset_id', result['dataset_id']),
    )
    for key, value in id_attrs:
        if ds.attrs.get(key) != value:
            changes.append((ds.attrs, key, value))
    sn = result['standard_name']
    if sn['action'] == 'populate':
        dv = ds[meta.variable]
        if dv.attrs.get('standard_name') != sn['value']:
            changes.append((dv.attrs, 'standard_name', sn['value']))
    return changes


def _apply_derived_attrs(ds, result: dict) -> bool:
    """Write self-identification ids + the auto-populated standard_name. Returns True if anything changed."""
    changes = _derived_attr_changes(ds, result)
    for attrs, key, value in changes:
        attrs[key] = value
    return bool(changes)


def _parse_policy(slot) -> dict:
    """The catalogue's policy from its metadata slot, a ValidationError when this envlib doesn't understand it."""
    try:
        return _policy.parse(slot)
    except _policy.PolicyError as err:
        msg = f"this envlib does not understand the catalogue's policy ({err}); upgrade envlib before writing to it."
        raise ValidationError(msg) from err


def _check_policy(policy: dict, meta: Metadata):
    """Refuse a dataset the catalogue's policy does not accept. One helper for every place it is checked."""
    if policy.get('licenses') == 'any':
        return
    why = _policy.licence_refusal(policy, meta.license)
    if why is not None:
        msg = f'refused by the catalogue: {why}.'
        raise ValidationError(msg)


def _remote_entry(rcg_conn, key):
    """An entry as the REMOTE catalogue lists it, through a cold read-only open of a throwaway cache (None if the
    catalogue or the entry does not exist).

    For a key this client's cache holds as an unpushed write (a push that failed): ``rcg.get`` returns that
    write, not what the catalogue lists, so the re-point check and a retraction's target come from here instead.
    """
    with tempfile.TemporaryDirectory(prefix='envlib-entry-') as tmp:
        try:
            with ebooklet.open_rcg(rcg_conn, pathlib.Path(tmp) / 'remote.rcg', flag='r') as rcg:
                return rcg.get(key)
        except ebooklet.RemoteMissingError:
            return None


def _locked_out_message(target_conn, lock, lock_timeout) -> str:
    """deregister's refusal when the dataset stayed locked: each ticket with its age, and the exact call that
    breaks a crashed writer's ticket (ebooklet's break_other_locks is on the WRITE SESSION, and by default breaks
    only tickets older than 2 hours, so the call names a cutoff)."""
    now = datetime.datetime.now(datetime.timezone.utc)
    others = lock.other_locks()
    described = []
    newest = None
    for lock_id, info in sorted(others.items()):
        stamp = info.get('upload_timestamp')
        if stamp is not None:
            newest = stamp if newest is None or stamp > newest else newest
            described.append(f'{lock_id} ({(now - stamp).total_seconds():.0f} s old)')
        else:
            described.append(lock_id)
    cutoff = newest.isoformat() if newest is not None else '<a time after the ticket was written>'
    return (
        f'deregister: the dataset {target_conn.get("db_key")!r} stayed locked for {lock_timeout} s by lock tickets '
        f'{", ".join(described) or "(none listed now)"}; nothing was deleted. Retry once it is free. If a ticket '
        "belongs to a writer that crashed, break it with the dataset's connection and write keys: "
        f"ebooklet.S3Connection(...).open('w').break_other_locks(timestamp={cutoff!r}), which removes the "
        'tickets written at or before that time; make sure no writer is live first.'
    )


def _remote_metadata(rcg_conn):
    """The catalogue's metadata slot as the REMOTE holds it, through a cold read-only open of a throwaway cache.

    A warm cache keeps a slot the remote no longer has (ebooklet refreshes the local slot only from a newer
    remote section, never from its absence), and a warm cache opens a catalogue that was deleted. Raises
    ``ebooklet.RemoteMissingError`` when the catalogue does not exist.
    """
    with tempfile.TemporaryDirectory(prefix='envlib-policy-') as tmp:
        with ebooklet.open_rcg(rcg_conn, pathlib.Path(tmp) / 'remote.rcg', flag='r') as rcg:
            return rcg.get_metadata()


def _refuse_pending(rcg, cache_path, own_keys=()):
    """Refuse to push a catalogue whose cache holds unpushed changes from an earlier call.

    A push sends everything pending in the cache, so a change left by an earlier failed push (an entry the
    policy never judged) or by an interrupted ``set_policy`` (a metadata edit) would otherwise ride along.
    ``own_keys`` are the keys this call writes: a retry of the same write is fine. Returns those of them that
    are pending, which the caller must push even if the entry looks unchanged.
    """
    changes = rcg.changes()
    pending = {c['key'] for c in changes.iter_changes()} | set(changes.pending_deletes)
    foreign = sorted(k for k in pending if k not in own_keys)
    ## ebooklet records an unpushed metadata edit, and an unpushed replacement of the whole catalogue (a flag='n'
    ## open), only on its journal; read them directly, so a rename fails loudly
    meta = rcg._journal.meta_pending
    replace = rcg._journal.replace_pending
    if foreign or meta or replace:
        what = ', '.join(
            [
                *foreign[:5],
                *(['the catalogue metadata'] if meta else []),
                *(['a replacement of the whole catalogue'] if replace else []),
            ]
        )
        retry = 'Retry that call (a publish, register or deregister), or discard' if foreign else 'Discard'
        msg = (
            f'this catalogue cache holds unpushed changes from an earlier call ({what}). {retry} them '
            f"(ebooklet.open_rcg(conn, {str(cache_path)!r}, flag='w') then .changes().discard()), or delete that "
            'cache file.'
        )
        raise ValidationError(msg)
    return pending & set(own_keys)


def set_license(ds, license: str, license_url: str | None = None):  # noqa: A002 - the field's own name
    """Change a dataset's licence in place, on a dataset open for writing.

    Validates the new licence like any ``Metadata`` setter, writes ``envlib_license``, and writes or DELETES
    ``envlib_license_url``. That is why the docs use this rather than ``ds.attrs.update(meta.to_dict())``:
    ``to_dict()`` omits an unset field and ``update`` never deletes, so a custom licence's old URL would stay.
    ``license`` is not an identity field, so the dataset keeps its ``dataset_version_id``. Push (an
    ``EDataset``), then re-register it, for catalogue entries to follow.

    Args:
        ds (cfdb.Dataset | cfdb.EDataset): an open dataset (``flag='w'``) carrying envlib metadata.
        license: a curated licence (``envlib.vocabularies.list('license')``) or ``LicenseRef-<idstring>``.
        license_url: the URL of a ``LicenseRef-`` licence's terms; required with one, refused otherwise.
    """
    meta = Metadata.from_attrs(ds.attrs, validate_cv=False)
    meta.license = license
    meta.license_url = license_url
    missing = [f for f in ('license', 'license_url') if f in meta.missing_fields()]
    if missing:
        msg = f'set_license: missing {missing}.'
        raise ValidationError(msg)
    meta._check_license_url()
    ds.attrs['envlib_license'] = meta.license
    if meta.license_url is None:
        ds.attrs.pop('envlib_license_url', None)
    else:
        ds.attrs['envlib_license_url'] = meta.license_url


###################################################
# Public validation (no catalogue, no remote)


def validate_dataset(dataset, *, validate_cv: bool = True) -> dict:
    """Validate a cfdb dataset against envlib's requirements. No RCG, no S3, no network.

    This is the catalogue's own validation, exposed for producers that build envlib-shaped
    datasets WITHOUT publishing them to a commons -- a private ``EDataset`` archive, say. Every
    structural guard the catalogue applies lives in :func:`_validate_dataset`, so a dataset that
    never reaches :meth:`Catalogue.publish` would otherwise never be checked at all: the
    ``method``/``dataset_type`` cross-checks, the time-range extraction, and -- the one that
    usually matters -- ``_check_stations``, which recomputes every ``station_id`` from the
    geometry stored beside it.

    ``Catalogue`` cannot serve that need: constructing one requires a public RCG and performs a
    network refresh, neither of which a local build has or wants.

    Args:
        dataset (str | pathlib.Path | cfdb.Dataset | cfdb.EDataset): a path to a local cfdb file,
            or an ALREADY-OPEN cfdb ``Dataset``/``EDataset``.
            Prefer passing the open object when you have one -- reopening a file that is linked
            to a remote starts a second session against it, and for an ``EDataset`` the open
            object also pulls transparently, so extents are read from the whole dataset rather
            than from whatever chunks happen to be local.
        validate_cv: check controlled-vocabulary membership. Leave True for a first validation;
            False re-reads already-registered metadata without re-checking vocabularies (the
            validation-on-change-only rule -- vocabulary drift must never orphan a dataset that
            was valid when it was written).

    Returns:
        ``{'metadata', 'dataset_version_id', 'dataset_id', 'state', 'standard_name'}``.

    Raises:
        ValidationError: on any failure. Never modifies the dataset.
    """
    if isinstance(dataset, (str, os.PathLike)):
        with cfdb.open_dataset(str(dataset)) as ds:
            return _validate_dataset(ds, validate_cv=validate_cv)
    return _validate_dataset(dataset, validate_cv=validate_cv)


###################################################
# DatasetRef


class DatasetRef:
    """A catalogue entry: one dataset version's metadata, plus how to open its cfdb file."""

    def __init__(self, dataset_version_id: str, entry: dict, cache_dir: pathlib.Path):
        self._dataset_id = dataset_version_id
        self._entry = entry
        self._cache_dir = cache_dir

    @property
    def metadata(self) -> dict:
        """The full envlib metadata dict stored in the catalogue entry."""
        return dict(self._entry.get('user_meta') or {})

    @property
    def entry(self) -> dict:
        """The raw RCG entry (entry schema v1: remote_conn, remote_meta, user_meta, ...)."""
        return self._entry

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)
        user_meta = self._entry.get('user_meta') or {}
        if name in user_meta:
            return user_meta[name]
        msg = f'{type(self).__name__} has no attribute or metadata field {name!r}.'
        raise AttributeError(msg)

    def __repr__(self):
        return repr(self.metadata)

    def open(self, file_path=None, access_key_id=None, access_key=None):
        """Open this dataset version's cfdb file as a read-only EDataset.

        Entries never store credentials. Public-HTTPS datasets open via their
        ``data_url`` with no credentials; for private buckets inject
        ``access_key_id``/``access_key``. Only inject credentials for entries
        whose endpoint/bucket you trust — injected keys sign requests against
        the entry's stored endpoint.
        """
        conn_dict = dict(self._entry.get('remote_conn') or {})
        if access_key_id is not None or access_key is not None:
            conn_dict['access_key_id'] = access_key_id
            conn_dict['access_key'] = access_key
        elif not conn_dict.get('db_url'):
            msg = (
                'this entry has no public db_url; the dataset lives on a private bucket — '
                'inject access_key_id/access_key to open it.'
            )
            raise ValidationError(msg)
        else:
            # url-only read session; drop the S3 fields so no signing is attempted
            conn_dict = {'db_url': conn_dict['db_url']}
        conn = ebooklet.S3Connection(**conn_dict)
        if file_path is None:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            file_path = self._cache_dir / f'{self._dataset_id}.cfdb'
        return cfdb.open_edataset(conn, file_path, flag='r')


###################################################
# Catalogue


class Catalogue:
    """RCG-backed catalogue of envlib datasets.

    ``Catalogue()`` connects to the public envlib RCG (read-only). Pass
    ``remotes=[...]`` (S3Connection | dict | URL str) to use your own RCGs —
    this replaces the public default unless ``include_public=True``.

    The catalogue snapshots all entries at construction; call :meth:`refresh`
    to re-pull after new registrations. When a remote is unreachable and a
    previously pulled local index exists, the catalogue degrades to the cached
    copy (with a warning) instead of failing.

    Example:
        >>> cat = Catalogue(remotes=['https://s3.example.com/bucket/catalogue.rcg'])
        >>> cat.variables
        ['streamflow', 'temperature']
        >>> refs = cat.query(variable='temperature', feature='atmosphere')
        >>> ds = refs[0].open()
    """

    def __init__(self, remotes=None, cache: str = DEFAULT_CACHE_DIR, *, include_public: bool = False):
        self._cache_dir = pathlib.Path(cache).expanduser()
        self._cache_dir.mkdir(parents=True, exist_ok=True)

        sources = []
        if remotes is None:
            public = _public_rcg_url()
            if public is None:
                msg = (
                    'no public envlib RCG is configured — pass remotes=[...] '
                    f'or set the {PUBLIC_RCG_ENV_VAR} environment variable.'
                )
                raise ValueError(msg)
            sources.append(public)
        else:
            if isinstance(remotes, (ebooklet.S3Connection, str, dict)):
                remotes = [remotes]
            sources.extend(remotes)
            if include_public:
                public = _public_rcg_url()
                if public is None:
                    msg = f'include_public=True but no public RCG is configured ({PUBLIC_RCG_ENV_VAR}).'
                    raise ValueError(msg)
                sources.append(public)
        self._sources = sources
        self._entries: dict = {}
        self.refresh()

    # -- index management ----------------------------------------------------

    def _rcg_cache_path(self, source) -> pathlib.Path:
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        return self._cache_dir / f'{_conn_cache_key(source)}.rcg'

    def refresh(self):
        """Re-pull the RCG index from all configured remotes."""
        entries: dict = {}
        for source in self._sources:
            path = self._rcg_cache_path(source)
            try:
                # offline='auto': ebooklet falls back to the cached local index
                # (with its own UserWarning) ONLY on transport-level
                # unreachability. Everything else raises typed: a broken store
                # (RemoteIntegrityError), an incompatible format
                # (UnsupportedFormatError - pre-0.10 this was silently
                # mislabeled "not readable yet" by a blanket ValueError catch),
                # and unreachable-with-no-cache (OfflineError) all propagate.
                with ebooklet.open_rcg(source, path, flag='r', offline='auto') as rcg:
                    source_entries = {k: v for k, v in rcg.items() if _HEX24_RE.fullmatch(str(k))}
            except ebooklet.UUIDMismatchError as err:
                # The local cache identifies a DIFFERENT database than the
                # remote - the remote was likely deleted and recreated.
                # Distinct from the bootstrap case: the fix is deleting the
                # stale cache file, so say so instead of a generic warning.
                warnings.warn(
                    f'RCG source identity mismatch ({err}); the remote was likely deleted and '
                    f'recreated. Delete the stale cache at {path} to adopt the new remote. '
                    'Treating this source as empty for now.',
                    stacklevel=2,
                )
                source_entries = {}
            except ebooklet.RemoteMissingError as err:
                # The RCG does not exist on the remote yet (and no local copy
                # exists) — the bootstrap case: a producer constructs the
                # Catalogue before the first publish creates the RCG. Treat as
                # an empty source, loudly.
                warnings.warn(f'RCG source not readable yet ({err}); treating as empty.', stacklevel=2)
                source_entries = {}
            for key, entry in source_entries.items():
                entries.setdefault(key, entry)  # first configured source wins on duplicates
        self._entries = entries

    @property
    def datasets(self) -> list:
        """All catalogue entries as DatasetRef objects."""
        return [DatasetRef(key, entry, self._cache_dir) for key, entry in self._entries.items()]

    def _metas(self) -> list:
        """Every entry's ``user_meta``, in catalogue order (the same order as :attr:`datasets`)."""
        return [entry.get('user_meta') or {} for entry in self._entries.values()]

    # -- value discovery -------------------------------------------------------

    def distinct(self, field: str, *, counts: bool = False):
        """Distinct stored values of a queryable field across the catalogue.

        The browse companion to :meth:`query`: ``cat.distinct('variable')``
        tells you what is actually *in* this catalogue (the vocabularies module
        lists what is *valid*, and can't help at all for the free-form fields
        ``owner``/``product_code``/``version``).

        Args:
            field: Any queryable field (identity fields, ``license``,
                ``dataset_type``, ...).
            counts: When False (default), return a sorted list of the distinct
                values, excluding None. When True, return a ``{value: count}``
                dict that DOES include a None key when some entries lack the
                field (e.g. datasets with no ``product_code``).

        Every version is counted. The rules are :func:`distinct_values`'.
        """
        return distinct_values(self._metas(), field, counts=counts)

    @property
    def features(self) -> list:
        """Distinct feature values present in the catalogue (sorted)."""
        return self.distinct('feature')

    @property
    def variables(self) -> list:
        """Distinct variable values present in the catalogue (sorted)."""
        return self.distinct('variable')

    @property
    def methods(self) -> list:
        """Distinct method values present in the catalogue (sorted)."""
        return self.distinct('method')

    @property
    def product_codes(self) -> list:
        """Distinct product_code values present in the catalogue (sorted; None excluded — see distinct())."""
        return self.distinct('product_code')

    @property
    def processing_levels(self) -> list:
        """Distinct processing_level values present in the catalogue (sorted)."""
        return self.distinct('processing_level')

    @property
    def owners(self) -> list:
        """Distinct owner values present in the catalogue (sorted)."""
        return self.distinct('owner')

    @property
    def aggregation_statistics(self) -> list:
        """Distinct aggregation_statistic values present in the catalogue (sorted)."""
        return self.distinct('aggregation_statistic')

    @property
    def frequency_intervals(self) -> list:
        """Distinct frequency_interval codes present in the catalogue (sorted; None excluded)."""
        return self.distinct('frequency_interval')

    @property
    def utc_offsets(self) -> list:
        """Distinct utc_offset values present in the catalogue (sorted)."""
        return self.distinct('utc_offset')

    @property
    def spatial_resolutions(self) -> list:
        """Distinct spatial_resolution values present in the catalogue (sorted; None excluded)."""
        return self.distinct('spatial_resolution')

    @property
    def versions(self) -> list:
        """Distinct version strings present in the catalogue (sorted).

        Version spellings are per-dataset conventions, so this global list
        mixes unrelated series — mostly useful after narrowing with query().
        """
        return self.distinct('version')

    @property
    def licenses(self) -> list:
        """Distinct license values present in the catalogue (sorted)."""
        return self.distinct('license')

    @property
    def dataset_types(self) -> list:
        """Distinct dataset_type values present in the catalogue (sorted)."""
        return self.distinct('dataset_type')

    # -- query ----------------------------------------------------------------

    def query(
        self,
        *,
        bbox=None,
        within_radius=None,
        geometry=None,
        start_date=None,
        end_date=None,
        all_versions: bool = False,
        **fields,
    ) -> list:
        """Filter the catalogue; kwargs are AND'd, a list value means any-of.

        Spatial filters (mutually exclusive, EPSG:4326): ``bbox`` (intersects),
        ``within_radius`` (((lon, lat), km) great-circle), ``geometry``
        (shapely, intersects; also tried 360 degrees east and west). Temporal:
        ``start_date``/``end_date`` overlap the dataset's time range. Without an
        explicit ``version=`` kwarg, or ``all_versions=True``, the latest version
        of each matching dataset is returned: the greatest created_at, and on a
        tie the greater dataset_version_id.

        The rules are :func:`match_entries`'; the results are DatasetRefs in
        catalogue order.
        """
        refs = self.datasets
        hits = _match_indices(
            [ref.metadata for ref in refs],
            bbox=bbox,
            within_radius=within_radius,
            geometry=geometry,
            start_date=start_date,
            end_date=end_date,
            all_versions=all_versions,
            fields=fields,
        )
        return [refs[i] for i in hits]

    # -- validate / publish / register / deregister ---------------------------

    def validate(self, local_cfdb_path) -> dict:
        """Validate a local cfdb file against envlib's requirements (no RCG or S3 changes).

        Returns a summary dict ({'metadata', 'dataset_version_id', 'dataset_id', 'state',
        'standard_name'}); raises ValidationError on invalid input.

        Thin wrapper over the module-level :func:`validate_dataset`, which needs no Catalogue
        and no network -- prefer that one when you are not publishing.
        """
        return validate_dataset(local_cfdb_path)

    def publish(
        self, local_cfdb_path, remote_conn, rcg_remote_conn, *, group_bytes=_NOT_GIVEN, verify_objects: bool = True,
        repoint: bool = False, **open_kwargs
    ) -> dict:
        """Validate, push the cfdb data to its S3 remote, verify it, then register it in the RCG.

        ``group_bytes`` sets how the remote stores chunks (ebooklet >= 0.11): an
        int packs chunks into write-order groups of up to that many bytes, None
        stores one object per chunk. Omitted, an existing remote keeps its mode
        and recorded group_bytes, and a new one is grouped (ebooklet's
        default, 32 MiB). The mode (grouped or per-key) is fixed per remote:
        asking an existing remote for the other mode is ignored with a warning.
        A remote hash-grouped by envlib <= 0.1.7 (``num_groups``) cannot be
        opened at all (ebooklet raises ``UnsupportedFormatError``); see the
        changelog for how to move one.

        The cfdb data is pushed BEFORE the RCG entry so the catalogue never
        references incomplete remote data. With ``verify_objects`` (default True),
        after the push and before the entry is written the remote is fsck'd, and a
        silent over-claim (the committed index references objects the store does not
        actually hold) raises ``PublishIntegrityError`` so a broken dataset is never
        advertised. A re-run after a LOUD push failure is safe (idempotent push,
        upsert entry); a re-run after a SILENT over-claim does NOT heal it - recover
        by retract + full republish (see ``_verify_remote_objects``).

        A catalogue that already lists this dataset_version_id at another remote
        (another endpoint, bucket or db_key) refuses the publish before anything is
        pushed, and again under its write lock: two writers with one identity would
        otherwise flip the entry between two datasets. ``repoint=True`` moves the
        entry on purpose (a bucket move, say), with a warning naming the old remote,
        which is left in place for its owner to retract.
        """
        member_conn = _as_connection(remote_conn)
        edataset_kwargs = dict(open_kwargs)
        if group_bytes is not _NOT_GIVEN:
            edataset_kwargs['group_bytes'] = group_bytes
        # validate INSIDE the edataset session: for a re-publish of an
        # already-pushed (possibly partially materialized) local file, plain
        # open_dataset would read local chunks only and could extract wrong
        # extents; the EDataset pulls transparently. A ValidationError aborts
        # before anything is pushed.
        with cfdb.open_edataset(member_conn, local_cfdb_path, flag='w', **edataset_kwargs) as eds:
            # attrs carrying a dataset_version_id mean this dataset was validated/registered
            # before: skip CV re-validation (validation on change only).
            first_time = eds.attrs.get('envlib_dataset_version_id') is None
            result = _validate_dataset(eds, validate_cv=first_time)
            ## The catalogue's policy and the re-point check, on the session's own attrs and before anything is
            ## pushed. A refused publish pushes nothing; _upsert_entry checks both again under the write lock.
            policy, stored_conn = self._read_target(rcg_remote_conn, result['dataset_version_id'])
            _check_policy(policy, result['metadata'])
            _refuse_repoint_early('publish', result['dataset_version_id'], stored_conn, member_conn, repoint)
            _apply_derived_attrs(eds, result)
            _raise_on_push_failure(eds.push(), 'publish: pushing the dataset data')

        if verify_objects:
            _verify_remote_objects(member_conn)
        self._upsert_entry(rcg_remote_conn, member_conn, result, repoint=repoint)
        return result

    def register(
        self, remote_conn, rcg_remote_conn, verify_objects: bool = True, *, repoint: bool = False, **open_kwargs
    ) -> dict:
        """Register an already-remote cfdb file in the catalogue (no data push).

        ``remote_conn`` must be writable (credentials): first registration
        writes the self-identification attrs (and any auto-populated
        standard_name) into the dataset, pushing that metadata-only change.
        ``repoint`` as in ``publish``: an entry listed at another remote is
        refused, before the attrs are written, unless it is True.
        """
        member_conn = _as_connection(remote_conn)
        local_path = self._cache_dir / f'{_conn_cache_key(member_conn)}.cfdb'
        with cfdb.open_edataset(member_conn, local_path, flag='w', **open_kwargs) as eds:
            first_time = eds.attrs.get('envlib_dataset_version_id') is None
            result = _validate_dataset(eds, validate_cv=first_time)
            policy, stored_conn = self._read_target(rcg_remote_conn, result['dataset_version_id'])
            _check_policy(policy, result['metadata'])
            _refuse_repoint_early('register', result['dataset_version_id'], stored_conn, member_conn, repoint)
            if _apply_derived_attrs(eds, result):
                _raise_on_push_failure(eds.push(), 'register: pushing the self-identification attrs')

        if verify_objects:
            _verify_remote_objects(member_conn)
        self._upsert_entry(rcg_remote_conn, member_conn, result, repoint=repoint)
        return result

    def register_from(
        self, source_rcg, dataset_version_id: str, target_rcg, *, repoint: bool = False, **open_kwargs
    ) -> dict:
        """Register a dataset in ``target_rcg`` from its entry in another catalogue: a migration.

        The way a dataset already in a catalogue of its own moves into another one (the commons, say) with only
        the target catalogue's write credentials. The member dataset is opened read-only, so the owner's
        credentials are not needed; for that reason it refuses a dataset whose attrs would still need writing
        (no stamped ids, or a ``standard_name`` to populate), which only the owner can do (``register``).

        The entry's connection details and ``created_at`` are copied from the source entry, never retyped, so the
        new entry points at exactly the same remote and the order of a dataset's versions is kept. Its licence
        goes through the target's policy like any other write.

        Not verified here: that the remote's objects are all present. ``fsck`` needs write credentials, so this
        relies on the source entry having been written by envlib's ``publish``/``register``, which verify by
        default. A source entry written with ``verify_objects=False`` carries no such assurance.

        Args:
            source_rcg (ebooklet.S3Connection | dict | str): the catalogue that lists the dataset; read only, so a
                public URL serves.
            dataset_version_id: the entry to copy.
            target_rcg (ebooklet.S3Connection | dict | str): the catalogue to register it in; needs its write
                credentials.
            repoint: as in ``publish``. A target that already lists the id at another remote is refused unless
                this is True; a migration copies the source's remote over the target's.
            **open_kwargs (Any): passed to ``cfdb.open_edataset``.
        """
        source_conn = _as_connection(source_rcg)
        with ebooklet.open_rcg(source_conn, self._rcg_cache_path(source_conn), flag='r') as rcg:
            entry = rcg.get(dataset_version_id)
        if entry is None:
            msg = f'register_from: the source catalogue lists no entry {dataset_version_id!r}.'
            raise ValidationError(msg)
        stored_conn = entry.get('remote_conn') or {}
        absent = [f for f in ('bucket', 'db_key', 'db_url') if not stored_conn.get(f)]
        if absent:
            msg = (
                f'register_from: the source entry {dataset_version_id!r} has no {absent} in its remote_conn. The '
                'dataset is read through db_url, and bucket and db_key are what a later delete or re-point uses. '
                'Re-register it at the source first.'
            )
            raise ValidationError(msg)
        created_at = (entry.get('user_meta') or {}).get('created_at')
        if created_at is not None:
            try:
                stamp = _parse_iso(created_at) if isinstance(created_at, str) else None
            except (ValueError, TypeError, OverflowError):
                stamp = None
            limit = datetime.datetime.now(datetime.timezone.utc) + _CREATED_AT_SKEW
            if stamp is None or stamp > limit:
                msg = (
                    f'register_from: the source entry {dataset_version_id!r} has created_at {created_at!r}, which is '
                    "not an ISO time or lies in the future. It orders the dataset's versions, so it is not copied."
                )
                raise ValidationError(msg)
        fields = ('db_key', 'bucket', 'endpoint_url', 'db_url')
        member_conn = ebooklet.S3Connection(**{f: stored_conn.get(f) for f in fields})
        local_path = self._cache_dir / f'{_conn_cache_key(member_conn)}.cfdb'
        with cfdb.open_edataset(member_conn, local_path, flag='r', **open_kwargs) as eds:
            result = _validate_dataset(eds, validate_cv=False)
            pending = [key for _attrs, key, _value in _derived_attr_changes(eds, result)]
        if pending:
            msg = (
                f"register_from: the dataset still needs {pending} written into its attrs, which needs the owner's "
                'write credentials; the owner registers it once (register) first.'
            )
            raise ValidationError(msg)
        if result['dataset_version_id'] != dataset_version_id:
            msg = (
                f'register_from: the dataset at {member_conn.db_url} identifies as {result["dataset_version_id"]!r}, '
                f"not the source entry's {dataset_version_id!r}."
            )
            raise ValidationError(msg)
        _, target_stored = self._read_target(target_rcg, dataset_version_id)
        _refuse_repoint_early('register_from', dataset_version_id, target_stored, member_conn, repoint)
        ## the target's own created_at stands if it already holds the entry ("set once, at first registration")
        self._upsert_entry(target_rcg, member_conn, result, created_at=created_at, repoint=repoint)
        return result

    def _read_target(self, rcg_remote_conn, dataset_version_id=None):
        """``(policy, stored remote_conn or None)`` from one read of the catalogue, without the write lock.

        The early checks of a write (licence policy, re-point) read here; ``_upsert_entry`` repeats both under
        the write lock. The open refreshes this client's cache from the remote first.

        A cache is fail-safe for the policy check: ebooklet refreshes the cached slot whenever the remote's is
        newer, so a stale cache can only hold a policy the remote has since lost, never miss one it has. A
        catalogue that doesn't exist yet has no policy and no entries.
        """
        rcg_conn = _as_connection(rcg_remote_conn)
        try:
            with ebooklet.open_rcg(rcg_conn, self._rcg_cache_path(rcg_conn), flag='r') as rcg:
                slot = rcg.get_metadata()
                entry = rcg.get(dataset_version_id) if dataset_version_id is not None else None
        except ebooklet.RemoteMissingError:
            return dict(_policy.DEFAULT), None
        return _parse_policy(slot), (entry or {}).get('remote_conn')

    def policy(self, rcg_remote_conn) -> dict:
        """The policy a catalogue declares, ``{'licenses': 'open' | 'any'}``, as the catalogue itself holds it.

        Read from the remote, never from this client's cache, so it reports a catalogue that was replaced (and
        lost its record) truthfully. Works over a public URL. A catalogue that doesn't exist declares nothing.
        Raises ValidationError when this envlib doesn't understand the record.
        """
        try:
            slot = _remote_metadata(_as_connection(rcg_remote_conn))
        except ebooklet.RemoteMissingError:
            return dict(_policy.DEFAULT)
        return _parse_policy(slot)

    def set_policy(self, rcg_remote_conn, *, licenses: str) -> dict:
        """Declare what a catalogue accepts. ``licenses='open'``: open licences only; ``'any'``: no rule.

        Needs the catalogue's write credentials, and the catalogue must exist (it is never created here).
        ``'open'`` is refused while any entry's licence is not open, so the declaration is true when made.
        The record lives in the catalogue's metadata slot; a catalogue REPLACED or recreated loses it, so set
        it again after one: this compares with the catalogue's own record, never a cached one, so it does. It
        refuses while this client's cache holds unpushed changes, and on a failed push it discards its own.

        Returns the policy now declared.
        """
        rcg_conn = _as_connection(rcg_remote_conn)
        cache_path = self._rcg_cache_path(rcg_conn)
        try:  # a cold read: 'w' (and a warm cache) would create, or recreate, a missing catalogue
            _remote_metadata(rcg_conn)
        except ebooklet.RemoteMissingError as err:
            where = rcg_conn.db_url or rcg_conn.db_key
            msg = f'set_policy: there is no catalogue at {where!r} to declare a policy for.'
            raise ValidationError(msg) from err
        with ebooklet.open_rcg(rcg_conn, cache_path, flag='w') as rcg:
            _refuse_pending(rcg, cache_path)
            slot = _remote_metadata(rcg_conn)  # again, now that the lock is held
            try:
                new_slot = _policy.with_licenses(slot, licenses)
            except _policy.PolicyError as err:
                msg = f'set_policy: {err}.'
                raise ValidationError(msg) from err
            if licenses == 'open':
                closed = sorted(
                    key
                    for key in list(rcg.keys())
                    if _HEX24_RE.fullmatch(str(key))
                    and not vocabularies.license_is_open(((rcg.get(key) or {}).get('user_meta') or {}).get('license'))
                )
                if closed:
                    msg = f"set_policy: these entries' licences are not open, so it can't be declared: {closed}."
                    raise ValidationError(msg)
            if new_slot != slot:
                rcg.set_metadata(new_slot)
                try:
                    result = rcg.changes().push()
                except BaseException:
                    rcg.changes().discard()
                    raise
                if result.failures:
                    rcg.changes().discard()
                    _raise_on_push_failure(result, 'set_policy: pushing the policy')
        self.refresh()
        return _policy.parse(new_slot)

    def deregister(
        self,
        dataset_version_id: str,
        rcg_remote_conn,
        *,
        delete_data: bool = False,
        access_key_id=None,
        access_key=None,
        lock_timeout: float = DEREGISTER_LOCK_TIMEOUT,
    ):
        """Remove a dataset's catalogue entry; optionally delete the hosted data.

        Plain deregistration only delists — the hosted data stays up for
        existing consumers. ``delete_data=True`` (retraction) additionally
        deletes the remote cfdb via ebooklet, after verifying no OTHER entry
        references the same remote target (the shared-target guard); it needs
        the data owner's credentials injected.

        The data is deleted under the dataset's own write lock, so a writer in
        the middle of a session is never deleted under. That lock is taken
        before the catalogue's, so other publishers are not held up while this
        waits for it: up to ``lock_timeout`` seconds (a positive number), after
        which nothing is deleted and the refusal names each ticket in the way,
        its age, and the call that breaks a crashed writer's ticket.

        **Stop the dataset's producers before a retraction** (scale its cron to
        zero, say). The lock covers one write session, not a whole producer
        run: an update that merges in one session and publishes in a second
        lets a retraction in between, and its publish then recreates the
        dataset from its working cache, which may hold only part of the data
        (code review lock-fixes-code-1, finding 1).
        """
        if delete_data and (
            isinstance(lock_timeout, bool) or not isinstance(lock_timeout, (int, float)) or not lock_timeout > 0
        ):
            msg = f'lock_timeout must be a positive number of seconds, got {lock_timeout!r}.'
            raise ValueError(msg)
        rcg_conn = _as_connection(rcg_remote_conn)
        target_conn = None
        with ebooklet.open_rcg(rcg_conn, self._rcg_cache_path(rcg_conn), flag='w') as rcg:
            pending = _refuse_pending(rcg, self._rcg_cache_path(rcg_conn), own_keys=(dataset_version_id,))
            if dataset_version_id in rcg.changes().pending_deletes:
                ## A retry of a deregister whose catalogue push failed: the removal is still pending in the cache
                ## (and the data, if delete_data was asked, already went), so finish it. A pending WRITE of this
                ## key (a failed publish) is not a removal, and goes through the lookup below like any other.
                ## (No refresh in here: it opens this same cache file, which the session still holds.)
                _raise_on_push_failure(rcg.changes().push(), 'deregister: pushing the catalogue entry removal')
            elif not delete_data:
                self._entry_or_refuse(rcg, dataset_version_id)
                del rcg[dataset_version_id]
                _raise_on_push_failure(rcg.changes().push(), 'deregister: pushing the catalogue entry removal')
            else:
                ## Checked now, so a refusal costs no wait; checked again below, under both locks.
                target_conn = self._retraction_target(
                    rcg, rcg_conn, dataset_version_id, access_key_id, access_key, pending
                )
        if target_conn is not None:
            self._retract(rcg_conn, dataset_version_id, target_conn, access_key_id, access_key, lock_timeout)
        self.refresh()

    @staticmethod
    def _entry_or_refuse(rcg, dataset_version_id):
        entry = rcg.get(dataset_version_id)
        if entry is None:
            msg = f'no catalogue entry for dataset_version_id {dataset_version_id!r}.'
            raise ValidationError(msg)
        return entry

    def _retraction_target(self, rcg, rcg_conn, dataset_version_id, access_key_id, access_key, pending) -> dict:
        """The entry's ``remote_conn``, once the shared-target guard and the credentials allow its deletion.

        A key this cache holds as an unpushed write (``pending``) is targeted as the catalogue lists it, never as
        that write says (code review lock-fixes-code-1, finding 2).
        """
        if dataset_version_id in pending:
            entry = _remote_entry(rcg_conn, dataset_version_id)
            if entry is None:
                msg = f'no catalogue entry for dataset_version_id {dataset_version_id!r}.'
                raise ValidationError(msg)
        else:
            entry = self._entry_or_refuse(rcg, dataset_version_id)
        target_conn = entry.get('remote_conn') or {}
        target = _remote_identity(target_conn)
        # list() first: fetching entries while iterating keys() would
        # deadlock on the underlying booklet thread lock.
        for other_key in list(rcg.keys()):
            if other_key == dataset_version_id or not _HEX24_RE.fullmatch(str(other_key)):
                continue
            other = rcg.get(other_key) or {}
            if target is not None and _remote_identity(other.get('remote_conn') or {}) == target:
                msg = (
                    f'refusing delete_data=True: entry {other_key!r} references the same remote '
                    f'target ({target[2]!r} in bucket {target[1]!r}); deleting would destroy its data. '
                    f'Deregister without delete_data, or resolve the shared target first.'
                )
                raise ValidationError(msg)
        if access_key_id is None or access_key is None:
            msg = 'delete_data=True needs the data owner credentials (access_key_id/access_key).'
            raise ValidationError(msg)
        return target_conn

    def _retract(self, rcg_conn, dataset_version_id, target_conn, access_key_id, access_key, lock_timeout):
        """Delete the data and the entry: the dataset's write lock first, then the catalogue's (never the reverse).

        Nothing waits for a dataset lock while holding the catalogue lock (a publish closes its dataset session
        before it writes the entry), so this order cannot deadlock, and the catalogue lock is held only for the
        delete itself.
        """
        member_conn = ebooklet.S3Connection(
            access_key_id=access_key_id,
            access_key=access_key,
            db_key=target_conn.get('db_key'),
            bucket=target_conn.get('bucket'),
            endpoint_url=target_conn.get('endpoint_url'),
        )
        with member_conn.open('w') as session:
            lock = session.create_lock()
            try:
                if not lock.acquire(timeout=lock_timeout):
                    raise ValidationError(_locked_out_message(target_conn, lock, lock_timeout))
                with ebooklet.open_rcg(rcg_conn, self._rcg_cache_path(rcg_conn), flag='w') as rcg:
                    pending = _refuse_pending(rcg, self._rcg_cache_path(rcg_conn), own_keys=(dataset_version_id,))
                    again = self._retraction_target(
                        rcg, rcg_conn, dataset_version_id, access_key_id, access_key, pending
                    )
                    if _remote_identity(again) != _remote_identity(target_conn):
                        msg = (
                            f'deregister: the entry {dataset_version_id} was re-pointed while this waited for the '
                            'dataset lock; nothing was deleted.'
                        )
                        raise ValidationError(msg)
                    session.delete_remote()
                    del rcg[dataset_version_id]
                    _raise_on_push_failure(rcg.changes().push(), 'deregister: pushing the catalogue entry removal')
            finally:
                lock.release()

    # -- entry construction ----------------------------------------------------

    def _upsert_entry(
        self, rcg_remote_conn, member_conn: ebooklet.S3Connection, result: dict, *, created_at=None, repoint=False
    ):
        rcg_conn = _as_connection(rcg_remote_conn)
        dataset_version_id = result['dataset_version_id']
        with ebooklet.open_rcg(rcg_conn, self._rcg_cache_path(rcg_conn), flag='c') as rcg:
            own_pending = _refuse_pending(rcg, self._rcg_cache_path(rcg_conn), own_keys=(dataset_version_id,))
            ## The authoritative policy check: under the catalogue's write lock, on every entry write.
            _check_policy(_parse_policy(rcg.get_metadata()), result['metadata'])
            existing = rcg.get(dataset_version_id)
            existing_meta = (existing or {}).get('user_meta') or {}
            ## dataset_type is not an identity field, so two datasets differing ONLY by type
            ## hash to the same key and this upsert would silently replace one with the other
            ## -- bbox, time range and all. Reachable today with a plain grid and ts_ortho
            ## pair, not just with the forecast types. Refuse instead: a genuine type change
            ## is a different dataset and should be deregistered first.
            existing_type = existing_meta.get('dataset_type')
            incoming_type = result['state'].get('dataset_type')
            if existing is not None and existing_type and existing_type != incoming_type:
                msg = (
                    f'catalogue entry {dataset_version_id} is already registered with '
                    f'dataset_type {existing_type!r}, but this dataset is {incoming_type!r}. '
                    f'These share a dataset_version_id because dataset_type is not an identity '
                    f'field. Deregister the existing entry first, or change an identity field '
                    f'(method, product_code or version) so the two are distinct.'
                )
                raise ValidationError(msg)
            ## The authoritative re-point check, under the write lock: the early one read without it. A key this
            ## cache holds as an unpushed write (an earlier push failed) is compared with what the catalogue
            ## lists, not with that write (code review lock-fixes-code-1, finding 2).
            listed = _remote_entry(rcg_conn, dataset_version_id) if dataset_version_id in own_pending else existing
            _check_repoint(
                'publish/register', dataset_version_id, (listed or {}).get('remote_conn'), member_conn, repoint
            )

            now = _utc_now_iso()
            user_meta = _build_user_meta(result, member_conn)
            user_meta['created_at'] = existing_meta.get('created_at') or created_at or now

            comparable_new = {k: v for k, v in user_meta.items() if k != 'modified_at'}
            comparable_old = {k: v for k, v in existing_meta.items() if k != 'modified_at'}
            stored_conn = (existing or {}).get('remote_conn') or {}
            conn_changed = stored_conn != member_conn.to_dict()
            ## A true no-op does not bump modified_at or push. An entry still pending from a failed push is not
            ## one: the cache holds it, the catalogue does not, so the retry must push it.
            if existing is not None and comparable_new == comparable_old and not conn_changed and not own_pending:
                return

            user_meta['modified_at'] = now
            rcg.add(member_conn, key=dataset_version_id, user_meta=user_meta)
            _raise_on_push_failure(rcg.changes().push(), 'publish/register: pushing the catalogue entry')
        self.refresh()


def _build_user_meta(result: dict, member_conn: ebooklet.S3Connection) -> dict:
    meta = result['metadata']
    values = {f: getattr(meta, f) for f in IDENTITY_FIELDS}
    user_meta = dict(values)
    for f in GENERAL_FIELDS:
        value = getattr(meta, f)
        if value is not None:
            user_meta[f] = value
    user_meta['dataset_version_id'] = result['dataset_version_id']
    user_meta['dataset_id'] = result['dataset_id']
    user_meta.update(result['state'])
    user_meta['data_url'] = _validate_data_url(member_conn.db_url)
    sn = result['standard_name']
    if sn['value'] is not None:
        user_meta['standard_name'] = sn['value']
    return user_meta


###################################################
# query helpers


def _field_matches(stored, wanted) -> bool:
    if isinstance(wanted, (list, tuple, set)):
        return any(_field_matches(stored, w) for w in wanted)
    if wanted is None:
        return stored is None
    if stored is None:
        return False
    return str(stored).lower() == str(wanted).strip().lower()


def _entry_name(meta: dict) -> str:
    return str(meta.get('dataset_version_id') or meta.get('dataset_id') or '<an entry>')


def _stored_time(meta: dict, field: str):
    """A stored time as an aware datetime; None when missing, or (with a warning) unparsable."""
    value = meta.get(field)
    if value is None:
        return None
    try:
        return _parse_iso(value)
    except (ValueError, TypeError, OverflowError):
        warnings.warn(f'{_entry_name(meta)}: unparsable {field} {value!r}; it matches no time filter.', stacklevel=2)
        return None


def _stored_bbox(meta: dict):
    """The stored bbox as four floats; None when missing, or (with a warning) malformed."""
    value = meta.get('bbox')
    if value is None:
        return None
    try:
        vals = [float(v) for v in value]
    except (TypeError, ValueError):
        vals = []
    if len(vals) != _BBOX_LEN or not all(np.isfinite(vals)):
        warnings.warn(f'{_entry_name(meta)}: malformed bbox {value!r}; it matches no spatial filter.', stacklevel=2)
        return None
    return vals


def _time_overlaps(meta: dict, start, end) -> bool:
    """Whether the entry's stored time range overlaps [start, end] (aware datetimes or None)."""
    t0 = _stored_time(meta, 'time_start')
    t1 = _stored_time(meta, 'time_end')
    if t0 is None or t1 is None:
        return False
    if start is not None and t1 < start:
        return False
    return not (end is not None and t0 > end)


def _created_at(meta: dict) -> datetime.datetime:
    """`created_at` as an aware datetime. Missing is the oldest; unparsable is the oldest too, with a
    warning, so one damaged entry cannot fail every query (code review edr-api-code-3)."""
    value = meta.get('created_at')
    if value is not None:
        try:
            return _parse_iso(value)
        except (ValueError, TypeError, OverflowError):
            warnings.warn(f'{_entry_name(meta)}: unparsable created_at {value!r}; treated as the oldest.', stacklevel=2)
    return datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)


def _version_key(meta: dict) -> tuple:
    """The order of versions: created_at, then dataset_version_id, so a tie never depends on the
    order the entries were read in (plan review edr-api-plan-3)."""
    return _created_at(meta), str(meta.get('dataset_version_id') or '')


def _latest_indices(metas: list, indices) -> list:
    """Of `indices` into `metas`, the latest version of each dataset_id, in order of each dataset's
    first appearance; entries with no dataset_id follow, in their own order."""
    best: dict = {}
    no_dataset_id = []
    for i in indices:
        meta = metas[i] or {}
        dataset_id = meta.get('dataset_id')
        if dataset_id is None:
            no_dataset_id.append(i)
            continue
        current = best.get(dataset_id)
        if current is None or _version_key(meta) > _version_key(metas[current] or {}):
            best[dataset_id] = i
    return list(best.values()) + no_dataset_id


def _match_indices(metas, *, bbox, within_radius, geometry, start_date, end_date, all_versions, fields) -> list:
    unknown = set(fields) - QUERYABLE_FIELDS
    if unknown:
        msg = f'unknown query fields: {sorted(unknown)}; queryable fields are {sorted(QUERYABLE_FIELDS)}.'
        raise ValueError(msg)
    spatial_kwargs = (('bbox', bbox), ('within_radius', within_radius), ('geometry', geometry))
    spatial = [kw for kw, v in spatial_kwargs if v is not None]
    if len(spatial) > 1:
        msg = f'spatial filters are mutually exclusive; got {spatial}.'
        raise ValueError(msg)
    start = None if start_date is None else _parse_iso(start_date)
    end = None if end_date is None else _parse_iso(end_date)
    if bbox is not None:
        bbox = _query_bbox(bbox)
    if geometry is not None and not np.all(np.isfinite(shapely.get_coordinates(geometry))):
        ## shapely cannot translate it (GEOSException), and it is no place (code review edr-api-code-5)
        msg = 'geometry coordinates must be finite.'
        raise ValueError(msg)
    shifted = None if geometry is None else _geometry_shifts(geometry)

    hits = []
    for i, entry_meta in enumerate(metas):
        meta = entry_meta or {}
        if not all(_field_matches(meta.get(name), wanted) for name, wanted in fields.items()):
            continue
        if spatial:
            stored = _stored_bbox(meta)
            if stored is None:
                continue
            if bbox is not None and not _bbox_intersects(stored, bbox):
                continue
            if shifted is not None and not _geometry_intersects(stored, shifted):
                continue
            if within_radius is not None:
                (lon, lat), radius_km = within_radius
                if not _bbox_within_radius(stored, lon, lat, radius_km):
                    continue
        if (start is not None or end is not None) and not _time_overlaps(meta, start, end):
            continue
        hits.append(i)

    if not all_versions and 'version' not in fields:
        hits = _latest_indices(metas, hits)
    return hits


###################################################
# catalogue matching: the public, plain-data form of query() and distinct()


def match_entries(
    metas: Iterable[dict],
    *,
    bbox=None,
    within_radius=None,
    geometry=None,
    start_date=None,
    end_date=None,
    all_versions: bool = False,
    **fields,
) -> list:
    """The catalogue entries that match, by the rules of :meth:`Catalogue.query`.

    The one definition of catalogue matching: ``Catalogue.query`` and the envlib EDR API both call
    it, so a Python query and an HTTP query of the same catalogue give the same entries.

    Args:
        metas: Catalogue ``user_meta`` dicts (``DatasetRef.metadata``).
        all_versions: Return every matching version, not only the latest of each dataset.

    ``bbox``, ``within_radius``, ``geometry``, ``start_date``, ``end_date`` and the field filters are
    as for :meth:`Catalogue.query`.

    Returns:
        The matching dicts themselves (not copies). Without ``version=`` or ``all_versions``, the
        latest of each dataset_id, in order of each dataset's first appearance, then any entries
        without a dataset_id.

    A stored value that cannot be read never fails the call: an unparsable ``created_at`` is the
    oldest, and an unparsable time or bbox matches no filter on it. Each warns.
    """
    metas = list(metas)
    hits = _match_indices(
        metas,
        bbox=bbox,
        within_radius=within_radius,
        geometry=geometry,
        start_date=start_date,
        end_date=end_date,
        all_versions=all_versions,
        fields=fields,
    )
    return [metas[i] for i in hits]


def version_key(meta: dict) -> tuple:
    """The order of a dataset's versions, as :func:`latest_per_dataset` ranks them.

    ``(created_at, dataset_version_id)``: the greater key is the later version. A missing or
    unparsable ``created_at`` is the oldest (an unparsable one warns). Sorting a dataset's entries by
    this key, descending, puts the version a collection serves first.
    """
    return _version_key(meta or {})


def latest_per_dataset(metas: Iterable[dict]) -> list:
    """The latest version of each dataset_id among ``metas`` (catalogue ``user_meta`` dicts).

    Latest is the greatest ``created_at``; on a tie, the greater ``dataset_version_id``, whatever
    the order of ``metas``. Returns the dicts themselves, in order of each dataset's first
    appearance, then any entries without a dataset_id.
    """
    metas = list(metas)
    return [metas[i] for i in _latest_indices(metas, range(len(metas)))]


def distinct_values(metas: Iterable[dict], field: str, *, counts: bool = False):
    """The distinct stored values of a queryable field, by the rules of :meth:`Catalogue.distinct`.

    Args:
        metas: Catalogue ``user_meta`` dicts; every one is counted, all versions included.
        field: Any field in :data:`QUERYABLE_FIELDS`.
        counts: When False, a sorted list of the values, excluding None. When True, a
            ``{value: count}`` dict, None last.
    """
    if field not in QUERYABLE_FIELDS:
        msg = f'unknown field {field!r}; queryable fields are {sorted(QUERYABLE_FIELDS)}.'
        raise ValueError(msg)
    tally: dict = {}
    for meta in metas:
        value = (meta or {}).get(field)
        tally[value] = tally.get(value, 0) + 1
    if counts:
        return dict(sorted(tally.items(), key=lambda kv: (kv[0] is None, str(kv[0]))))
    values = [v for v in tally if v is not None]
    try:
        return sorted(values)
    except TypeError:  # mixed types (e.g. an int beside strings): sort by text rather than fail
        return sorted(values, key=str)
