"""Synthetic public-source/extraction contracts; no live scientific validation."""
import hashlib
import io
import socket
import textwrap
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from types import SimpleNamespace
from xml.etree import ElementTree

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from canary import coverage_sources as sources


@pytest.fixture(autouse=True)
def isolated_pdf_capacity(tmp_path, monkeypatch):
    monkeypatch.setenv("CANARY_DATA_DIR", str(tmp_path / "service"))


def public_resolver(host, port, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port))]


def test_valueless_landing_attributes_do_not_break_identified_pdf_links():
    raw = b'<meta name="citation_title" content="Synthetic paper"><meta name="citation_doi" content="10.9999/synthetic"><a href>empty</a><link type><a href="../paper.pdf">PDF</a>'
    assert sources.repository_pdf_urls(raw, {"title": "Synthetic paper", "doi": "10.9999/synthetic"}) == ["../paper.pdf"]
    assert sources.repository_pdf_urls(raw, {"title": "Different paper", "doi": "10.9999/other"}) == []


def test_redirect_destinations_are_checked_before_second_request():
    requested = []
    def handler(request):
        requested.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/private.pdf"})
    def resolver(host, port, **kwargs):
        address = "127.0.0.1" if host == "127.0.0.1" else "8.8.8.8"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="public addresses"):
            sources.public_download(client, "https://example.org/paper.pdf", resolver)
    assert requested == ["https://example.org/paper.pdf"]
    with pytest.raises(ValueError, match="disabled"):
        sources.public_url("https://content.openalex.org/paid-paper.pdf", public_resolver)


def test_html_abstract_preview_and_access_challenge_are_not_article_bodies():
    expected = {"title": "Synthetic paper"}
    abstract = b'<meta name="citation_title" content="Synthetic paper"><article><h2>Abstract</h2><p>Only an abstract.</p></article>'
    blocked = b'<meta name="citation_title" content="Synthetic paper"><article><h2>Methods</h2><p>Sign in to read the article.</p></article>'
    complete = b'<meta name="citation_title" content="Synthetic paper"><article><h2>Methods</h2><p>A measured synthetic comparison.</p><h2>Results</h2><p>Reported result.</p></article>'
    with pytest.raises(ValueError, match="no accessible full article sections"):
        sources.article_text(abstract, expected)
    with pytest.raises(sources.HTMLAccessError, match="Sign in to read"):
        sources.article_text(blocked, expected)
    assert "A measured synthetic comparison." in sources.article_text(complete, expected)


def test_native_pdf_extraction_keeps_table_layout_and_blank_pages(monkeypatch):
    monkeypatch.setattr(sources.shutil, "which", lambda command: "/synthetic/pdftotext")
    def run(command, **kwargs):
        assert "-layout" in command and kwargs["input"] == b"%PDF synthetic"
        return SimpleNamespace(stdout=b"Group    Outcome\nA        12\n\f\fB        19\n\f")
    monkeypatch.setattr(sources.subprocess, "run", run)
    text, pages, blank = sources._pdf_text(b"%PDF synthetic")
    assert pages == 3 and blank == (2,)
    assert "Group    Outcome" in text and "A        12" in text
    assert "[PDF page 2]" in text and "[PDF page 3]" in text


def test_native_pdf_extraction_reads_prose_columns_in_order(monkeypatch):
    monkeypatch.setattr(sources.shutil, "which", lambda command: "/synthetic/pdftotext")
    rows = [
        ("Left heading", "Right heading"),
        ("The left column begins with this line", "The right column begins with this line"),
        ("", "The right side keeps reading here"),
        ("and then it continues down this side", "and then it continues down that side"),
        ("until every line has been read.", "until every line has been read."),
    ]
    layout = "\n".join(f"{left:48}{right}" for left, right in rows)
    original = "\n\n".join(("[PDF page 1]\n\n" + layout, "[PDF page 2]\n\nGroup    Outcome\nA        12"))
    monkeypatch.setattr(sources.subprocess, "run", lambda *a, **k: SimpleNamespace(
        stdout=(layout + "\n\fGroup    Outcome\nA        12\n\f").encode("utf-8")))

    text, pages, blank = sources._pdf_text(b"%PDF synthetic")

    expected = "\n\n".join(("[PDF page 1]", "\n".join(left for left, _ in rows),
                             "\n".join(right for _, right in rows), "[PDF page 2]", "Group    Outcome\nA        12"))
    assert text == expected
    assert (pages, blank) == (2, ())
    old_hash = hashlib.sha256(original.encode("utf-8")).hexdigest()
    assert sources._pdf_text(b"%PDF synthetic", historical_text_sha256=old_hash) == (original, pages, blank)


def test_xml_requires_full_body_and_keeps_abstract_and_references():
    raw = b'<article><front><abstract><p>Synthetic abstract.</p></abstract></front><body><sec><title>Results</title><p>Synthetic result.</p><table><tr><td>A</td><td>12</td></tr></table></sec></body><back><ref-list><ref>Source citation.</ref></ref-list></back></article>'
    text = sources._xml_text(raw)
    assert all(value in text for value in ("Synthetic abstract.", "Synthetic result.", "Source citation."))
    with pytest.raises(sources.AccessFailure):
        sources._xml_text(b"<article><abstract>Only abstract.</abstract></article>")


@pytest.mark.parametrize("document", ["jats", "namespaced-jats", "tei"])
def test_xml_figure_text_before_document_body_does_not_truncate_paper(document):
    figure = '<svg:svg><svg:text>Illustration label.</svg:text></svg:svg>'
    abstract = '<abstract><p>Synthetic abstract.</p></abstract>'
    body = '<body><p>Measured synthetic result.</p><table><tr><th>Group</th><th>Outcome</th></tr><tr><td>A</td><td>12</td></tr></table></body>'
    back = '<back><ref-list><ref>Source citation.</ref></ref-list></back>'
    if document == "tei":
        body = body.replace("tr>", "row>").replace("th>", "cell>").replace("td>", "cell>")
        raw = f'<TEI xmlns="http://www.tei-c.org/ns/1.0" xmlns:svg="http://www.w3.org/2000/svg"><teiHeader>{figure}{abstract}</teiHeader><text>{body}{back}</text></TEI>'
    else:
        namespace = ' xmlns="urn:synthetic-jats"' if document == "namespaced-jats" else ""
        raw = f'<article{namespace} xmlns:svg="http://www.w3.org/2000/svg"><front>{figure}{abstract}</front>{body}{back}</article>'
    text = sources._xml_text(raw.encode())
    assert all(value in text for value in ("Synthetic abstract.", "Measured synthetic result.", "Group | Outcome", "A | 12", "Source citation."))
    assert "Illustration label." not in text


def test_subscription_preview_is_not_a_full_html_paper():
    raw = b'<meta name="citation_title" content="Synthetic paper"><article><h2>Methods</h2><p>Results are described briefly.</p><p>This is a preview of subscription content.</p></article>'
    with pytest.raises(ValueError):
        sources.article_text(raw, {"title": "Synthetic paper"})


@pytest.mark.parametrize("location_field", ["raw_source_name", "pdf_url"])
def test_same_title_thesis_cannot_stand_in_for_a_conference_paper(location_field):
    url = "https://example.org/author/paper.pdf"
    work = {"display_name": "Shared publication title", "type": "conference-paper",
            "authorships": [{"author": {"display_name": "Ada Example"}}],
            "primary_location": {location_field: url},
            "locations": [{"raw_source_name": "Journal with https://example.org/other.pdf"},
                          {"raw_source_name": "file:///private/paper.pdf"}]}
    assert sources.public_candidates(work) == [url]
    thesis = _paper_pdf("Shared publication title\nAda Example\nMasters degree in engineering\nJuly 19, 2022\n"
                        + "Synthetic thesis results. " * 35)
    paper = _paper_pdf("Shared publication title\nAda Example\nResults\n" + "Synthetic conference results. " * 35)
    with pytest.raises(sources.PublicationIdentityError, match="thesis for an article record"):
        sources.public_work_download(work, httpx.MockTransport(lambda req: httpx.Response(200, content=thesis)), public_resolver)
    result, timed_out = sources.public_work_download(
        work, httpx.MockTransport(lambda req: httpx.Response(200, content=paper)), public_resolver)
    assert result[:3] == (paper, "application/pdf", url)
    assert timed_out is False


