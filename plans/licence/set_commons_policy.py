"""
Declare the public commons open-only (plan "The software for any licence, the commons open-only", Step 7).

Run by the commons's operator, with its write credentials:

    cd ~/git/envlib-repos/envlib && uv run python plans/licence/set_commons_policy.py

It reads `[commons]` from ~/.envlib/commons.toml (or $ENVLIB_COMMONS_TOML), as the ingest producers do, and prints
only the policies: the one now declared, and the one a credential-free reader sees over the public URL.
`set_policy` refuses if any entry's licence is not open, or if this client's cached catalogue holds unpushed
changes (its message says how to discard them). Re-run it after the catalogue is ever replaced or recreated.
"""

import os
import pathlib

import ebooklet

import envlib
from envlib.catalogue import PUBLIC_RCG_URL

try:
    import tomllib
except ImportError:  # Python 3.10, which envlib's venv runs: envlib's pyproject installs tomli there
    import tomli as tomllib  # type: ignore[no-redef]

path = pathlib.Path(os.environ.get('ENVLIB_COMMONS_TOML', '~/.envlib/commons.toml')).expanduser()
with open(path, 'rb') as f:
    c = tomllib.load(f)['commons']
rcg = ebooklet.S3Connection(
    access_key_id=c['access_key_id'],
    access_key=c['access_key'],
    bucket=c['bucket'],
    endpoint_url=c['endpoint_url'],
    db_key=c['db_key'],
)
print('declared:', envlib.Catalogue(remotes=[rcg]).set_policy(rcg, licenses='open'))  # noqa: T201
print('public read-back:', envlib.Catalogue().policy(PUBLIC_RCG_URL))  # noqa: T201
