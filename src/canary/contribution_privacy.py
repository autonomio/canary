"""Keep machine-local details out of contributions without rewriting audited text."""
import getpass
import json
import re

_PATH = re.compile(
    r"""(?:^|[\s"'(=])(?:[A-Za-z]:[\\/]|\\\\[^\\]+\\|file:/|/(?!/)[^\s/]+/|"""
    r"""(?:~|\$HOME|\$\{HOME\}|%USERPROFILE%)(?:[\\/]|$))""", re.IGNORECASE)
_ACCOUNT = re.compile(r'\b(?:login|account|user(?:name)?)\s*[:=]?\s*([\w.-]+)', re.IGNORECASE)


def check(contribution: dict) -> None:
    """Check the expanded contribution, including JSON inside its artifacts and source locators."""
    try:
        user = getpass.getuser().casefold()
    except (KeyError, OSError):
        user = ''

    def inspect(value):
        if isinstance(value, dict):
            for key, item in value.items():
                inspect(key)
                inspect(item)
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
            if value.startswith('/') or _PATH.search(value):
                raise ValueError('Cannot send a contribution containing a local path.')
            if user and (value.casefold() == user or any(m[1].rstrip('.').casefold() == user for m in _ACCOUNT.finditer(value))):
                raise ValueError('Cannot send a contribution containing the local account name.')

    inspect(contribution)