def test_identified_pdf_checks_pagination_and_a_dated_thesis_cover():
    title = "Shared publication title"
    biblio = {"first_page": "1", "last_page": "6"}
    longer = _paper_pdf(title + "\nResults\n" + "Synthetic results. " * 35, pages=22)
    with pytest.raises(sources.PublicationIdentityError, match="22 pages.*records 6"):
        sources._validate_paper_copy(longer, "application/pdf", {"title": title, "biblio": biblio})
    # A catalog report may be a thesis. Its own cover should establish the year.
    text = "[PDF page 1]\n\n" + title + "\nA thesis presented for the degree of master\n2019"
    work = {"title": title, "type": "report", "publication_year": 2000}
    with pytest.raises(sources.PublicationIdentityError, match="cover year 2019.*catalog year 2000"):
        sources._pdf_identity(text, 138, work)
    sources._pdf_identity(text, 138, dict(work, publication_year=2019))


def test_numbered_article_pdf_still_requires_matching_identity():
    work = {"title": "Synthetic numbered article", "biblio": {"first_page": "1259", "last_page": "1259"}}
    body = "\nResults\n" + "Synthetic results. " * 35
    correct = _paper_pdf(work["title"] + body, pages=14)
    assert sources._validate_paper_copy(correct, "application/pdf", work)[1] == 14
    wrong = _paper_pdf("Different numbered article" + body, pages=14)
    with pytest.raises(sources.PublicationIdentityError, match="matching publication title or DOI"):
        sources._validate_paper_copy(wrong, "application/pdf", work)


@pytest.mark.parametrize("wrap, author, reason", [
    ("in          T\nrheumatoid", "Ada Example", None),
    ("in          T\npsoriatic", "Ada Example", "matching publication title or DOI"),
    ("in          T\nrheumatoid", "Ada Other", "matching catalog author"),
    ("in T\nrheumatoid", "Ada Example", "matching publication title or DOI"),
])
def test_pdf_title_match_tolerates_an_isolated_glyph_at_a_line_wrap(wrap, author, reason):
    work = {"title": "Low bone mineral density in rheumatoid arthritis",
            "authorships": [{"author": {"display_name": "Ada Example"}}]}
    text = f"[PDF page 1]\n\nLow bone mineral density {wrap} arthritis\n{author}"
    if reason:
        with pytest.raises(sources.PublicationIdentityError, match=reason):
            sources._pdf_identity(text, 1, work)
    else:
        sources._pdf_identity(text, 1, work)


@pytest.mark.parametrize("title_matches, footer, reason", [
    (False, "https://doi.org/10.9999/requested", None),
    (True, "DOI: 10.9999/different", "DOI does not match"),
    (False, "Related study DOI: 10.9999/requested", "matching publication title or DOI"),
    (False, "References\nhttps://doi.org/10.9999/requested", "matching publication title or DOI"),
    (False, "DOI: 10.9999/different\nhttps://doi.org/10.9999/requested", "matching publication title or DOI"),
])
def test_pdf_uses_first_page_doi_below_abstract(title_matches, footer, reason):
    work = {"title": "Low bone mineral density in rheumatoid arthritis", "doi": "10.9999/requested"}
    title = work["title"] if title_matches else "Low bone mineral denTsity in rheumatoid arthritis"
    text = f"[PDF page 1]\n\n{title}\nAbstract\n" + "Synthetic abstract text.\n" * 170 + footer
    if reason:
        with pytest.raises(sources.PublicationIdentityError, match=reason):
            sources._pdf_identity(text, 1, work)
    else:
        sources._pdf_identity(text, 1, work)


def test_usable_xml_winner_releases_pdf_losers_without_taking_conversion_capacity(monkeypatch):
    raw_pdf = _paper_pdf('Methods\n' + 'Synthetic measured results. ' * 30)
    raw_xml = b'<article><body><p>' + b'Synthetic measured results. ' * 30 + b'</p></body></article>'
    queued, released, guard = Event(), Event(), Lock()
    counts = {'queued': 0, 'released': 0}
    original = sources._pdf_text
    def pdf(raw, **kwargs):
        with guard:
            counts['queued'] += 1
            if counts['queued'] == 2: queued.set()
        try:
            return original(raw, **kwargs)
        finally:
            with guard:
                counts['released'] += 1
                if counts['released'] == 2: released.set()
    monkeypatch.setattr(sources, '_pdf_text', pdf)
    def handler(request):
        if request.url.path == '/winner.xml':
            assert queued.wait(5)
            return httpx.Response(200, content=raw_xml)
        return httpx.Response(200, content=raw_pdf)
    work = {'locations':[{'is_oa':True,'pdf_url':'https://example.org/'+name}
                         for name in ('first.pdf','second.pdf','winner.xml')]}
    with ThreadPoolExecutor(max_workers=3) as pool:
        monkeypatch.setattr(sources, '_PUBLIC_DOWNLOAD_POOL', pool)
        # Neither PDF can start. Both must be released before this holder exits.
        with sources.conversion_slot():
            result, timeout = sources.public_work_download(work, httpx.MockTransport(handler), public_resolver)
            assert result[:3] == (raw_xml, 'application/xml', 'https://example.org/winner.xml')
            assert not timeout and released.wait(2)


def test_readable_but_wrong_identity_does_not_stop_the_valid_alternative(monkeypatch):
    wrong = _paper_pdf('An unrelated study\nMethods\n' + 'Synthetic measured results. ' * 30)
    valid = (b'<article><front><article-meta><title-group><article-title>The selected study</article-title>'
             b'</title-group></article-meta></front><body><p>' + b'Synthetic measured results. ' * 30 + b'</p></body></article>')
    rejected = Event()
    original = sources._pdf_identity
    def identity(text, pages, expected):
        try:
            original(text, pages, expected)
        except sources.PublicationIdentityError:
            rejected.set()
            raise
    monkeypatch.setattr(sources, '_pdf_identity', identity)
    def handler(request):
        if request.url.path == '/valid.xml':
            assert rejected.wait(5)
            return httpx.Response(200, content=valid)
        return httpx.Response(200, content=wrong)
    work = {'display_name':'The selected study','locations':[
        {'raw_source_name':'https://example.org/wrong.pdf'},
        {'is_oa':True,'pdf_url':'https://example.org/valid.xml'}]}
    result, timeout = sources.public_work_download(work, httpx.MockTransport(handler), public_resolver)
    assert result[:3] == (valid, 'application/xml', 'https://example.org/valid.xml')
    assert not timeout


def test_superseded_stream_stops_consumption_and_closes_the_response():
    selected, closed, consumed_rest = Event(), Event(), Event()
    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'%PDF-1.7\n'
            selected.set()
            yield b'Another downloaded chunk.'
            consumed_rest.set()
            yield b'Remaining body. %%EOF'
        def close(self):
            closed.set()
    with httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(200,stream=Stream()))) as client:
        with pytest.raises(sources.CopySuperseded):
            sources.public_download(client,'https://example.org/paper.pdf',public_resolver,cancelled=selected)
    assert closed.is_set() and not consumed_rest.is_set()


def test_unreadable_fast_pdf_does_not_discard_readable_copy_or_wait_for_loser(monkeypatch):
    pdf = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.write(pdf)
    raw_pdf = pdf.getvalue()
    raw_xml = b"<article><body><sec><title>Results</title><p>" + b"Readable synthetic result. " * 30 + b"</p></sec></body></article>"
    unreadable_rejected, loser_started, release_loser = Event(), Event(), Event()
    monkeypatch.setattr(sources, "_native_pdf_text", lambda raw, **kwargs: None)
    extract_pdf = sources._pdf_text

    def reject_blank_pdf(raw, **kwargs):
        try:
            return extract_pdf(raw, **kwargs)
        finally:
            unreadable_rejected.set()

    monkeypatch.setattr(sources, "_pdf_text", reject_blank_pdf)

    def handler(request):
        if request.url.path == "/unreadable.pdf":
            return httpx.Response(200, content=raw_pdf)
        if request.url.path == "/readable.xml":
            assert unreadable_rejected.wait(timeout=5)
            assert loser_started.wait(timeout=5)
            return httpx.Response(200, content=raw_xml)
        loser_started.set()
        assert release_loser.wait(timeout=5)
        return httpx.Response(404)

    work = {"locations": [{"is_oa": True, "pdf_url": "https://example.org/" + name}
                          for name in ("unreadable.pdf", "readable.xml", "slow.pdf")]}
    try:
        result, timed_out = sources.public_work_download(work, httpx.MockTransport(handler), public_resolver)
        assert result[:3] == (raw_xml, "application/xml", "https://example.org/readable.xml")
        assert not timed_out and not release_loser.is_set()
    finally:
        release_loser.set()


