"""Public scholarly source resolution and layout-preserving extraction.

Required deterministic helpers promoted from Canary's working source modules.
No provider, ledger, worker-service or experiment dependencies; no paid content.
"""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import escape
from html.parser import HTMLParser
import hashlib
import io
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import textwrap
import threading
import time
import unicodedata
from typing import NamedTuple
from urllib.parse import quote, unquote, urljoin, urlsplit
from xml.etree import ElementTree
import xml.etree.ElementTree as ET

import httpx
from pypdf import PdfReader

from .pdf_capacity import CopySuperseded, conversion_slot


class PaperCopy(NamedTuple):
    raw: bytes
    kind: str
    url: str
    extraction: tuple[str, int, list[int], str] | None


PUBLIC_DOWNLOAD_TIMEOUT_SECONDS = 10
MAX_HTML_TABLE_EXPANSION = 100_000
PUBLIC_SSL_CONTEXT = httpx.create_ssl_context(trust_env=False)
_PUBLIC_DOWNLOAD_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="coverage-public-copy")
_PUBLIC_METADATA_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="coverage-public-metadata")

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
SKIP = {"script", "style", "nav", "header", "footer", "aside", "form", "button", "noscript"}
BLOCKS = {"p", "li", "pre", "blockquote", "figcaption", "table", "math", "h1", "h2", "h3", "h4", "h5", "h6"}
PARAGRAPH_BLOCK_STARTS = {"address", "article", "aside", "blockquote", "details", "div", "dl", "fieldset",
    "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup", "hr",
    "main", "menu", "nav", "ol", "p", "pre", "search", "section", "table", "ul"}
BODY_MARKERS = {"articlebody", "articlecontent", "articletext", "arttext", "articlesections",
                "htmlbody", "fulltext", "fullarticle", "mainarticle"}
SCIENCE = re.compile(r"\b(introduction|background|method(?:s|ology)?|materials|results|discussion|conclusions?|"
                     r"experimental|theory|analysis|case study|literature review|findings)\b", re.I)
PREVIEW_MARKER = re.compile(r"article[- ]preview|section snippets|access through your organization|purchase this article|preview\s+of\s+subscription\s+content", re.I)
ACCESS_PROMPT = re.compile(r"\b(access denied|verify you are human|checking your browser|"
                           r"sign in to (?:read|access)|subscribe to (?:read|access)|"
                           r"purchase (?:this|the) article|preview of subscription content|enable javascript to continue)\b", re.I)
ARTICLE_LOCATOR_FIELD = re.compile(r"<input\b[^>]*\sname\s*=\s*['\"]?redirectURL(?=['\"\s/>])", re.I)


@dataclass
class _Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)


