"""Keep machine-local details out of contributions without rewriting audited text."""
import getpass
import json
import re

import yaml

_PATH_EMPHASIS = r'(?:\*{1,3}|_{1,3}|~~)'
_PATH_START = r"""(?:^|[\s"'\x60(\[{:<=\u201c\u2018\u00ab\u300c\u3010|,;\u2014\u2013])""" + _PATH_EMPHASIS + '?'
_MACHINE_PATH_FORM = (
    r"""[A-Za-z]:[\\/]|\\\\[^\s\\/]+\\[^\s\\/]|file:/|"""
    r"""(?:~|\$HOME|\$\{HOME\}|%USERPROFILE%)(?:[\\/]|$)|"""
    r"""/(?:home|users|private|tmp|var|opt|data|mnt|root|usr|etc|volumes|workspace|app|srv|projects?)(?:/|$)""")
_MACHINE_PATH = re.compile(_PATH_START + r'(?:' + _MACHINE_PATH_FORM + r')', re.IGNORECASE)
_PATH = re.compile(
    _PATH_START + r'(?:' + _MACHINE_PATH_FORM + r'|' +
    r"""(?<!\bark:)/(?!(?:(?:kg|g|m\u00b2|m2|ml|l)/(?:s|sec|second|min|minute|h|hr|hour|day|week|month|year)s?|"""
    r"""\d+/(?:(?:person|patient)-years?|\d+/?)|min/\d+(?:\.\d+)?)(?=$|[\s"',;:)\]}\u201d\u2019\u00bb]|\.(?!\w)))[^\s/]+/[.]*[\w~-])""",
    re.IGNORECASE)
_ACCOUNT = re.compile(r"""\b(?:login|account|user(?:name)?)\b["']?\s*[:=]?\s*["'\x60“‘«]?([\w.-]+)""", re.IGNORECASE)
_PATH_FIELDS = {'file', 'path', 'directory', 'cwd', 'bundle', 'workspace', 'filename', 'local_file'}
_WEB_URL = re.compile(r'https?://[^\s/?#]+[^\s]*', re.IGNORECASE)
_REFERENCE_POINTER = re.compile(r'(?:/[A-Za-z_]+)+')
_SOURCE_TEXT = {
    ('sources', 'excerpt'),
    ('evidence', 'quote'),
    ('passages', 'text'),
    ('verbatims', 'text'),
    ('context_passages', 'text'),
    ('decisions', 'supporting_abstract_text'),
}
_SOURCE_METADATA = {'paper_metadata', 'source_metadata'}
# Admitted Resolvent sources can be indexed by their canonical IDs.
_SOURCE_ID = re.compile(r's-[0-9a-f]{32}')
_PATH_QUOTES = r"""["'\x60\u201c\u2018]*"""
# Quoted dictionary keys in source examples do not label a local path.
_LABELLED_PATH = re.compile(
    r'\b(?:file|path|folder|directory|workspace|cwd)\s*[:=]\s*'
    + _PATH_QUOTES + rf'(?:{_PATH_EMPHASIS}{_PATH_QUOTES})?/[^/\s]',
    re.IGNORECASE)


def portable(document: dict) -> dict:
    """Remove the old workspace field from a delivery copy, preserving the sealed record."""
    metadata = document.get('method_metadata', {})
    record = metadata.get('canary_record', {})
    if 'bundle' not in record:
        return document
    local = dict(record)
    del local['bundle']
    return dict(document, method_metadata=dict(metadata, canary_record=local))


def _local_path(value, field, source_content):
    path_field = field in _PATH_FIELDS or field.endswith(('_path', '_file', '_dir'))
    if path_field and value.startswith('/'):
        return True
    # These typed values can resemble extensionless paths. Keep checking explicit machine paths.
    web_url = (field in ('uri', 'url') or field.endswith('_url')) and _WEB_URL.fullmatch(value)
    pointer = field == 'reference_pointer' and _REFERENCE_POINTER.fullmatch(value)
    if web_url or pointer:
        return _MACHINE_PATH.search(value) is not None
    if source_content and not path_field:
        return _MACHINE_PATH.search(value) is not None or _LABELLED_PATH.search(value) is not None
    return _PATH.search(value) is not None


def check(contribution: dict) -> None:
    """Check the expanded contribution, including JSON inside its artifacts and source locators."""
    try:
        user = getpass.getuser().casefold()
    except (KeyError, OSError):
        user = ''

    def inspect_yaml(source, root):
        # Inspect the decoded values and the original text outside scalars, including comments.
        pending, seen, spans = [(root, '', '', False)], set(), set()
        while pending:
            node, field, parent, source_content = pending.pop()
            identity = (id(node), field, parent, source_content)
            if identity in seen:
                continue
            seen.add(identity)
            if isinstance(node, yaml.ScalarNode):
                spans.add((node.start_mark.index, node.end_mark.index))
                inspect(node.value, field, parent, source_content)
            elif isinstance(node, yaml.SequenceNode):
                pending.extend((item, field, parent, source_content) for item in node.value)
            elif isinstance(node, yaml.MappingNode):
                source_content = source_content or field in _SOURCE_METADATA
                for key, item in node.value:
                    name = key.value.casefold() if isinstance(key, yaml.ScalarNode) else ''
                    pending.append((key, '', '', False))
                    pending.append((item, name, field, source_content))
        end = 0
        for start, stop in sorted(spans):
            inspect(source[end:start])
            end = stop
        inspect(source[end:])

    def inspect(value: object, field: str = '', parent: str = '', source_content: bool = False) -> None:
        if isinstance(value, dict):
            source_content = source_content or field in _SOURCE_METADATA
            for key, item in value.items():
                inspect(key)
                inspect(item, key.casefold(), field, source_content)
        elif isinstance(value, list):
            for item in value:
                inspect(item, field, parent, source_content)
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
            source_content = (source_content or (parent, field) in _SOURCE_TEXT
                              or (field == 'excerpt' and _SOURCE_ID.fullmatch(parent) is not None))
            if _local_path(value, field, source_content):
                raise ValueError('Cannot send a contribution containing a local path.')
            account = field in ('username', 'user', 'login', 'account') and value.casefold() == user
            if user and (account or any(m[1].rstrip('.').casefold() == user for m in _ACCOUNT.finditer(value))):
                raise ValueError('Cannot send a contribution containing the local account name.')

    inspect(contribution)