@pytest.mark.parametrize("raw", [
    b"<article><body><table><tr><th>Group</th><th>Outcome</th></tr><tr><td>A</td><td>12</td></tr><tr><td>B</td><td>19</td></tr></table></body></article>",
    b'<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body><table><row><cell>Group</cell><cell>Outcome</cell></row><row><cell>A</cell><cell>12</cell></row><row><cell>B</cell><cell>19</cell></row></table></body></text></TEI>',
])
def test_xml_preserves_table_cell_and_row_boundaries(raw):
    text = sources._xml_text(raw)
    assert text == "Group | Outcome\n\nA | 12\n\nB | 19"
    assert "A12" not in text and "B19" not in text


@pytest.mark.parametrize("kind", ["pdf", "xml"])
def test_readable_preview_cannot_win_race_over_complete_copy(monkeypatch, kind):
    preview_text = "This is a preview of subscription content. " + "Synthetic section excerpt. " * 30
    preview_xml = b"<article><body><sec><title>Results</title><p>" + preview_text.encode() + b"</p></sec></body></article>"
    raw_preview = b"%PDF-1.7 synthetic preview\n%%EOF" if kind == "pdf" else preview_xml
    complete_xml = b"<article><body><sec><title>Results</title><p>" + b"Complete synthetic result. " * 30 + b"</p></sec></body></article>"
    preview_extracted, loser_started, release_loser = Event(), Event(), Event()
    extract_xml = sources._xml_text

    def xml_text(raw, expected=None):
        text = extract_xml(raw, expected)
        if raw == preview_xml:
            preview_extracted.set()
        return text

    def pdf_text(raw, **kwargs):
        assert raw == raw_preview
        preview_extracted.set()
        return preview_text, 1, ()

    monkeypatch.setattr(sources, "_xml_text", xml_text)
    monkeypatch.setattr(sources, "_pdf_text", pdf_text)

    def handler(request):
        if request.url.path.startswith("/preview."):
            return httpx.Response(200, content=raw_preview)
        if request.url.path == "/complete.xml":
            assert preview_extracted.wait(timeout=5)
            assert loser_started.wait(timeout=5)
            return httpx.Response(200, content=complete_xml)
        loser_started.set()
        assert release_loser.wait(timeout=5)
        return httpx.Response(404)

    work = {"locations": [{"is_oa": True, "pdf_url": "https://example.org/" + name}
                          for name in ("preview." + kind, "complete.xml", "slow.pdf")]}
    try:
        result, timed_out = sources.public_work_download(work, httpx.MockTransport(handler), public_resolver)
        assert result[:3] == (complete_xml, "application/xml", "https://example.org/complete.xml")
        assert not timed_out and preview_extracted.is_set() and not release_loser.is_set()
    finally:
        release_loser.set()


@pytest.mark.parametrize("paragraph", [
    "Measured 1.<em>23</em> mg with p&lt;<span>0.05</span>.",
    "Measured <strong>1.<em>23</em></strong> mg with p&lt;<span>0.05</span>.",
    "Measured <span>1.</span><span>23</span> mg with p&lt;0.05.",
])
def test_html_inline_markup_preserves_measurement_characters(paragraph):
    raw = f"<article><h2>Results</h2><p>{paragraph}</p></article>"
    assert sources.article_text(raw) == "Results\n\nMeasured 1.23 mg with p<0.05."


def test_html_block_and_table_boundaries_do_not_fuse_measurements():
    raw = "<article><h2>Results</h2><p><span>First</span> result.</p><p>Second result.</p><table><tr><td>1.<em>23</em></td><td>4.56</td></tr><tr><td>7.89</td><td>10.11</td></tr></table></article>"
    assert sources.article_text(raw) == "Results\n\nFirst result.\n\nSecond result.\n\n1.23 | 4.56\n\n7.89 | 10.11"