class _ArticleParser(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.root = _Node("document")
        self.stack = [self.root]
        self.metadata = {}
        self.html = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
        self.feed(self.html)

    def handle_starttag(self, tag, attrs):
        if tag in PARAGRAPH_BLOCK_STARTS:
            for index in range(len(self.stack) - 1, 0, -1):
                current = self.stack[index].tag
                if current == "p":
                    del self.stack[index:]
                    break
                if current in {"button", "table", "td", "th", "caption", "template", "html",
                               "applet", "object", "marquee", "svg", "math"}:
                    break  # Do not close an outer paragraph across nested content.
        # HTML permits omitted cell/row/group endings. Limit implicit closure
        # to the nearest table so an inner table cannot close an outer cell.
        if tag in {"td", "th", "tr", "thead", "tbody", "tfoot"}:
            table = next((index for index in range(len(self.stack) - 1, 0, -1)
                          if self.stack[index].tag == "table"), None)
            if table is not None:
                if tag in {"thead", "tbody", "tfoot"}:
                    del self.stack[table + 1:]
                else:
                    endings = {"td", "th"} if tag in {"td", "th"} else {"tr"}
                    for index in range(len(self.stack) - 1, table, -1):
                        if self.stack[index].tag in endings:
                            del self.stack[index:]
                            break
        values = {key: value or "" for key, value in attrs}
        node = _Node(tag, values)
        self.stack[-1].children.append(node)
        if tag == "meta":
            name = (values.get("name") or values.get("property") or "").lower()
            if name and values.get("content"):
                self.metadata.setdefault(name, []).append(values["content"])
        if tag not in VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for index in range(len(self.stack)-1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _walk(node):
    if _skip(node):
        return
    yield node
    for child in node.children:
        if isinstance(child, _Node):
            yield from _walk(child)


def _skip(node):
    return (node.tag in SKIP or "hidden" in node.attrs or node.attrs.get("aria-hidden") == "true"
            or node.attrs.get("role") in ("navigation", "complementary"))


def _plain(node):
    def content(current):
        if _skip(current):
            return ""
        text = "".join(child if isinstance(child, str) else content(child)
                       for child in current.children)
        # Inline markup contributes no new characters; blocks/cells need a
        # separator so adjacent paragraphs and measurements cannot fuse.
        boundaries = BLOCKS | {"div", "section", "br", "hr", "td", "th", "tr", "caption", "dt", "dd"}
        return " " + text + " " if current.tag in boundaries else text

    return " ".join(content(node).split())


def _compact_table(table, preserve_source=False):
    """Retain source table markup/cells when logical blank padding would amplify it."""
    tags = {"table", "caption", "head", "title", "label", "thead", "tbody", "tfoot", "tr", "th", "td", "row", "cell", "entry"}
    def content(node):
        if _skip(node):
            return ""
        text = "".join(escape(re.sub(r"\s+", " ", child), quote=False) if isinstance(child, str) else content(child)
                       for child in node.children)
        if node.tag not in tags and (not preserve_source or node.tag in {"b", "bold", "i", "italic", "em", "emphasis", "strong", "span", "hi"}):
            boundaries = BLOCKS | {"div", "section", "br", "hr"}
            return " " + text + " " if node.tag in boundaries else text
        attrs = "".join(' ' + name + '="' + escape(value or "", quote=True) + '"'
                        for name, value in node.attrs.items() if preserve_source or name in {"colspan", "rowspan", "cols", "rows", "scope", "headers", "id", "role"})
        if node.tag in {"table", "thead", "tbody", "tfoot", "tgroup", "entrytbl"}:
            return "<" + node.tag + attrs + ">\n" + text.strip() + "\n</" + node.tag + ">\n"
        suffix = "\n" if node.tag in {"tr", "row", "caption", "head", "title", "label", "colspec", "spanspec", "note", "footnote", "fn"} else ""
        return "<" + node.tag + attrs + ">" + text.strip() + "</" + node.tag + ">" + suffix
    return "\n".join(line.strip() for line in content(table).splitlines() if line.strip())


def _table_cell_text(node, table_budget=None):
    def content(current):
        if _skip(current):
            return ""
        if current.tag == "table":
            # Only delimiters are added; nested rows stay inside this cell.
            return "\n[\n" + "\n".join(text for _, text in _table_blocks(current, table_budget)) + "\n]\n"
        text = "".join(child if isinstance(child, str) else content(child) for child in current.children)
        boundaries = BLOCKS | {"div", "section", "br", "hr", "td", "th", "caption", "dt", "dd"}
        return " " + text + " " if current.tag in boundaries else text
    return "\n".join(" ".join(line.split()) for line in content(node).splitlines()).strip()


def _table_blocks(table, table_budget=None):
    """Keep the literal caption and logical row/cell positions, without copying spans."""
    def source_column_model(node):
        if _skip(node) or (node is not table and node.tag == "table"):
            return False
        if node.tag in {"tgroup", "colspec", "spanspec", "entrytbl", "note", "footnote", "fn", "table-wrap-foot"}:
            return True
        if node.tag == "entry" and node.attrs:
            return True
        return any(source_column_model(child) for child in node.children if isinstance(child, _Node))
    if source_column_model(table):
        # CALS named columns/spans are not the HTML grid. Retain their actual
        # source structure/attributes rather than infer or discard associations.
        yield "table", _compact_table(table, preserve_source=True)
        return
    rows, captions = [], []
    def collect(node, group):
        if _skip(node) or (node is not table and node.tag == "table"):
            return
        if node.tag in {"caption", "head", "title", "label"}:
            captions.append(_plain(node))
        elif node.tag in {"tr", "row"}:
            rows.append((node, group))
        else:
            if node.tag in {"thead", "tbody", "tfoot"}:
                group = id(node)
            for child in node.children:
                if isinstance(child, _Node):
                    collect(child, group)
    collect(table, id(table))
    groups_remaining = {}
    for _, group in rows:
        groups_remaining[group] = groups_remaining.get(group, 0) + 1
    def span(cell, name):
        try:
            alias = {"rowspan": "rows", "colspan": "cols"}.get(name, name) if cell.tag == "cell" else name
            value = int(cell.attrs.get(name, cell.attrs.get(alias, "1")))
            return value if value >= 0 else 1
        except (TypeError, ValueError):
            return 1
    # Count only literal source cells. No logical padding/copies/search happens
    # until a conservative bound covers grid retention and final rectangular output.
    row_cells, group_total, group_max, spanning_groups = [], {}, {}, set()
    for row, group in rows:
        cells = [cell for cell in row.children if isinstance(cell, _Node) and cell.tag in {"td", "th", "cell", "entry"} and not _skip(cell)]
        if any((isinstance(child, str) and child.strip()) or
               (isinstance(child, _Node) and child.tag not in {"td", "th", "cell", "entry"} and _plain(child)) for child in row.children):
            yield "table", _compact_table(table, preserve_source=True)
            return
        row_cells.append((cells, group))
        width = sum(min(1000, max(1, span(cell, "colspan"))) for cell in cells)
        group_total[group] = group_total.get(group, 0) + width
        group_max[group] = max(group_max.get(group, 0), width)
        if groups_remaining[group] > 1 and any(span(cell, "rowspan") != 1 for cell in cells):
            spanning_groups.add(group)
    if not any(cells for cells, _ in row_cells) and _plain(table):
        yield "table", _compact_table(table, preserve_source=True)
        return
    width_bound = max((group_total[group] if group in spanning_groups else group_max[group] for group in group_total), default=0)
    expansion = 6 * len(rows) * width_bound
    if table_budget is None:
        table_budget = [MAX_HTML_TABLE_EXPANSION]
    if expansion > table_budget[0]:
        yield "table", _compact_table(table)
        return
    table_budget[0] -= expansion
    for caption in captions:
        if caption:
            yield "caption", caption
    occupied, previous_group, grid = {}, None, []
    for cells, group in row_cells:
        if group != previous_group:
            occupied = {}
        values = {column: "" for column in occupied}
        next_occupied = {column: count - 1 for column, count in occupied.items() if count > 1}
        column = 0
        for cell in cells:
            # Match HTML's column-span limit before expanding public markup.
            colspan = min(1000, max(1, span(cell, "colspan")))
            while True:
                conflict = next((column + offset for offset in range(colspan) if column + offset in values), None)
                if conflict is None:
                    break
                column = conflict + 1  # Skip checked gaps instead of rescanning them one start at a time.
            rowspan = span(cell, "rowspan") or groups_remaining[group]
            rowspan = min(rowspan, groups_remaining[group])
            values[column] = _table_cell_text(cell, table_budget)
            for offset in range(colspan):
                values.setdefault(column + offset, "")
                if rowspan > 1:
                    next_occupied[column + offset] = rowspan - 1
            column += colspan
        grid.append(values)
        occupied, previous_group = next_occupied, group
        groups_remaining[group] -= 1
    width = max((max(row, default=-1) + 1 for row in grid), default=0)
    for row in grid:
        if row:
            yield "tr", " | ".join(row.get(column, "") for column in range(width))


def _blocks(node, table_budget=None):
    if table_budget is None:
        table_budget = [MAX_HTML_TABLE_EXPANSION]
    if _skip(node):
        return
    if node.tag == "table":
        yield from _table_blocks(node, table_budget)
        return
    if node.tag in BLOCKS and not any(descendant.tag == "table" for descendant in _walk(node)):
        text = _plain(node)
        if text:
            yield node.tag, text
        return
    structural = BLOCKS | {"div", "section", "article", "main", "ul", "ol", "dl", "dt", "dd", "figure", "details", "summary"}
    inline = []
    def flush():
        text = _plain(_Node("inline", children=inline))
        inline.clear()
        if text:
            yield "p", text
    for child in node.children:
        if isinstance(child, _Node) and _skip(child):
            continue
        if isinstance(child, _Node) and (child.tag in structural or
                any(descendant.tag in structural for descendant in _walk(child))):
            yield from flush()
            yield from _blocks(child, table_budget)
        else:
            inline.append(child)
    yield from flush()


def _normalize(value):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())


def _doi(value):
    match = re.search(r"10\.[0-9]{4,9}/[^\s<>\"]+", unquote(value), re.I)
    return match[0].lower().rstrip(".") if match else ""


def _doi_conflicts(expected, declared, title_matches):
    if not expected or not declared or expected in declared:
        return False
    # A Zenodo concept DOI can resolve to a page that declares a version DOI.
    prefix = "10.5281/zenodo."
    return not (title_matches and expected.startswith(prefix) and all(doi.startswith(prefix) for doi in declared))


class HTMLAccessError(ValueError):
    """The response requires browser interaction or additional access."""


class HistoricalBodyMismatch(ValueError):
    """No retrieved copy matched the recorded original body."""


class PublicationIdentityError(ValueError):
    def __init__(self, message, *, public_timeout_seen=False):
        super().__init__(message)
        self.public_timeout_seen = public_timeout_seen


class RetryablePublicDownloadError(RuntimeError):
    def __init__(self, message, *, public_timeout_seen=False, publication_identity_reason=None, retry_not_before=0):
        super().__init__(message)
        self.public_timeout_seen = public_timeout_seen
        self.publication_identity_reason = publication_identity_reason
        self.retry_not_before = retry_not_before


_PUBLIC_COPY_FAILURES = (PublicationIdentityError, HTMLAccessError, RetryablePublicDownloadError,
                         httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)


class _PublicCopyFailures:
    def __init__(self):
        self.identity = set()
        self.access = set()
        self.retryable = set()
        self.timed_out = False
        self.retry_not_before = 0

    def record(self, error):
        if isinstance(error, PublicationIdentityError):
            self.identity.add(str(error))
        elif isinstance(error, HTMLAccessError):
            self.access.add(str(error))
        elif isinstance(error, RetryablePublicDownloadError):
            self.retryable.add(str(error))
            self.timed_out |= error.public_timeout_seen
            self.retry_not_before = max(self.retry_not_before, error.retry_not_before)
            if error.publication_identity_reason:
                self.identity.add(error.publication_identity_reason)
        elif isinstance(error, httpx.TimeoutException):
            self.timed_out = True
            self.retryable.add("Public full-text request timed out.")
        else:
            self.retryable.add(f"Public full-text connection failed ({type(error).__name__}).")

    def raise_if_any(self):
        identity_reason = " ".join(sorted(self.identity))
        if self.retryable:
            raise RetryablePublicDownloadError(
                " ".join(sorted(self.retryable | self.access)), public_timeout_seen=self.timed_out,
                publication_identity_reason=identity_reason or None, retry_not_before=self.retry_not_before)
        if self.access:
            reason = " ".join(sorted(self.access))
            if identity_reason:
                reason += f" Other copy identity checks: {identity_reason}"
            raise HTMLAccessError(reason)
        if identity_reason:
            raise PublicationIdentityError(identity_reason)


def _name_words(text):
    plain = ''.join(char for char in unicodedata.normalize('NFKD', text) if not unicodedata.combining(char))
    return re.findall(r'[^\W\d_]+', plain.casefold())


def _author_keys(names):
    # Publisher metadata often writes surnames first, separated by a comma.
    return {words[-1] for name in names if (words := _name_words(name.partition(',')[0]))}


def _catalog_authors(expected):
    names = ((entry.get('author') or {}).get('display_name') for entry in expected.get('authorships') or [])
    return _author_keys(name for name in names if isinstance(name, str))


def _catalog_title(expected):
    return _normalize(expected.get('title') or expected.get('display_name') or '')


def _dissertation_conflict(expected):
    return expected.get('type') in {'article', 'conference-paper', 'proceedings-article'}


def _check_identity(expected, kind, *, titles=(), dois=(), authors=(), years=(), required=True):
    expected = expected or {}
    doi, title = _doi(expected.get('doi') or ''), _catalog_title(expected)
    titles = {_normalize(value) for value in titles} - {''}
    dois = {_doi(value) for value in dois} - {''}
    if _doi_conflicts(doi, dois, title in titles):
        raise PublicationIdentityError(f"{kind} DOI does not match the requested publication.")
    if title and titles and title not in titles:
        raise PublicationIdentityError(f"{kind} title does not match the requested publication.")
    if required and (doi or title or expected.get('id')) and not (title in titles or doi in dois):
        raise PublicationIdentityError(f"{kind} lacks a matching publication title or DOI.")
    expected_authors, actual_authors = _catalog_authors(expected), _author_keys(authors)
    if expected_authors and actual_authors and expected_authors.isdisjoint(actual_authors):
        raise PublicationIdentityError(f"{kind} authors do not match the requested publication.")
    year = str(expected.get('publication_year') or '')
    declared = {match[0] for value in years if (match := re.match(r'(?:18|19|20)[0-9]{2}\b', value.strip()))}
    # Online publication and issue assignment can fall in adjacent years.
    if declared and re.fullmatch(r"[0-9]{4}", year) and all(abs(int(value) - int(year)) > 1 for value in declared):
        observed = ', '.join(sorted(declared))
        raise PublicationIdentityError(f"{kind} publication year {observed} conflicts with the catalog year {year}.")


def _identity(parser, expected, *, required=False):
    meta = parser.metadata
    titles = [value for name in ('citation_title', 'prism.title', 'dc.title', 'dcterms.title') for value in meta.get(name, [])]
    dois = [value for name in ('citation_doi', 'prism.doi', 'dc.identifier') for value in meta.get(name, [])]
    if not titles and not any(_doi(value) for value in dois):
        titles = [_plain(node) for node in _walk(parser.root) if node.tag == 'h1']
        # Access messages in article metadata pages can be site-wide boilerplate.
        if ARTICLE_LOCATOR_FIELD.search(parser.html) and "article locator" in parser.html.casefold():
            raise HTMLAccessError("Article Locator requires a JavaScript redirect.")
        if not meta.get('citation_pdf_url') and ACCESS_PROMPT.search(parser.html):
            headings = [_plain(node) for node in _walk(parser.root) if node.tag == 'title'] + titles
            prompt = ACCESS_PROMPT.search(" ".join(headings))
            if not prompt and not titles:
                prompt = ACCESS_PROMPT.search(_plain(parser.root))
            if prompt:
                raise HTMLAccessError(f"HTML access prompt: {prompt[0]}.")
    _check_identity(expected, 'HTML', titles=titles, dois=dois, authors=meta.get('citation_author', []),
                    years=meta.get('citation_publication_date', []), required=required)
    if meta.get('citation_dissertation_institution') and _dissertation_conflict(expected or {}):
        raise PublicationIdentityError("HTML identifies a dissertation for an article record.")


def citation_pdf_urls(raw, expected=None):
    """Return scholarly PDF metadata links after available identity checks."""
    parser = _ArticleParser(raw)
    _identity(parser, expected)
    return list(dict.fromkeys(parser.metadata.get("citation_pdf_url", [])))


def article_text(raw, expected=None):
    """Return complete static article paragraphs/headings, or raise ValueError.

    expected optionally supplies doi/title (or an OpenAlex work object).
    Abstract-only landing pages and access challenges never count as full text.
    """
    parser = _ArticleParser(raw)
    _identity(parser, expected, required=True)
    candidates = []
    for node in _walk(parser.root):
        markers = [_normalize(value) for name in ("id", "class", "itemprop")
                   for value in (node.attrs.get(name) or "").split()]
        if node.tag == "article" or any(any(marker.endswith(body) for body in BODY_MARKERS) for marker in markers):
            candidates.append(node)
    prompts = set()
    for node in candidates:
        blocks = list(_blocks(node))
        section = False
        substantive = False
        for tag, text in blocks:
            if tag in {"h2", "h3", "h4", "h5", "h6"}:
                section = bool(SCIENCE.search(text))
            elif section and text:
                substantive = True
        text = "\n\n".join(value for _, value in blocks)
        if prompt := ACCESS_PROMPT.search(text):
            prompts.add(prompt[0])
        elif substantive and text:
            return text
    if prompts:
        raise HTMLAccessError(f"HTML access prompt: {', '.join(sorted(prompts))}.")
    raise ValueError("HTML has no accessible full article sections beyond the abstract")


def public_url(url, resolver=socket.getaddrinfo):
    """Accept public HTTP(S) only, including every redirect destination."""
    if not isinstance(url, str) or len(url) > 8192:
        raise ValueError("Invalid content URL")
    if any(key and key in unquote(url) for key in
           (os.environ.get("OPENALEX_API_KEY"), os.environ.get("DEEPSEEK_API_KEY"),
            os.environ.get("MUSE_API_KEY"))):
        raise ValueError("A source credential cannot appear in a public URL")
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.password or parsed.port not in (None, 80, 443)):
        raise ValueError("Invalid content URL")
    if parsed.hostname in ("api.openalex.org", "content.openalex.org"):
        raise ValueError("Remote OpenAlex full-paper downloads are disabled")
    addresses = resolver(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80),
                         type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(row[4][0]).is_global for row in addresses):
        raise ValueError("Content URL must resolve to public addresses")
    return url


