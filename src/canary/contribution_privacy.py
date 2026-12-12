"""Keep machine-local details out of contributions without rewriting audited text."""
import getpass
import json
import re

_PATH = re.compile(
    r"""(?:^|[\s"'\x60(\[{:<=“‘«「【|,;—–])(?:\*{1,3}|_{1,3}|~~)?(?:[A-Za-z]:[\\/]|\\\\[^\\]+\\|file:/|"""
    r"""(?:~|\$HOME|\$\{HOME\}|%USERPROFILE%)(?:[\\/]|$)|"""
    r"""/(?:home|users|private|tmp|var|opt|data|mnt|root|usr|etc|volumes|workspace|app|srv|projects?)(?:/|$)|"""
    r"""(?<!\bark:)/(?!(?:(?:kg|g|m²|m2|ml|l)/(?:s|sec|second|min|minute|h|hr|hour|day|week|month|year)s?|"""
    r"""\d+/(?:person|patient)-years?|min/\d+(?:\.\d+)?)(?=$|[\s,;)]|\.(?!\w)))[^\s/]+/[.]*[\w~-])""", re.IGNORECASE)
_ACCOUNT = re.compile(r"""\b(?:login|account|user(?:name)?)\b["']?\s*[:=]?\s*["'\x60“‘«]?([\w.-]+)""", re.IGNORECASE)
_PATH_FIELDS = {'file', 'path', 'directory', 'cwd', 'bundle', 'workspace', 'filename', 'local_file'}


def portable(document: dict) -> dict:
    """Remove the old workspace field from a delivery copy, preserving the sealed record."""
    metadata = document.get('method_metadata', {})
    record = metadata.get('canary_record', {})
    if 'bundle' not in record:
        return document
    local = dict(record)
    del local['bundle']
    return dict(document, method_metadata=dict(metadata, canary_record=local))


def check(contribution: dict) -> None:
    """Check the expanded contribution, including JSON inside its artifacts and source locators."""
    try:
        user = getpass.getuser().casefold()
    except (KeyError, OSError):
        user = ''

    def inspect(value: object, field: str = '') -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                inspect(key)
                inspect(item, key.casefold())
        elif isinstance(value, list):
            for item in value:
                inspect(item, field)
        elif isinstance(value, str):
            if value.startswith(('{', '[')):
                try:
                    nested = json.loads(value)
                except ValueError:
                    pass
                else:
                    inspect(nested)
                    return
            path_field = field in _PATH_FIELDS or field.endswith(('_path', '_file', '_dir'))
            if _PATH.search(value) or (path_field and value.startswith('/')):
                raise ValueError('Cannot send a contribution containing a local path.')
            account = field in ('username', 'user', 'login', 'account') and value.casefold() == user
            if user and (account or any(m[1].rstrip('.').casefold() == user for m in _ACCOUNT.finditer(value))):
                raise ValueError('Cannot send a contribution containing the local account name.')

    inspect(contribution)