def _paper_pdf(text=None, *, pages=1):
    """An actual PDF fixture, with extractable text or a truly blank page."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    if text is not None:
        font = writer._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")}))
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        lines = [line for paragraph in text.splitlines() for line in textwrap.wrap(paragraph, width=85)]
        commands = ["BT /F1 10 Tf 40 750 Td 12 TL"]
        for line in lines:
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append("(" + escaped + ") Tj T*")
        commands.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(commands).encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    for _ in range(pages - 1):
        writer.add_blank_page(width=612, height=792)
    pdf = io.BytesIO()
    writer.write(pdf)
    return pdf.getvalue()


def _complete_landing(pdf_link=True):
    link = '<meta name="citation_pdf_url" content="/paper.pdf">' if pdf_link else '<a href="/paper.pdf">PDF</a>'
    return ('<meta name="citation_title" content="Synthetic context annotation study">'
        '<meta name="citation_doi" content="10.9999/contexts">' + link +
        '<article><h2>Methods</h2><div>Observed 1.<em>23</em> minutes of added effort. ' +
        'Researchers recorded subject and circumstances before a delayed retrieval task. ' * 8 +
        '</div><h2>Results</h2><p>' + 'The synthetic comparison reports retrieval and recording effort separately. ' * 8 +
        '</p></article>').encode()


def test_catalog_and_publisher_author_order_identify_the_same_article():
    expected = {"title": "Synthetic context annotation study", "doi": "10.9999/contexts",
                "authorships": [{"author": {"display_name": "Alice Smith"}}]}
    article = b'<meta name="citation_author" content="Smith, Alice">' + _complete_landing()
    assert "Observed 1.23 minutes" in sources.article_text(article, expected)
    with pytest.raises(sources.PublicationIdentityError, match="authors do not match"):
        sources.article_text(article.replace(b"Smith, Alice", b"Jones, Ava"), expected)


@pytest.mark.parametrize("year", [2020, 2021, 2023, 2024])
def test_repository_publication_year_allows_manuscript_link_within_one_year(year):
    title = "Synthetic publication"
    landing = (f'<meta name="citation_title" content="{title}">'
               f'<meta name="citation_publication_date" content="{year}/03/01">'
               '<meta name="citation_pdf_url" content="/manuscript.pdf">').encode()
    pdf = _paper_pdf(title + "\nResults\n" + "Synthetic measured results. " * 35)
    work = {"title": title, "publication_year": 2022}
    url = "https://example.org/landing"
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, content=landing if request.url.path == "/landing" else pdf)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        if year in (2021, 2023):
            copy = sources.public_download(client, url, public_resolver, work)
            assert copy.raw == pdf and copy.url == "https://example.org/manuscript.pdf"
            assert paths == ["/landing", "/manuscript.pdf"]
        else:
            with pytest.raises(sources.PublicationIdentityError, match="conflicts with the catalog year 2022"):
                sources.public_download(client, url, public_resolver, work)
            assert paths == ["/landing"]


@pytest.mark.parametrize(("catalog_doi", "title", "author", "mismatch"), [
    ("10.5281/zenodo.100", "Synthetic context annotation study", "Alice Smith", None),
    ("10.5281/zenodo.100", "Another title", "Alice Smith", "does not match"),
    ("10.5281/zenodo.100", "Synthetic context annotation study", "Ava Jones", "authors do not match"),
    ("10.9999/contexts", "Synthetic context annotation study", "Alice Smith", "DOI does not match"),
])
def test_zenodo_version_redirect_requires_matching_bibliography(catalog_doi, title, author, mismatch):
    url = f"https://doi.org/{catalog_doi}"
    version = "https://zenodo.org/records/101"
    landing = (b'<meta name="citation_author" content="Smith, Alice">' +
               _complete_landing(pdf_link=False).replace(b"10.9999/contexts", b"10.5281/zenodo.101"))
    pdf = _paper_pdf("Synthetic context annotation study\nAlice Smith\nAbstract\nResults\n" +
                     "Synthetic measured results. " * 35 + "\nhttps://doi.org/10.5281/zenodo.101")
    work = {"doi": url, "title": title, "authorships": [{"author": {"display_name": author}}]}

    def handler(request):
        if request.url.host == "doi.org":
            return httpx.Response(302, headers={"Location": version})
        if request.url.path == "/paper.pdf":
            return httpx.Response(200, content=pdf)
        return httpx.Response(200, content=landing) if str(request.url) == version else httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        if mismatch:
            with pytest.raises(sources.PublicationIdentityError, match=mismatch):
                sources.public_download(client, url, public_resolver, work)
        else:
            copy = sources.public_download(client, url, public_resolver, work)
            assert copy.raw == pdf and copy.url == "https://zenodo.org/paper.pdf"
            assert "Observed 1.23 minutes" in sources.article_text(landing, work)


@pytest.mark.parametrize(("title", "author", "reason"), [
    ("Different publication", "Alice Smith", "DOI does not match"),
    ("Synthetic context annotation study", "Ava Jones", "matching catalog author"),
])
def test_zenodo_pdf_version_doi_still_requires_matching_identity(title, author, reason):
    work = {"title": "Synthetic context annotation study", "doi": "10.5281/zenodo.100",
            "authorships": [{"author": {"display_name": "Alice Smith"}}]}
    text = f"[PDF page 1]\n\n{title}\n{author}\nAbstract\nhttps://doi.org/10.5281/zenodo.101"
    with pytest.raises(sources.PublicationIdentityError, match=reason):
        sources._pdf_identity(text, 1, work)


@pytest.mark.parametrize("pdf_state", ["blank", "preview", "too_short", "other_publication"])
def test_unusable_metadata_linked_pdf_keeps_complete_landing_html(monkeypatch, pdf_state):
    monkeypatch.setattr(sources, "_native_pdf_text", lambda raw, **kwargs: None)
    if pdf_state == "blank":
        raw_pdf = _paper_pdf()
    elif pdf_state == "preview":
        raw_pdf = _paper_pdf("Synthetic context annotation study\nThis is a preview of subscription content.\n" +
            "Only a limited excerpt of the study is available in this copy. " * 14)
    elif pdf_state == "too_short":
        raw_pdf = _paper_pdf("Synthetic context annotation study\nResults\nA brief excerpt, not a full paper.")
    else:
        raw_pdf = _paper_pdf("An unrelated study\nResults\n" + "Synthetic unrelated results. " * 30)
    landing = _complete_landing()
    requested = []
    def handler(request):
        requested.append(str(request.url))
        if request.url.path == "/landing":
            return httpx.Response(200, content=landing)
        if request.url.path == "/paper.pdf":
            return httpx.Response(200, content=raw_pdf)
        return httpx.Response(404)
    work = {"display_name": "Synthetic context annotation study",
        "primary_location": {"is_oa": True, "landing_page_url": "https://example.org/landing"}}
    result, timed_out = sources.public_work_download(work, httpx.MockTransport(handler), public_resolver)
    assert result[:3] == (landing, "text/html", "https://example.org/landing")
    assert timed_out is False
    assert requested == ["https://example.org/landing", "https://example.org/paper.pdf"]
    text = sources.article_text(result[0], work)
    assert "Observed 1.23 minutes of added effort." in text
    assert "Methods" in text and "Results" in text


def test_healthy_metadata_linked_pdf_extracts_once_and_does_not_wait_for_losing_copy(monkeypatch):
    monkeypatch.setattr(sources, "_native_pdf_text", lambda raw, **kwargs: None)
    raw_pdf = _paper_pdf("Synthetic context annotation study\nMethods\n" +
        "Researchers recorded subjects and circumstances before delayed retrieval. " * 9 +
        "\nResults\n" + "The comparison reports retrieval and effort separately. " * 9)
    landing = _complete_landing()
    loser_started, release_loser = Event(), Event()
    extracted = []
    extract_pdf = sources._pdf_text
    def count_extraction(raw, **kwargs):
        extracted.append(raw)
        return extract_pdf(raw, **kwargs)
    monkeypatch.setattr(sources, "_pdf_text", count_extraction)
    def handler(request):
        if request.url.path == "/landing":
            return httpx.Response(200, content=landing)
        if request.url.path == "/paper.pdf":
            assert loser_started.wait(timeout=5)
            return httpx.Response(200, content=raw_pdf)
        loser_started.set()
        assert release_loser.wait(timeout=5)
        return httpx.Response(404)
    work = {"display_name": "Synthetic context annotation study", "locations": [
        {"is_oa": True, "landing_page_url": "https://example.org/landing"},
        {"is_oa": True, "pdf_url": "https://example.org/slow.pdf"}]}
    try:
        result, timed_out = sources.public_work_download(work, httpx.MockTransport(handler), public_resolver)
        assert result[:3] == (raw_pdf, "application/pdf", "https://example.org/paper.pdf")
        assert timed_out is False and not release_loser.is_set()
        assert extracted == [raw_pdf]
    finally:
        release_loser.set()


def test_pdf_link_fallback_preserves_landing_title_and_doi_identity(monkeypatch):
    monkeypatch.setattr(sources, "_native_pdf_text", lambda raw, **kwargs: None)
    landing = _complete_landing(pdf_link=False)
    unrelated = _paper_pdf("A different study\nResults\n" + "Unrelated measured results and methods. " * 30)
    expected = {"title": "Synthetic context annotation study", "doi": "10.9999/contexts"}
    requested = []
    def handler(request):
        requested.append(str(request.url))
        return httpx.Response(200, content=landing if request.url.path == "/landing" else unrelated)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = sources.public_download(client, "https://example.org/landing", public_resolver, expected)
        assert result[:3] == (landing, "text/html", "https://example.org/landing")
        assert requested == ["https://example.org/landing", "https://example.org/paper.pdf"]
        for mismatched in ({"title": "Wrong paper", "doi": expected["doi"]},
                           {"title": expected["title"], "doi": "10.9999/wrong"}):
            with pytest.raises(ValueError, match="does not match"):
                sources.public_download(client, "https://example.org/landing", public_resolver, mismatched)
    assert requested[2:] == ["https://example.org/landing", "https://example.org/landing"]


@pytest.mark.parametrize("inline", [
    "Observed 1.<em>23</em> minutes with p&lt;<span>0.05</span>.",
    "Observed <span>1.</span><strong><em>23</em></strong> minutes with p&lt;0.05.",
    "Observed 1.<span hidden>irrelevant</span><em>23</em> minutes with p&lt;0.05.",
])
def test_html_div_keeps_contiguous_inline_measurements_in_one_paragraph(inline):
    raw = "<article><h2>Results</h2><div>" + inline + "</div></article>"
    assert sources.article_text(raw) == "Results\n\nObserved 1.23 minutes with p<0.05."


def test_html_nested_mixed_blocks_keep_inline_runs_and_structural_boundaries():
    raw = ('<article><div><h2>Results</h2>Initial 1.<em>23</em> mg.'
        '<section><h3>Methods</h3><div>Nested <strong>4.<em>56</em></strong> mg.'
        '<p>Separate 7.<span>89</span> mg.</p>Trailing 10.<em>11</em> mg.</div></section>'
        'After 12.<em>34</em> mg.<table><tr><td>15.<em>67</em></td><td>18.90</td></tr></table>'
        'Final 21.<span>23</span> mg.</div></article>')
    assert sources.article_text(raw) == (
        "Results\n\nInitial 1.23 mg.\n\nMethods\n\nNested 4.56 mg.\n\nSeparate 7.89 mg."
        "\n\nTrailing 10.11 mg.\n\nAfter 12.34 mg.\n\n15.67 | 18.90\n\nFinal 21.23 mg.")


def test_html_inline_wrapper_around_real_blocks_keeps_paragraph_boundaries():
    raw = ('<article><h2>Results</h2><div><span>Before 1.<em>23</em> mg.'
        '<div>Nested 4.<strong>56</strong> mg.</div>After 7.<em>89</em> mg.</span></div></article>')
    assert sources.article_text(raw) == "Results\n\nBefore 1.23 mg.\n\nNested 4.56 mg.\n\nAfter 7.89 mg."


def test_html_table_preserves_caption_headers_rows_inline_units_and_empty_positions():
    raw = ('<article><h2>Results</h2><table><caption>Table 1. Measured yields.</caption>'
        '<thead><tr><th>Group</th><th>Yield (<span>mg</span>)</th></tr></thead>'
        '<tbody><tr><th scope="row">A</th><td>1.<em>23</em> <span>mg</span></td></tr>'
        '<tr><th scope="row">B</th><td>4.<strong>56</strong> mg</td></tr>'
        '<tr><th scope="row">C</th><td></td></tr><tr><td></td><td>7.<em>89</em> mg</td></tr>'
        '</tbody></table><p>Source caveat.</p></article>')
    assert sources.article_text(raw) == (
        "Results\n\nTable 1. Measured yields.\n\nGroup | Yield (mg)\n\nA | 1.23 mg"
        "\n\nB | 4.56 mg\n\nC | \n\n | 7.89 mg\n\nSource caveat.")


def test_html_table_spans_keep_logical_columns_without_repeating_measurements():
    raw = ('<article><h2>Results</h2><table><thead>'
        '<tr><th rowspan="2">Sample</th><th colspan="2">Yield (mg)</th></tr>'
        '<tr><th>Early</th><th>Late</th></tr></thead><tbody>'
        '<tr><th rowspan="2">A</th><td>1.<em>23</em></td><td>4.<em>56</em></td></tr>'
        '<tr><td>7.89</td><td></td></tr></tbody></table></article>')
    text = sources.article_text(raw)
    assert text == "Results\n\nSample | Yield (mg) | \n\n | Early | Late\n\nA | 1.23 | 4.56\n\n | 7.89 | "
    assert text.count("Sample") == text.count("Yield (mg)") == text.count("1.23") == text.count("4.56") == 1
    assert "rowspan" not in text and "colspan" not in text and "span from" not in text


def test_html_table_rowspan_zero_stops_at_its_row_group():
    raw = ('<article><h2>Results</h2><table><tbody>'
        '<tr><th rowspan="0">A</th><td>1.23 mg</td></tr><tr><td>4.56 mg</td></tr>'
        '</tbody><tbody><tr><th>B</th><td>7.89 mg</td></tr></tbody></table></article>')
    assert sources.article_text(raw) == "Results\n\nA | 1.23 mg\n\n | 4.56 mg\n\nB | 7.89 mg"


def test_html_nested_table_rows_remain_inside_their_outer_cell():
    raw = ('<article><h2>Results</h2><table><tr><th>Group</th><th>Records</th></tr>'
        '<tr><th>A</th><td><table><caption>Nested measurements.</caption>'
        '<tr><th>Time</th><th>Yield</th></tr><tr><td>Early</td><td>1.<em>23</em> mg</td></tr>'
        '<tr><td>Late</td><td>4.56 mg</td></tr></table></td></tr>'
        '<tr><th>B</th><td>7.89 mg</td></tr></table></article>')
    text = sources.article_text(raw)
    assert text == (
        "Results\n\nGroup | Records\n\nA | [\nNested measurements.\nTime | Yield"
        "\nEarly | 1.23 mg\nLate | 4.56 mg\n]\n\nB | 7.89 mg")
    assert text.count("Early | 1.23 mg") == text.count("Late | 4.56 mg") == 1


def test_html_table_canonical_passages_reproduce_exact_label_value_rows():
    from canary.coverage_runtime import canonical_passages
    raw = ('<article><h2>Results</h2><table><caption>Measured yields.</caption>'
        '<tr><th>Group</th><th>Yield</th></tr><tr><th>A</th><td>1.<em>23</em> mg</td></tr>'
        '<tr><th>B</th><td>4.56 mg</td></tr></table><p>Source caveat.</p></article>')
    text = sources.article_text(raw)
    passages = canonical_passages(text, "W1")
    assert [row["text"] for row in passages] == [
        "Results", "Measured yields.", "Group | Yield", "A | 1.23 mg", "B | 4.56 mg", "Source caveat."]
    assert all(row["reference_id"] == "W1" and row["text"] == text[row["start"]:row["end"]] for row in passages)
    assert "\n\n".join(row["text"] for row in passages) == text


def test_html_table_inside_blockquote_keeps_rows_and_surrounding_source_words():
    raw = ('<article><h2>Results</h2><blockquote>Source reports:'
        '<table><tr><th>Group</th><th>Yield</th></tr><tr><th>A</th><td>1.<em>23</em> mg</td></tr>'
        '<tr><th>B</th><td>4.56 mg</td></tr></table>Source caveat.</blockquote></article>')
    assert sources.article_text(raw) == (
        "Results\n\nSource reports:\n\nGroup | Yield\n\nA | 1.23 mg\n\nB | 4.56 mg\n\nSource caveat.")


@pytest.mark.parametrize("colspan", ["1000000000", "1001", "1000"])
def test_html_giant_colspan_is_bounded_before_expansion_without_duplicating_values(monkeypatch, colspan):
    expansions = []
    def bounded_range(*args):
        result = range(*args)
        # Fail before the old implementation could loop/allocate a billion slots.
        assert len(result) <= 1001, "Public column span was not bounded before expansion"
        expansions.append(len(result))
        return result
    monkeypatch.setattr(sources, "range", bounded_range, raising=False)
    raw = ('<article><h2>Results</h2><table>'
        '<tr><td colspan="' + colspan + '">1.<em>23</em> mg</td><td>4.56 mg</td></tr>'
        '<tr><td colspan="' + colspan + '">7.89 mg</td><td>10.11 mg</td></tr>'
        '</table></article>')
    text = sources.article_text(raw)
    rows = text.split("\n\n")[1:]
    assert len(rows) == 2
    assert rows[0].split(" | ") == ["1.23 mg"] + [""] * 999 + ["4.56 mg"]
    assert rows[1].split(" | ") == ["7.89 mg"] + [""] * 999 + ["10.11 mg"]
    assert max(expansions) == 1001
    assert all(text.count(value) == 1 for value in ("1.23 mg", "4.56 mg", "7.89 mg", "10.11 mg"))


@pytest.mark.parametrize("attrs", [
    'colspan="not-a-number" rowspan="not-a-number"',
    'colspan="-2" rowspan="-2"',
    'colspan="1.5" rowspan="1.5"',
    'colspan="" rowspan=""',
    'colspan rowspan',
    'colspan="0" rowspan="1"',
])
def test_html_malformed_span_attributes_keep_ordinary_cell_alignment(attrs):
    raw = ('<article><h2>Results</h2><table>'
        '<tr><th>Group</th><th>Yield</th></tr>'
        '<tr><th ' + attrs + '>A</th><td>1.<em>23</em> mg</td></tr>'
        '<tr><th>B</th><td>4.56 mg</td></tr></table></article>')
    assert sources.article_text(raw) == "Results\n\nGroup | Yield\n\nA | 1.23 mg\n\nB | 4.56 mg"


def test_html_ordinary_colspan_still_preserves_empty_slots_and_inline_numbers():
    raw = ('<article><h2>Results</h2><table>'
        '<tr><th colspan="2">Yield (<span>mg</span>)</th></tr>'
        '<tr><td>1.<em>23</em> mg</td><td>4.56 mg</td></tr>'
        '<tr><td></td><td>7.89 mg</td></tr></table></article>')
    assert sources.article_text(raw) == "Results\n\nYield (mg) | \n\n1.23 mg | 4.56 mg\n\n | 7.89 mg"


def test_html_thousand_accumulating_rowspans_fall_back_before_logical_expansion(monkeypatch):
    def no_dense_expansion(*args):
        result = range(*args)
        assert len(result) < 1000, "Accumulating table entered dense expansion instead of compact fallback"
        return result
    monkeypatch.setattr(sources, "range", no_dense_expansion, raising=False)
    values = ["R" + str(index).zfill(4) + " 1." + str(index).zfill(4) + " mg" for index in range(1000)]
    raw = '<article><h2>Results</h2><table><tbody>' + ''.join(
        '<tr><td rowspan="0" colspan="1000">' + value + '</td></tr>' for value in values) + '</tbody></table></article>'
    text = sources.article_text(raw)
    table = ElementTree.fromstring(text.split("\n\n", 1)[1])
    rows = table.findall("./tbody/tr")
    assert len(rows) == 1000
    assert [row.find("td").text for row in rows] == values
    assert all(row.find("td").attrib == {"rowspan": "0", "colspan": "1000"} for row in rows)
    assert len(text) < 100_000


def test_html_thousand_flat_rows_keep_ordinary_layout():
    values = [("R" + str(index).zfill(4), str(index) + ".23 mg") for index in range(1000)]
    raw = '<article><h2>Results</h2><table><tbody>' + ''.join(
        '<tr><th>' + label + '</th><td>' + value + '</td></tr>' for label, value in values) + '</tbody></table></article>'
    text = sources.article_text(raw)
    assert text == "Results\n\n" + "\n\n".join(label + " | " + value for label, value in values)
    assert "<table>" not in text


def test_html_multiple_tables_share_one_body_expansion_budget(monkeypatch):
    monkeypatch.setattr(sources, "MAX_HTML_TABLE_EXPANSION", 36)
    raw = ('<article><h2>Results</h2>'
        '<table><tr><th>A</th><td>1.<em>23</em> mg</td></tr></table>'
        '<table><tr><th>B</th><td>4.56 mg</td></tr><tr><th>C</th><td>7.89 mg</td></tr></table>'
        '<table><tr><td>10.11 mg</td></tr></table></article>')
    assert sources.article_text(raw) == (
        "Results\n\nA | 1.23 mg\n\nB | 4.56 mg\n\nC | 7.89 mg"
        "\n\n<table>\n<tr><td>10.11 mg</td></tr>\n</table>")


def test_html_nested_tables_share_parent_expansion_budget(monkeypatch):
    monkeypatch.setattr(sources, "MAX_HTML_TABLE_EXPANSION", 30)
    raw = ('<article><h2>Results</h2><table><tr><th>A</th><td>'
        '<table><tr><th>Early</th><td>1.<em>23</em> mg</td></tr><tr><th>Late</th><td>4.56 mg</td></tr></table>'
        '</td></tr></table></article>')
    assert sources.article_text(raw) == (
        "Results\n\nA | [\n<table>\n<tr><th>Early</th><td>1.23 mg</td></tr>"
        "\n<tr><th>Late</th><td>4.56 mg</td></tr>\n</table>\n]")


def test_html_compact_fallback_keeps_source_cells_spans_caption_and_exact_passages(monkeypatch):
    from canary.coverage_runtime import canonical_passages
    monkeypatch.setattr(sources, "MAX_HTML_TABLE_EXPANSION", 1)
    raw = ('<article><h2>Results</h2><table><caption>Measured yields.</caption><thead>'
        '<tr><th id="yield" colspan="2" scope="colgroup">Yield (<em>mg</em>)</th></tr></thead><tbody>'
        '<tr><td rowspan="2" headers="yield">1.<em>23</em> mg</td><td>p&lt;<span>0.05</span></td></tr>'
        '<tr><td></td></tr></tbody></table><p>Source caveat.</p></article>')
    text = sources.article_text(raw)
    markup = text.split("\n\n")[1]
    table = ElementTree.fromstring(markup)
    assert table.find("caption").text == "Measured yields."
    assert table.find("./thead/tr/th").text == "Yield (mg)"
    assert table.find("./thead/tr/th").attrib == {"id": "yield", "colspan": "2", "scope": "colgroup"}
    cells = table.findall("./tbody/tr/td")
    assert [cell.text or "" for cell in cells] == ["1.23 mg", "p<0.05", ""]
    assert cells[0].attrib == {"rowspan": "2", "headers": "yield"}
    assert "span from" not in text and "1.<em>23" not in text
    passages = canonical_passages(text, "W1")
    assert all(row["text"] == text[row["start"]:row["end"]] for row in passages)
    assert "\n\n".join(row["text"] for row in passages) == text


@pytest.mark.parametrize("rows", [
    "<tr><td>A<td>12<tr><td>B<td>19",
    "<tr><td>A<td>12</tr><tr><td>B<td>19</tr>",
    "<tr><td>A</td><td>12</td><tr><td>B</td><td>19</td>",
    "<tr><th>A<td>12<tr><th>B<td>19",
])
def test_html_optional_cell_and_row_endings_preserve_exact_label_value_rows(rows):
    raw = "<article><h2>Results</h2><table>" + rows + "</table></article>"
    explicit = "<article><h2>Results</h2><table><tr><td>A</td><td>12</td></tr><tr><td>B</td><td>19</td></tr></table></article>"
    assert sources.article_text(raw) == sources.article_text(explicit) == "Results\n\nA | 12\n\nB | 19"


def test_html_optional_group_endings_preserve_caption_headers_spans_and_empty_cells():
    raw = ('<article><h2>Results</h2><table><caption>Reported yields.</caption><thead>'
        '<tr><th rowspan="2">Sample<th colspan="2">Yield (mg)<tr><th>Early<th>Late'
        '<tbody><tr><th rowspan="2">A<td>1.<em>23</em><td>4.<strong>56</strong>'
        '<tr><td>7.89<td><tfoot><tr><td colspan="3">Source caveat.</table></article>')
    assert sources.article_text(raw) == (
        "Results\n\nReported yields.\n\nSample | Yield (mg) | \n\n | Early | Late"
        "\n\nA | 1.23 | 4.56\n\n | 7.89 | \n\nSource caveat. |  | ")


def test_html_optional_endings_in_nested_tables_do_not_close_outer_cells():
    raw = ('<article><h2>Results</h2><table><tr><th>Group<th>Records<th>Note'
        '<tr><th>A<td><table><tr><th>Time<th>Yield<tr><th>Early<td>1.<em>23</em> mg'
        '<tr><th>Late<td>4.56 mg</table><td>Independent note.'
        '<tr><th>B<td>7.89 mg<td>Other note.</table></article>')
    assert sources.article_text(raw) == (
        "Results\n\nGroup | Records | Note\n\nA | [\nTime | Yield\nEarly | 1.23 mg"
        "\nLate | 4.56 mg\n] | Independent note.\n\nB | 7.89 mg | Other note.")


def test_html_optional_endings_keep_compact_fallback_rows_and_original_spans(monkeypatch):
    monkeypatch.setattr(sources, "MAX_HTML_TABLE_EXPANSION", 1)
    raw = ('<article><h2>Results</h2><table><tbody>'
        '<tr><td rowspan="0" colspan="1000">A 1.<em>23</em> mg'
        '<tr><td>B 4.<strong>56</strong> mg</table></article>')
    text = sources.article_text(raw)
    table = ElementTree.fromstring(text.split("\n\n", 1)[1])
    rows = table.findall("./tbody/tr")
    assert len(rows) == 2
    assert [row.find("td").text for row in rows] == ["A 1.23 mg", "B 4.56 mg"]
    assert rows[0].find("td").attrib == {"rowspan": "0", "colspan": "1000"}


def test_html_optional_endings_canonical_passages_reproduce_measurements_and_offsets():
    from canary.coverage_runtime import canonical_passages
    raw = ('<article><h2>Results</h2><table><tr><th>Group<th>Yield'
        '<tr><td>A<td>1.<em>23</em> mg<tr><td>B<td>4.<span>56</span> mg'
        '</table><p>Source caveat.</p></article>')
    text = sources.article_text(raw)
    passages = canonical_passages(text, "W1")
    assert [row["text"] for row in passages] == [
        "Results", "Group | Yield", "A | 1.23 mg", "B | 4.56 mg", "Source caveat."]
    assert all(row["reference_id"] == "W1" and row["text"] == text[row["start"]:row["end"]] for row in passages)
    assert "\n\n".join(row["text"] for row in passages) == text


@pytest.mark.parametrize("heading", ["h2", "h3", "h4", "h5", "h6"])
def test_html_optional_paragraph_endings_preserve_full_article_methods_results_and_inline_values(heading):
    paragraphs = ["Synthetic background on recording context.",
        "Measured 1.<em>23</em> mg after recording subject and purpose.",
        "Reported 4.<span>56</span> mg with p&lt;<strong>0.05</strong>."]
    def article(ending):
        return ('<article><p>' + paragraphs[0] + ending + '<' + heading + '>Methods</' + heading + '>'
            '<p>' + paragraphs[1] + ending + '<' + heading + '>Results</' + heading + '>'
            '<p>' + paragraphs[2] + ending + '</article>')
    expected = ("Synthetic background on recording context.\n\nMethods"
        "\n\nMeasured 1.23 mg after recording subject and purpose.\n\nResults"
        "\n\nReported 4.56 mg with p<0.05.")
    assert sources.article_text(article("")) == sources.article_text(article("</p>")) == expected


@pytest.mark.parametrize("container", ["div", "section"])
def test_html_block_starter_closes_omitted_paragraph_before_article_sections(container):
    raw = ('<article><p>Background.<' + container + '><h2>Methods</h2>'
        '<p>Measured 1.<em>23</em> mg.<p>Measured 4.<span>56</span> mg.</p></' + container + '></article>')
    explicit = ('<article><p>Background.</p><' + container + '><h2>Methods</h2>'
        '<p>Measured 1.<em>23</em> mg.</p><p>Measured 4.<span>56</span> mg.</p></' + container + '></article>')
    assert sources.article_text(raw) == sources.article_text(explicit) == (
        "Background.\n\nMethods\n\nMeasured 1.23 mg.\n\nMeasured 4.56 mg.")


def test_html_implicit_paragraph_close_preserves_optional_and_nested_table_boundaries():
    raw = ('<article><p>Background.<h2>Results</h2><p>Table follows.'
        '<table><tr><th>Group<th>Records<tr><th>A<td><p>Inner records.'
        '<table><tr><th>Time<th>Yield<tr><td>Early<td>1.<em>23</em> mg</table>'
        '<tr><th>B<td>4.56 mg</table><p>Source caveat.</article>')
    assert sources.article_text(raw) == (
        "Background.\n\nResults\n\nTable follows.\n\nGroup | Records"
        "\n\nA | Inner records.\n[\nTime | Yield\nEarly | 1.23 mg\n]"
        "\n\nB | 4.56 mg\n\nSource caveat.")


def test_html_optional_paragraph_endings_keep_exact_canonical_section_and_result_offsets():
    from canary.coverage_runtime import canonical_passages
    raw = ('<article><p>Background.<h2>Methods</h2><p>Measured 1.<em>23</em> mg.'
        '<h2>Results</h2><p>Reported 4.<span>56</span> mg with p&lt;<strong>0.05</strong>.</article>')
    text = sources.article_text(raw)
    passages = canonical_passages(text, "W1")
    assert [row["text"] for row in passages] == [
        "Background.", "Methods", "Measured 1.23 mg.", "Results", "Reported 4.56 mg with p<0.05."]
    assert all(row["reference_id"] == "W1" and row["text"] == text[row["start"]:row["end"]] for row in passages)
    assert "\n\n".join(row["text"] for row in passages) == text


@pytest.mark.parametrize("document", ["jats", "namespaced-jats", "tei"])
def test_xml_spanned_tables_match_html_literal_rows_and_inline_measurements(document):
    table = ('<table><caption>Measured yields.</caption><tr><th>Group</th><th>Yield (mg)</th></tr>'
        '<tr><td rowspan="2">A</td><td>1.<em>23</em></td></tr><tr><td>4.<span>56</span></td></tr>'
        '<tr><td colspan="2">Reported summary.</td></tr></table>')
    expected = "Results\n\nMeasured yields.\n\nGroup | Yield (mg)\n\nA | 1.23\n\n | 4.56\n\nReported summary. | "
    html = sources.article_text("<article><h2>Results</h2>" + table + "</article>")
    if document == "tei":
        table = table.replace("tr>", "row>").replace("td", "cell").replace("th", "cell")
        table = table.replace("rowspan=", "rows=").replace("colspan=", "cols=")
        table = table.replace("<caption>", "<head>").replace("</caption>", "</head>")
        raw = '<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body><head>Results</head>' + table + '</body></text></TEI>'
    else:
        namespace = ' xmlns="urn:synthetic-jats"' if document == "namespaced-jats" else ""
        raw = '<article' + namespace + '><body><sec><title>Results</title>' + table + '</sec></body></article>'
    assert sources._xml_text(raw.encode()) == html == expected


def test_xml_table_spans_respect_row_groups_and_explicit_empty_cells():
    table = ('<table><thead><tr><th rowspan="2">Group</th><th colspan="2">Yield (mg)</th></tr>'
        '<tr><th>Early</th><th>Late</th></tr></thead><tbody><tr><td rowspan="0">A</td>'
        '<td>1.<italic>23</italic></td><td>4.56</td></tr><tr><td>7.89</td><td/></tr></tbody>'
        '<tbody><tr><td>B</td><td/><td>10.11</td></tr></tbody></table>')
    raw = '<article><body><sec><title>Results</title>' + table + '</sec></body></article>'
    assert sources._xml_text(raw.encode()) == sources.article_text('<article><h2>Results</h2>' + table + '</article>') == (
        "Results\n\nGroup | Yield (mg) | \n\n | Early | Late\n\nA | 1.23 | 4.56\n\n | 7.89 | \n\nB |  | 10.11")


def test_xml_nested_tables_keep_labels_captions_literal_text_tails_and_row_boundaries():
    raw = ('<article><body><p>Source lead.</p><table><label>Table 1.</label><caption><title>Reported yields.</title></caption>'
        '<tr><th>Group</th><th>Records</th></tr><tr><th>A</th><td>Before 1.<italic>23</italic> mg '
        '<table><head>Nested results.</head><tr><th>Early</th><td>4.<italic>56</italic> mg</td></tr>'
        '<tr><th>Late</th><td>7.89 mg</td></tr></table> After records.</td></tr></table>'
        '<p>Source caveat.</p></body></article>')
    assert sources._xml_text(raw.encode()) == (
        "Source lead.\n\nTable 1.\n\nReported yields.\n\nGroup | Records\n\nA | Before 1.23 mg"
        "\n[\nNested results.\nEarly | 4.56 mg\nLate | 7.89 mg\n]\nAfter records.\n\nSource caveat.")


def test_xml_tables_share_budget_across_abstract_body_and_back(monkeypatch):
    monkeypatch.setattr(sources, "MAX_HTML_TABLE_EXPANSION", 24)
    raw = ('<article><front><abstract><table><tr><th>A</th><td>1.23 mg</td></tr></table></abstract></front>'
        '<body><table><tr><th>B</th><td>4.56 mg</td></tr></table></body>'
        '<back><table><tr><th>C</th><td>7.89 mg</td></tr></table></back></article>')
    assert sources._xml_text(raw.encode()) == (
        "A | 1.23 mg\n\nB | 4.56 mg\n\n<table>\n<tr><th>C</th><td>7.89 mg</td></tr>\n</table>")


def test_xml_thousand_accumulating_spans_use_bounded_original_cell_markup(monkeypatch):
    def no_dense_expansion(*args):
        result = range(*args)
        assert len(result) < 1000, "XML spans bypassed the shared preflight bound"
        return result
    monkeypatch.setattr(sources, "range", no_dense_expansion, raising=False)
    values = ["R" + str(index).zfill(4) + " 1." + str(index).zfill(4) + " mg" for index in range(1000)]
    raw = '<article><body><table><tbody>' + ''.join(
        '<tr><td rowspan="0" colspan="1000">' + value + '</td></tr>' for value in values) + '</tbody></table></body></article>'
    table = ElementTree.fromstring(sources._xml_text(raw.encode()))
    cells = table.findall('./tbody/tr/td')
    assert len(cells) == 1000 and [cell.text for cell in cells] == values
    assert all(cell.attrib == {"rowspan": "0", "colspan": "1000"} for cell in cells)


def test_tei_compact_fallback_preserves_original_rows_cols_and_role_attributes(monkeypatch):
    monkeypatch.setattr(sources, "MAX_HTML_TABLE_EXPANSION", 1)
    raw = ('<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body><table>'
        '<row><cell rows="2" cols="2" role="label">A</cell><cell>1.<hi>23</hi> mg</cell></row>'
        '<row><cell>4.56 mg</cell></row></table></body></text></TEI>')
    table = ElementTree.fromstring(sources._xml_text(raw.encode()))
    cells = table.findall('./row/cell')
    assert [cell.text for cell in cells] == ['A', '1.23 mg', '4.56 mg']
    assert cells[0].attrib == {"rows": "2", "cols": "2", "role": "label"}
    assert "rowspan" not in cells[0].attrib and "colspan" not in cells[0].attrib


def test_xml_spanned_row_passages_reproduce_exact_canonical_label_value_slices():
    from canary.coverage_runtime import canonical_passages
    raw = ('<article><body><table><tr><th>Group</th><th>Yield</th></tr>'
        '<tr><td rowspan="2">A</td><td>1.<italic>23</italic> mg</td></tr>'
        '<tr><td>4.56 mg</td></tr></table><p>Source caveat.</p></body></article>')
    text = sources._xml_text(raw.encode())
    passages = canonical_passages(text, "W1")
    assert [row["text"] for row in passages] == ["Group | Yield", "A | 1.23 mg", "| 4.56 mg", "Source caveat."]
    assert all(row["reference_id"] == "W1" and row["text"] == text[row["start"]:row["end"]] for row in passages)
    result = next(row for row in passages if '4.56 mg' in row['text'])
    assert [cell.strip() for cell in result['text'].split('|')] == ['', '4.56 mg']


@pytest.mark.parametrize("namespace", ["", ' xmlns="urn:synthetic-cals"'])
def test_cals_plain_row_entry_tables_keep_literal_rows_and_inline_values(namespace):
    raw = ('<article' + namespace + '><body><sec><title>Results</title><table><title>Measured yields.</title>'
        '<row><entry>Group</entry><entry>Yield (mg)</entry></row>'
        '<row><entry>A</entry><entry>1.<emphasis>23</emphasis></entry></row>'
        '<row><entry>B</entry><entry>4.56</entry></row></table></sec></body></article>')
    assert sources._xml_text(raw.encode()) == "Results\n\nMeasured yields.\n\nGroup | Yield (mg)\n\nA | 1.23\n\nB | 4.56"


def _cals_named_table():
    return ('<table id="yields"><title>Reported yields.</title><tgroup cols="2">'
        '<colspec colnum="1" colname="group"/><colspec colnum="2" colname="mass" colwidth="1*"/>'
        '<spanspec spanname="both" namest="group" nameend="mass"/>'
        '<thead><row><entry colname="group">Group</entry><entry colname="mass">Yield (mg)</entry></row></thead>'
        '<tbody><row><entry colname="group" morerows="1">A</entry>'
        '<entry colname="mass">1.<emphasis>23</emphasis> mg</entry></row>'
        '<row><entry colname="mass">4.<italic>56</italic> mg</entry></row>'
        '<row><entry spanname="both">Reported summary.</entry></row></tbody></tgroup>'
        '<note><para>Source caveat.</para></note></table>')


@pytest.mark.parametrize("namespace", ["", ' xmlns="urn:synthetic-cals"'])
def test_cals_named_columns_and_spans_retain_original_markup_metadata_and_notes(namespace):
    raw = '<article' + namespace + '><body>' + _cals_named_table() + '</body></article>'
    text = sources._xml_text(raw.encode())
    table = ElementTree.fromstring(text)
    assert table.attrib == {"id": "yields"}
    assert table.find('title').text == 'Reported yields.'
    assert table.find('tgroup').attrib == {"cols": "2"}
    assert [node.attrib for node in table.findall('./tgroup/colspec')] == [
        {"colnum": "1", "colname": "group"}, {"colnum": "2", "colname": "mass", "colwidth": "1*"}]
    assert table.find('./tgroup/spanspec').attrib == {"spanname": "both", "namest": "group", "nameend": "mass"}
    entries = table.findall('./tgroup/tbody/row/entry')
    assert [entry.text for entry in entries] == ['A', '1.23 mg', '4.56 mg', 'Reported summary.']
    assert entries[0].attrib == {"colname": "group", "morerows": "1"}
    assert entries[-1].attrib == {"spanname": "both"}
    assert table.find('./note/para').text == 'Source caveat.'
    assert text.count('1.23 mg') == text.count('4.56 mg') == 1 and 'rowspan' not in text


def test_unknown_xml_table_structure_retains_original_cells_attributes_and_literal_measurements():
    raw = ('<article><body><table id="observations"><caption>Measured yields.</caption>'
        '<observations unit="mg"><observation group="A">1.<italic>23</italic></observation>'
        '<observation group="B">4.56</observation></observations></table></body></article>')
    table = ElementTree.fromstring(sources._xml_text(raw.encode()))
    assert table.attrib == {"id": "observations"}
    assert table.find('caption').text == 'Measured yields.'
    assert table.find('observations').attrib == {"unit": "mg"}
    observations = table.findall('./observations/observation')
    assert [(row.attrib, row.text) for row in observations] == [({"group": "A"}, '1.23'), ({"group": "B"}, '4.56')]


def test_partly_unknown_xml_row_keeps_unmapped_literal_value_in_source_structure():
    raw = '<article><body><table><row><entry>A</entry><measured unit="mg">1.23</measured></row></table></body></article>'
    table = ElementTree.fromstring(sources._xml_text(raw.encode()))
    assert table.find('./row/entry').text == 'A'
    assert table.find('./row/measured').text == '1.23'
    assert table.find('./row/measured').attrib == {"unit": "mg"}


def test_nested_cals_named_table_stays_inside_its_enclosing_cell():
    raw = ('<article><body><table><tr><th>Group</th><th>Records</th></tr>'
        '<tr><th>A</th><td>Before records.' + _cals_named_table() + ' After records.</td></tr>'
        '<tr><th>B</th><td>7.89 mg</td></tr></table></body></article>')
    text = sources._xml_text(raw.encode())
    assert text.startswith('Group | Records\n\nA | Before records.\n[\n<table id="yields">')
    assert text.endswith(']\nAfter records.\n\nB | 7.89 mg')
    assert text.count('1.23 mg') == text.count('4.56 mg') == text.count('7.89 mg') == 1
    assert '<entry colname="group" morerows="1">A</entry>' in text


def test_cals_plain_entries_use_compact_source_cells_when_shared_budget_is_exhausted(monkeypatch):
    monkeypatch.setattr(sources, 'MAX_HTML_TABLE_EXPANSION', 1)
    raw = '<article><body><table><row><entry>A</entry><entry>1.<emphasis>23</emphasis> mg</entry></row></table></body></article>'
    table = ElementTree.fromstring(sources._xml_text(raw.encode()))
    assert [cell.text for cell in table.findall('./row/entry')] == ['A', '1.23 mg']


def test_cals_source_markup_passages_reproduce_exact_canonical_metadata_and_value_slices():
    from canary.coverage_runtime import canonical_passages
    raw = '<article><body><p>Source lead.</p>' + _cals_named_table() + '<p>Source tail.</p></body></article>'
    text = sources._xml_text(raw.encode())
    passages = canonical_passages(text, 'W1')
    assert all(row['reference_id'] == 'W1' and row['text'] == text[row['start']:row['end']] for row in passages)
    assert '\n\n'.join(row['text'] for row in passages) == text
    selected = next(row for row in passages if '1.23 mg' in row['text'])
    assert 'morerows="1"' in selected['text'] and 'colname="mass"' in selected['text']
    assert '4.56 mg' in selected['text'] and 'Source caveat.' in selected['text']