def content_kind(raw):
    if raw[:1024].lstrip().startswith(b"%PDF-") and b"%%EOF" in raw[-4096:]:
        return "application/pdf"
    if raw.lstrip().startswith(b"<"):
        try:
            root = ElementTree.fromstring(raw)
        except ElementTree.ParseError:
            return None
        if root.tag.rsplit("}", 1)[-1].lower() == "html":
            return None
        tags = {element.tag.rsplit("}", 1)[-1].lower() for element in root.iter()}
        body = any(element.tag.rsplit("}", 1)[-1].lower() == "body" and
                   " ".join(element.itertext()).strip() for element in root.iter())
        tei_text = any(element.tag.rsplit("}", 1)[-1].lower() == "text" and
                       " ".join(element.itertext()).strip() for element in root.iter())
        if ({"article", "body"} <= tags and body) or ({"tei", "text"} <= tags and tei_text):
            return "application/xml"
    return None


class _PaperLinks(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.metadata, self.links = {}, []
        self.feed(raw.decode("utf-8", errors="replace"))

    def handle_starttag(self, tag, attrs):
        values = {key: value or "" for key, value in attrs}
        if tag == "meta":
            name = (values.get("name") or values.get("property") or "").casefold()
            self.metadata.setdefault(name, []).append(values.get("content", ""))
        href = values.get("href", "")
        if tag in ("a", "link") and (re.search(r"\.pdf(?:[?#]|$)", unquote(href), re.I)
                or values.get("type", "").casefold() == "application/pdf"):
            self.links.append(href)


def repository_pdf_urls(raw, expected):
    """Discover real PDF anchors only on an identified paper's landing page."""
    parser = _PaperLinks(raw)
    expected = expected or {}
    doi = normalized_doi(expected.get("doi"))
    actual_dois = {normalized_doi(match[0]) for key in ("citation_doi", "prism.doi", "dc.identifier", "eprints.id_number")
                  for value in parser.metadata.get(key, [])
                  for match in re.finditer(r"10\.[0-9]{4,9}/[^\s<>\"]+", unquote(value), re.I)}
    normalize = lambda value: re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())
    title = normalize(expected.get("title") or expected.get("display_name") or "")
    titles = {normalize(value) for key in ("citation_title", "dc.title", "dcterms.title", "eprints.title", "prism.title", "og:title")
              for value in parser.metadata.get(key, [])}
    if _doi_conflicts(doi, actual_dois, title in titles) or (title and titles and title not in titles):
        return []
    if not ((doi and doi in actual_dois) or (title and title in titles)):
        return []
    return list(dict.fromkeys(parser.links))


