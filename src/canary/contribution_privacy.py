"""Keep machine-local details out of contributions without rewriting audited text."""
import getpass
import json
import re

import yaml

_PATH = re.compile(
    r"""(?:^|[\s"'\x60(\[{:<=“‘«「【|,;—–])(?:\*{1,3}|_{1,3}|~~)?(?:[A-Za-z]:[\\/]|\\\\[^\s\\/]+\\[^\s\\/]|file:/|"""
    r"""(?:~|\$HOME|\$\{HOME\}|%USERPROFILE%)(?:[\\/]|$)|"""
    r"""/(?:home|users|private|tmp|var|opt|data|mnt|root|usr|etc|volumes|workspace|app|srv|projects?)(?:/|$)|"""
    r"""(?P<generic>(?<!\bark:)/(?!(?:(?:kg|g|m²|m2|ml|l)/(?:s|sec|second|min|minute|h|hr|hour|day|week|month|year)s?|"""
    r"""\d+/(?:(?:person|patient)-years?|\d+/?)|min/\d+(?:\.\d+)?)(?=$|[\s"',;:)\]}”’»]|\.(?!\w)))[^\s/]+/[.]*[\w~-]))""", re.IGNORECASE)
_ACCOUNT = re.compile(r"""\b(?:login|account|user(?:name)?)\b["']?\s*[:=]?\s*["'\x60“‘«]?([\w.-]+)""", re.IGNORECASE)
_PATH_FIELDS = {'file', 'path', 'directory', 'cwd', 'bundle', 'workspace', 'filename', 'local_file'}
_WEB_URL = re.compile(r'https?://[^\s/?#]+[^\s]*', re.IGNORECASE)
_REFERENCE_POINTER = re.compile(r'(?:/[A-Za-z_]+)+')
_EXCERPT_WORD_PAIR = re.compile(
    r"/(?:[^\W\d_]+-[^\W\d_]+/[^\W\d_]+|[^\W\d_]+/[^\W\d_]+-[^\W\d_]+)"
    r"""(?=$|[\s"'\x60,;:!?)\]}\u201d\u2019\u00bb]|\.(?![\w./]))""")
_EXCERPT_PATH_LABEL = re.compile(r"""\b(?:file|path|folder|directory)\s*[:=]\s*["'\x60\u201c\u2018]*$""", re.IGNORECASE)


def portable(document: dict) -> dict:
    """Remove the old workspace field from a delivery copy, preserving the sealed record."""
    metadata = document.get('method_metadata', {})
    record = metadata.get('canary_record', {})
    if 'bundle' not in record:
        return document
    local = dict(record)
    del local['bundle']
    return dict(document, method_metadata=dict(metadata, canary_record=local))


def _excerpt_word_pair(value, start):
    pair = _EXCERPT_WORD_PAIR.match(value, start)
    if pair is None:
        return False
    before = value[:start]
    return not _EXCERPT_PATH_LABEL.search(before) and any(
        letter.isalpha() for letter in before + value[pair.end():])


def _local_path(value, field):
    path_field = field in _PATH_FIELDS or field.endswith(('_path', '_file', '_dir'))
    if path_field and value.startswith('/'):
        return True
    # These typed values can resemble extensionless paths. Keep checking explicit machine paths.
    web_url = (field in ('uri', 'url') or field.endswith('_url')) and _WEB_URL.fullmatch(value)
    pointer = field == 'reference_pointer' and _REFERENCE_POINTER.fullmatch(value)
    if web_url or pointer:
        return any(match['generic'] is None for match in _PATH.finditer(value))
    if field == 'excerpt':
        # A pair of words inside a verbatim excerpt is ambiguous. Explicit machine paths still match.
        for match in _PATH.finditer(value):
            start = match.start('generic')
            if start == -1 or not _excerpt_word_pair(value, start):
                return True
        return False
    return _PATH.search(value) is not None


def check(contribution: dict) -> None:
    """Check the expanded contribution, including JSON inside its artifacts and source locators."""
    try:
        user = getpass.getuser().casefold()
    except (KeyError, OSError):
        user = ''

    def inspect_yaml(source, root):
        # Inspect the decoded values and the original text outside scalars, including comments.
        pending, seen, spans = [(root, '')], set(), set()
        while pending:
            node, field = pending.pop()
            identity = (id(node), field)
            if identity in seen:
                continue
            seen.add(identity)
            if isinstance(node, yaml.ScalarNode):
                spans.add((node.start_mark.index, node.end_mark.index))
                inspect(node.value, field)
            elif isinstance(node, yaml.SequenceNode):
                pending.extend((item, field) for item in node.value)
            elif isinstance(node, yaml.MappingNode):
                for key, item in node.value:
                    pending.append((key, ''))
                    pending.append((item, key.value.casefold() if isinstance(key, yaml.ScalarNode) else ''))
        end = 0
        for start, stop in sorted(spans):
            inspect(source[end:start])
            end = stop
        inspect(source[end:])

    def inspect(value: object, field: str = '') -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                inspect(key)
                inspect(item, key.casefold())
        elif isinstance(value, list):
            for item in value:
                inspect(item, field)
        elif isinstance(value, str):
            if field == 'source_yaml' and ('\\' in value or _PATH.search(value)):
                try:
                    declaration = yaml.compose(value, Loader=getattr(yaml, 'CBaseLoader', yaml.BaseLoader))
                except (yaml.YAMLError, RecursionError):
                    pass
                else:
                    inspect_yaml(value, declaration)
                    return
            if value.startswith(('{', '[')):
                try:
                    nested = json.loads(value)
                except ValueError:
                    pass
                else:
                    inspect(nested)
                    return
            if _local_path(value, field):
                raise ValueError('Cannot send a contribution containing a local path.')
            account = field in ('username', 'user', 'login', 'account') and value.casefold() == user
            if user and (account or any(m[1].rstrip('.').casefold() == user for m in _ACCOUNT.finditer(value))):
                raise ValueError('Cannot send a contribution containing the local account name.')

    inspect(contribution)
