"""Keep machine-local details out of contributions without rewriting audited text."""
import getpass
import json
import re

_PATH = re.compile(
    r"""(?:^|[\s"'(=])(?:[A-Za-z]:[\\/]|\\\\[^\\]+\\|file:/|/(?!/|\d+(?:[-–,/]\d+)*/(?=[^\w/]|$))[^\s/]+/|"""
    r"""(?:~|\$HOME|\$\{HOME\}|%USERPROFILE%)(?:[\\/]|$))""", re.IGNORECASE)
_ACCOUNT = re.compile(r'\b(?:login|account|user(?:name)?)\s*[:=]?\s*([\w.-]+)', re.IGNORECASE)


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

    def inspect(value, field=''):
        if isinstance(value, dict):
            for key, item in value.items():
                inspect(key)
                inspect(item, key.casefold())
        elif isinstance(value, list):
            for item in value:
                inspect(item)
        elif isinstance(value, str):
            if value.startswith(('{', '[')):
                try:
                    nested = json.loads(value)
                except ValueError:
                    pass
                else:
                    inspect(nested)
                    return
            if _PATH.search(value) or re.fullmatch(r'/[^/\s]+', value):
                raise ValueError('Cannot send a contribution containing a local path.')
            account = field in ('username', 'user', 'login', 'account') and value.casefold() == user
            if user and (account or any(m[1].rstrip('.').casefold() == user for m in _ACCOUNT.finditer(value))):
                raise ValueError('Cannot send a contribution containing the local account name.')

    inspect(contribution)