def _pdf_title_matches(title, page):
    if title in _normalize(page):
        return True
    # Preserve ordinary one-letter words. A detached mark can sit beyond the last word of a wrapped line.
    return any(title in _normalize(page[:glyph.start()] + page[glyph.end():])
               for glyph in re.finditer(r'(?<=\S)(?:[ \t]{2,}|\t)[A-Z](?=[ \t]*\n[ \t]*\w)', page))


def _pdf_identity(text, pages, expected):
    expected = expected or {}
    title, doi = _catalog_title(expected), _doi(expected.get('doi') or '')
    if not (title or doi or expected.get('id')):
        return
    page_parts = re.split(r'(?m)^\[PDF page [1-3]\]\n\n', text, maxsplit=3)
    first_pages = page_parts[1:3] if len(page_parts) > 1 else page_parts
    section = r'(?im)^[ \t]*(?:abstract|resumo|(?:1[.]?[ \t]+)?introduction)[ \t]*(?:[:.—–]|$)'
    front = [re.split(section, page, maxsplit=1)[0][:3000] for page in first_pages]
    doi_value = r'10\.[0-9]{4,9}/[^\s<>"]+'
    doi_url = r'https?://(?:dx\.)?doi\.org/'
    dois = {_doi(match[0]) for page in front for match in re.finditer(
        rf'(?im)(?:^[ \t]*(?:{doi_url})?|\bdoi[ \t]*:[ \t]*){doi_value}', page)}
    if doi and not dois:
        # A first-page footer can follow the abstract. Require a standalone, unambiguous DOI outside citations.
        first_page = re.split(r'(?im)^[ \t]*(?:references|bibliography)[ \t]*$', first_pages[0], maxsplit=1)[0]
        footer_dois = {_doi(match[0]) for match in re.finditer(
            rf'(?im)^[ \t]*(?:{doi_url}|doi[ \t]*:[ \t]*){doi_value}[ \t]*$', first_page)}
        if len(footer_dois) == 1:
            dois = footer_dois
    if doi not in dois:
        title_matches = title and any(_pdf_title_matches(title, page) for page in front)
        if _doi_conflicts(doi, dois, title_matches):
            raise PublicationIdentityError("PDF DOI does not match the requested publication.")
        if not title_matches:
            raise PublicationIdentityError("PDF front matter lacks a matching publication title or DOI.")

    # The reported degree cover shares the conference paper's title and first author.
    cover = _normalize(front[0])
    thesis = re.search(r'(?:thesis|dissertation)(?:submitted|presented)|submittedinpartialfulfil+ment|'
                       r'mastersdegreein|masterofsciencedegree|dissertaçãodemestrado|tesededoutoramento', cover)
    if thesis and _dissertation_conflict(expected):
        raise PublicationIdentityError("PDF identifies a thesis for an article record.")
    year = expected.get('publication_year')
    if thesis and year and (dated := re.search(r'\b((?:18|19|20)[0-9]{2})\s*\Z', front[0])):
        if int(dated[1]) != year:
            raise PublicationIdentityError(f"PDF cover year {dated[1]} conflicts with the catalog year {year}.")

    biblio = expected.get('biblio')
    if isinstance(biblio, dict):
        start, end = str(biblio.get('first_page')), str(biblio.get('last_page'))
        if re.fullmatch(r'[0-9]{1,7}', start) and re.fullmatch(r'[0-9]{1,7}', end):
            recorded = int(end) - int(start) + 1
            # Identical page values may be an article number. Ranges allow ordinary layout differences.
            if recorded > 1 and abs(pages - recorded) >= 8 and max(pages, recorded) > 3 * min(pages, recorded):
                raise PublicationIdentityError(f"PDF has {pages} pages and the catalog records {recorded} pages.")

    authors = _catalog_authors(expected)
    if authors and doi not in dois and authors.isdisjoint(_name_words('\n'.join(front))):
        raise PublicationIdentityError("PDF front matter lacks a matching catalog author.")


def _check_copy(cancelled):
    if cancelled is not None and cancelled.is_set():
        raise CopySuperseded()


def _validate_paper_copy(raw, kind, expected, *, cancelled=None):
    """Validate before selecting a copy, including PDFs found on HTML landings."""
    _check_copy(cancelled)
    if kind == "application/pdf":
        text, pages, blank = _pdf_text(raw, cancelled=cancelled)
        extraction = text, pages, list(blank), "pdf"
    elif kind in ("application/xml", "text/xml", "application/tei+xml"):
        text = _xml_text(raw, expected)
        extraction = text, 0, [], "xml"
    elif kind == "text/html":
        text = article_text(raw, expected)
        extraction = text, 0, [], "html"
    else:
        raise ValueError("Unsupported paper body")
    if PREVIEW_MARKER.search(text):
        raise ValueError("Paper copy is a subscription preview")
    if len(text.strip()) < 500:
        raise ValueError("Too little source text for paper investigation")
    if kind == "application/pdf":
        _pdf_identity(text, pages, expected)
    return extraction


def _public_retry_after(value):
    if not value:
        return 0
    value = value.strip()
    try:
        if value.isascii() and value.isdigit():
            deadline = time.time() + int(value)
            datetime.fromtimestamp(deadline, timezone.utc)
            return deadline
        date = parsedate_to_datetime(value)
        return (date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


def public_download(client, url, resolver, expected=None, discover_pdf=True, *, cancelled=None, pdf_only=False,
                    body_sha256=None):
    for _ in range(6):
        _check_copy(cancelled)
        try:
            public_url(url, resolver)
        except socket.gaierror as error:
            if error.errno == socket.EAI_AGAIN:
                raise RetryablePublicDownloadError("Public full-text DNS lookup temporarily failed.") from error
            raise
        # Explicitly empty credentials. Redirects are checked before following;
        # they never change the provider client's redirect/retry behavior.
        with client.stream("GET", url, headers={"User-Agent": "Canary/0.1 paper retrieval"},
                           timeout=PUBLIC_DOWNLOAD_TIMEOUT_SECONDS, follow_redirects=False) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                if not location:
                    raise ValueError("Missing content redirect")
                url = urljoin(url, location)
                continue
            if response.status_code in (408, 429, 500, 502, 503, 504):
                raise RetryablePublicDownloadError(
                    f"Public full-text server returned HTTP {response.status_code}.",
                    retry_not_before=_public_retry_after(response.headers.get("Retry-After")))
            if response.status_code != 200:
                raise ValueError("Content unavailable")
            def chunks():
                for chunk in response.iter_bytes():
                    _check_copy(cancelled)
                    yield chunk
            raw = b''.join(chunks())
            _check_copy(cancelled)
            if body_sha256 and hashlib.sha256(raw).hexdigest() == body_sha256:
                return PaperCopy(raw, content_kind(raw) or "text/html", url, None)
            kind = content_kind(raw)
            if kind is None:
                failures = _PublicCopyFailures()
                # Metadata-listed OA landing pages can expose a scholarly PDF
                # link or the full article itself; an abstract is insufficient.
                if discover_pdf:
                    explicit = citation_pdf_urls(raw, expected)
                    discovered = repository_pdf_urls(raw, expected)
                    for link in dict.fromkeys([*explicit, *discovered]):
                        try:
                            result = public_download(client, urljoin(url, link), resolver, expected, False,
                                                     cancelled=cancelled, body_sha256=body_sha256)
                            if body_sha256 or result.kind == "application/pdf" or (link in explicit and not pdf_only):
                                return result
                        except _PUBLIC_COPY_FAILURES as error:
                            failures.record(error)
                        except (httpx.HTTPError, ValueError, OSError, AccessFailure):
                            continue
                if body_sha256:
                    raise HistoricalBodyMismatch("Original body SHA-256 mismatch.")
                try:
                    extraction = _validate_paper_copy(raw, "text/html", expected, cancelled=cancelled)
                except ValueError as exc:
                    if isinstance(exc, (PublicationIdentityError, HTMLAccessError)):
                        failures.record(exc)
                    failures.raise_if_any()
                    raise
                if pdf_only:
                    failures.raise_if_any()
                kind = "text/html"
            else:
                if body_sha256:
                    raise HistoricalBodyMismatch("Original body SHA-256 mismatch.")
                extraction = _validate_paper_copy(raw, kind, expected, cancelled=cancelled)
            if pdf_only and kind != "application/pdf":
                raise ValueError("PDF-only location did not yield a PDF")
            return PaperCopy(raw, kind, url, extraction)
    raise ValueError("Too many content redirects")


def pmc_identifier(value, explicit=False):
    """Recover a PMCID only from its external-ID field or a PMC repository identity."""
    if not isinstance(value, str):
        return None
    value = unquote(value).strip()
    match = re.fullmatch(r"(?:pmh:)?oai:pubmedcentral\.nih\.gov:(?:PMC)?([1-9][0-9]*)", value, re.I)
    if match:
        return "PMC" + match[1]
    if explicit:
        match = re.fullmatch(r"(?:PMC)?([1-9][0-9]*)", value, re.I)
        if match:
            return "PMC" + match[1]
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
        return None
    host = parsed.hostname
    pattern = None
    if host in ("www.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov"):
        pattern = r"/pmc/articles/(?:PMC)?([1-9][0-9]*)(?:/.*)?"
    elif host == "pmc.ncbi.nlm.nih.gov":
        pattern = r"/articles/(?:PMC)?([1-9][0-9]*)(?:/.*)?"
    elif host in ("europepmc.org", "www.europepmc.org"):
        pattern = r"/(?:articles/|article/PMC/)(PMC[1-9][0-9]*)(?:/.*)?"
    match = re.fullmatch(pattern, parsed.path, re.I) if pattern else None
    if match:
        return "PMC" + match[1].upper().removeprefix("PMC")
    return None


def raw_pdf_candidates(work):
    """Legacy location hints authorize only literal HTTP(S) PDF candidates."""
    locations = [work.get("best_oa_location"), work.get("primary_location"), *(work.get("locations") or [])]
    urls = []
    for location in locations:
        if not isinstance(location, dict):
            continue
        value = location.get("raw_source_name")
        if not isinstance(value, str) or value != value.strip() or any(c.isspace() for c in value):
            continue
        parsed = urlsplit(value)
        if (parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username and not parsed.password
                and parsed.path.casefold().endswith(".pdf")):
            urls.append(value)
    return list(dict.fromkeys(urls))


def public_candidates(work):
    locations = []
    best = work.get("best_oa_location")
    if isinstance(best, dict):
        locations.append(best)
    primary = work.get("primary_location")
    remaining = ([primary] if isinstance(primary, dict) else []) + [
        location for location in (work.get("locations") or []) if isinstance(location, dict)]
    locations.extend(location for location in remaining if location.get("is_oa") is True)
    others = [location for location in remaining if location.get("is_oa") is not True]
    urls = [location["pdf_url"] for location in locations
            if isinstance(location.get("pdf_url"), str) and location["pdf_url"]]
    access = work.get("open_access")
    if isinstance(access, dict) and isinstance(access.get("oa_url"), str) and access["oa_url"]:
        urls.append(access["oa_url"])
    # Location identities also authorize canonical repository copies when the
    # external pmcid field is missing or a legacy landing URL is obsolete.
    ids = work.get("ids")
    pmcids = [pmc_identifier(ids.get("pmcid"), explicit=True)] if isinstance(ids, dict) else []
    for location in locations + others:
        pmcids.extend(pmc_identifier(location.get(key)) for key in ("id", "pdf_url", "landing_page_url"))
    canonical = []
    for pmcid in dict.fromkeys(identifier for identifier in pmcids if identifier):
        canonical.extend(["https://europepmc.org/api/getPdf?pmcid=" + pmcid,
                          "https://europepmc.org/articles/" + pmcid + "?pdf=render",
                          "https://www.ebi.ac.uk/europepmc/webservices/rest/" + pmcid + "/fullTextXML",
                          "https://pmc.ncbi.nlm.nih.gov/articles/" + pmcid + "/",
                          "https://europepmc.org/articles/" + pmcid])
    urls = canonical + urls
    for location in locations:
        landing = location.get("landing_page_url", "")
        if isinstance(landing, str) and landing:
            urls.append(landing)
    # OA metadata is a preference, not proof of current access. Try remaining
    # work-authorized locations too; actual downloaded content decides admission.
    for location in others:
        for key in ("pdf_url", "landing_page_url"):
            url = location.get(key)
            if isinstance(url, str) and url:
                urls.append(url)
    # Authoritative arXiv IDs and abstract URLs identify the same free PDF.
    arxiv_ids = [ids.get("arxiv", "")] if isinstance(ids, dict) else []
    for location in locations + others:
        value = location.get("id", "")
        if isinstance(value, str) and value.casefold().startswith("pmh:oai:arxiv.org:"):
            arxiv_ids.append(value.split(":", 3)[-1])
    for url in list(urls):
        parsed = urlsplit(url)
        if parsed.hostname in ("arxiv.org", "www.arxiv.org") and parsed.path.startswith("/abs/"):
            arxiv_ids.append(parsed.path[5:])
    for identifier in arxiv_ids:
        if isinstance(identifier, str) and re.fullmatch(
                r"(?:[0-9]{4}\.[0-9]{4,5}|[a-zA-Z.-]+/[0-9]{7})(?:v[0-9]+)?", identifier):
            urls.insert(0, "https://arxiv.org/pdf/" + identifier)
    return list(dict.fromkeys([*urls, *raw_pdf_candidates(work)]))


def normalized_doi(value):
    if not isinstance(value, str):
        return ""
    value = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", unquote(value.strip()), flags=re.I)
    return value.casefold() if re.fullmatch(r"10\.[0-9]{4,9}/[^\s]+", value) else ""


def free_metadata_candidates(work, client, resolver, provider):
    """One free exact-DOI lookup; never broaden the research question."""
    doi = normalized_doi(work.get("doi"))
    if not doi:
        return []

    try:
        if provider == "crossref":
            url = "https://api.crossref.org/works/" + quote(doi, safe="")
            params = None
        else:
            url = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
            literal = doi.replace("\\", "\\\\").replace('"', '\\"')
            params = {"query": 'DOI:"' + literal + '"', "format": "json", "resultType": "core"}
        public_url(url, resolver)
        response = client.get(url, params=params, headers={"User-Agent": "Canary/0.1 paper retrieval"},
                              timeout=10, follow_redirects=False)
        if response.status_code != 200:
            return []
        data = response.json()
        if provider == "crossref":
            record = data.get("message", {})
            if not isinstance(record, dict) or normalized_doi(record.get("DOI")) != doi:
                return []
            return [link["URL"] for link in record.get("link", []) if isinstance(link, dict)
                    and isinstance(link.get("URL"), str) and link.get("content-type") in
                    (None, "unspecified", "application/pdf", "application/xml", "text/xml", "text/html")]
        urls = []
        for record in data.get("resultList", {}).get("result", []):
            if not isinstance(record, dict) or normalized_doi(record.get("doi")) != doi:
                continue
            if pmc_identifier(record.get("pmcid"), explicit=True):
                urls.extend(public_candidates({"ids": {"pmcid": record["pmcid"]}}))
            for link in (record.get("fullTextUrlList") or {}).get("fullTextUrl", []):
                if (isinstance(link, dict) and isinstance(link.get("url"), str)
                        and str(link.get("availability", "")).casefold() in ("free", "open access")
                        and str(link.get("documentStyle", "")).casefold() in ("pdf", "xml", "html")):
                    urls.append(link["url"])
        return urls
    except (httpx.HTTPError, ValueError, OSError, KeyError, TypeError, AttributeError):
        return []


class _BorrowedPublicTransport(httpx.BaseTransport):
    """An injected server transport outlives each candidate's private client."""
    def __init__(self, transport):
        self.transport = transport

    def handle_request(self, request):
        return self.transport.handle_request(request)


def public_work_download(work, transport, resolver, *, body_sha256=None):
    """Race three free copies plus DOI metadata; only the caller saves a winner."""
    selected, choice = threading.Event(), threading.Lock()
    def client():
        return httpx.Client(trust_env=False, follow_redirects=False, verify=PUBLIC_SSL_CONTEXT,
                            transport=_BorrowedPublicTransport(transport) if transport else None)

    raw_hints = set(raw_pdf_candidates(work))

    def download(url):
        try:
            _check_copy(selected)
            with client() as public:
                options = {"body_sha256": body_sha256} if body_sha256 else {}
                result = public_download(public, url, resolver, work, cancelled=selected, pdf_only=url in raw_hints,
                                         **options)
            # Claim only after readability, preview and required identity checks,
            # and after the private client has closed successfully.
            with choice:
                _check_copy(selected)
                selected.set()
            return result
        except CopySuperseded:
            return None
        except (*_PUBLIC_COPY_FAILURES, HistoricalBodyMismatch):
            raise
        except (httpx.HTTPError, ValueError, OSError, AccessFailure):
            return None

    def metadata(provider):
        if selected.is_set():
            return []
        with client() as public:
            result = free_metadata_candidates(work, public, resolver, provider)
            return [] if selected.is_set() else result

    pending, tried, urls = {}, set(), deque(public_candidates(work))
    failures = _PublicCopyFailures()
    mismatch = None

    def fill():
        while urls and not selected.is_set() and sum(kind == "paper" for kind in pending.values()) < 3:
            url = urls.popleft()
            if url not in tried:
                tried.add(url)
                pending[_PUBLIC_DOWNLOAD_POOL.submit(download, url)] = "paper"

    try:
        fill()
        if normalized_doi(work.get("doi")):
            for provider in ("crossref", "europepmc"):
                pending[_PUBLIC_METADATA_POOL.submit(metadata, provider)] = "metadata"
        while pending:
            completed, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in completed:
                kind = pending.pop(future)
                if kind == "metadata":
                    urls.extend(future.result())
                else:
                    try:
                        result = future.result()
                    except HistoricalBodyMismatch as error:
                        mismatch = error
                        continue
                    except _PUBLIC_COPY_FAILURES as error:
                        failures.record(error)
                        continue
                    if result is not None:
                        return result, failures.timed_out
            fill()
        if mismatch is not None:
            raise mismatch
        failures.raise_if_any()
        return None, False
    finally:
        selected.set()
        # Do not wait for slow losing requests. Each running task owns and closes
        # its client; it cannot mutate the cache or the chosen response.
        for future in pending:
            future.cancel()


class AccessFailure(RuntimeError):
    pass


def _readable_unicode(text: str) -> str:
    """Keep unknown PDF/metadata glyphs visible; never guess missing characters."""
    return re.sub(r"[\ud800-\udfff]", "\ufffd", text)


def _pdf_reading_order(body: str) -> str:
    lines = body.split("\n")
    middle = max(map(len, lines)) // 2
    halves = [(line[:middle], line[middle:]) for line in lines]
    # Text across the center without a gutter separates the column regions.
    spanning = [
        index for index, (left, right) in enumerate(halves)
        if left.strip() and right.strip()
        and len(left) + len(right) - len(left.rstrip()) - len(right.lstrip()) < 4
    ]
    ordered = []
    start = 0
    for end in (*spanning, len(lines)):
        region = halves[start:end]
        # Several prose rows on both sides distinguish a gutter from aligned short cells.
        prose_rows = sum(
            len(re.findall(r"[^\W\d_]{2,}", left)) >= 4
            and len(re.findall(r"[^\W\d_]{2,}", right)) >= 4
            for left, right in region
        )
        if prose_rows >= 3:
            columns = []
            for column in (0, 1):
                text = "\n".join(row[column].rstrip() for row in region)
                columns.append(textwrap.dedent(text).strip("\n"))
            ordered.append("\n\n".join(columns))
        else:
            ordered.extend(lines[start:end])
        ordered.extend(lines[end:end + 1])
        start = end + 1
    return "\n".join(ordered)


def _native_pdf_text(
    raw: bytes, *, slot_fd: int, historical_text_sha256: str | None = None,
) -> tuple[str, int, tuple[int, ...]] | None:
    executable = shutil.which("pdftotext")
    if executable is None:
        return None
    try:
        output = subprocess.run([executable, "-layout", "-enc", "UTF-8", "-eol", "unix", "-", "-"],
                                input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
                                pass_fds=(slot_fd,)).stdout
    except (OSError, subprocess.CalledProcessError):
        return None  # Retain the existing reader when the native tool cannot read this file.
    pages = _readable_unicode(output.decode("utf-8", errors="replace")).split("\f")
    if len(pages) > 1 and not pages[-1].strip():
        pages.pop()  # A trailing separator is not an extra PDF page; blank interior pages remain.
    blank = tuple(number for number, text in enumerate(pages, 1) if not text.strip())
    if len(blank) == len(pages):
        raise AccessFailure("PDF has no extractable text; OCR is required")
    def with_page_markers(bodies):
        return "\n\n".join(f"[PDF page {number}]\n\n{body.rstrip()}" for number, body in enumerate(bodies, 1))

    # Retained evidence locators still address the originally hashed text.
    if historical_text_sha256:
        original = with_page_markers(pages)
        if hashlib.sha256(original.encode("utf-8")).hexdigest() == historical_text_sha256:
            return original, len(pages), blank
    return with_page_markers(_pdf_reading_order(body.rstrip()) for body in pages), len(pages), blank


def _pdf_text(
    raw: bytes, *, cancelled=None, historical_text_sha256: str | None = None,
) -> tuple[str, int, tuple[int, ...]]:
    with conversion_slot(cancelled) as slot_fd:
        if historical_text_sha256 is not None:
            return _pdf_text_in_slot(raw, slot_fd, historical_text_sha256=historical_text_sha256)
        return _pdf_text_in_slot(raw, slot_fd)


def _pdf_text_in_slot(
    raw: bytes, slot_fd: int, *, historical_text_sha256: str | None = None,
) -> tuple[str, int, tuple[int, ...]]:
    if not raw.lstrip().startswith(b"%PDF"):
        raise AccessFailure("download was not a PDF")
    native = _native_pdf_text(raw, slot_fd=slot_fd, historical_text_sha256=historical_text_sha256)
    if native is not None:
        return native
    try:
        reader = PdfReader(io.BytesIO(raw))
        pages, blank = [], []
        for number, page in enumerate(reader.pages, 1):
            text = page.extract_text() or ""
            # Join typographic line wraps while keeping paragraphs/page boundaries.
            text = re.sub(r"(\w)-\n(?=\w)", r"\1", text)
            text = re.sub(r"(?<!\n)\n(?!\n)", " ", text)
            text = re.sub(r"[ \t]+", " ", text).strip()
            if not text:
                blank.append(number)
            pages.append(f"[PDF page {number}]\n\n{text}")
        if not any((p.split("\n\n", 1)[-1].strip() for p in pages)):
            raise AccessFailure("PDF has no extractable text; OCR is required")
        return _readable_unicode("\n\n".join(pages)), len(pages), tuple(blank)
    except AccessFailure:
        raise
    except Exception:
        raise AccessFailure("PDF text could not be extracted completely") from None


def _xml_identity(article, namespace, expected):
    namespaces = {'': namespace.removeprefix('{').removesuffix('}')} if namespace else {}

    def values(node, path):
        return [' '.join(''.join(element.itertext()).split()) for element in node.findall(path, namespaces)]

    meta = article.find('front/article-meta', namespaces)
    if meta is not None:
        _check_identity(expected, 'XML', titles=values(meta, 'title-group/article-title'),
                        dois=values(meta, "article-id[@pub-id-type='doi']"),
                        authors=values(meta, "contrib-group/contrib[@contrib-type='author']/name/surname"),
                        years=values(meta, 'pub-date/year'))
    else:
        _check_identity(expected, 'XML', titles=values(article, 'teiHeader/fileDesc/titleStmt/title'),
                        dois=values(article, "teiHeader/fileDesc/publicationStmt/idno[@type='DOI']"))


def _xml_text(raw: bytes, expected=None) -> str:
    try:
        root = ET.fromstring(raw)
        tag = lambda element: element.tag.rsplit("}", 1)[-1].lower()
        article = next((element for element in root.iter() if tag(element) in ("article", "tei")), root)
        namespace = article.tag.rsplit("}", 1)[0] + "}" if article.tag.startswith("{") else ""
        if expected:
            _xml_identity(article, namespace, expected)
        # JATS owns its body directly; TEI owns it through its document-level text.
        # A descendant SVG text element is a figure label, never the paper container.
        container = article.find(f"{namespace}text") if tag(article) == "tei" else article
        body = container.find(f"{namespace}body") if container is not None else None
        if body is None and tag(article) == "tei":
            body = container
        if body is None or not "".join(body.itertext()).strip():
            raise AccessFailure("XML has no readable article body")
        blocks = {"p", "title", "head", "sec", "div", "table", "tr", "fig", "ref",
                  "ref-list", "biblstruct", "list", "list-item", "disp-formula", "formula"}
        table_budget = [MAX_HTML_TABLE_EXPANSION]
        def table_node(element):
            node = _Node(tag(element), {name.rsplit("}", 1)[-1]: value for name, value in element.attrib.items()})
            if element.text:
                node.children.append(element.text)
            for child in element:
                node.children.append(table_node(child))
                if child.tail:
                    node.children.append(child.tail)
            return node
        def section_text(section):
            pieces = []
            def walk(element):
                if tag(element) == "table":
                    pieces.append(tuple(text for _, text in _table_blocks(table_node(element), table_budget)))
                    return
                if tag(element) in blocks:
                    pieces.append("\n\n")
                if element.text:
                    pieces.append(element.text)
                for child in element:
                    walk(child)
                    if child.tail:
                        pieces.append(child.tail)
                if tag(element) in blocks:
                    pieces.append("\n\n")
            walk(section)
            # Keep prose normalization, but never collapse table row/column or
            # nested-table boundaries after the shared layout has produced them.
            result, prose = [], []
            def flush():
                result.extend(" ".join(p.split()) for p in "".join(prose).split("\n\n") if p.strip())
                prose.clear()
            for piece in pieces:
                if isinstance(piece, tuple):
                    flush()
                    result.extend(piece)
                else:
                    prose.append(piece)
            flush()
            return "\n\n".join(result)
        included = {id(element) for element in body.iter()}
        sections = [element for element in article.iter() if tag(element) == "abstract" and id(element) not in included]
        sections += [body]
        sections += [element for element in article.iter() if tag(element) == "back" and id(element) not in included]
        return "\n\n".join(section_text(section) for section in sections)
    except ET.ParseError:
        raise AccessFailure("article XML could not be parsed") from None

