import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location('yun_library', Path(__file__).parents[1] / 'scripts' / 'yun_library.py')
library = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(library)

ARTICLE = b'''<article><front><article-meta><article-id pub-id-type="doi">10.1/x</article-id>
<title-group><article-title>A  trial</article-title></title-group>
<contrib-group><contrib contrib-type="author"><name><surname>Lee</surname><given-names>Ana</given-names></name></contrib></contrib-group>
<pub-date><year>2010</year></pub-date>
<abstract><sec><title>Background</title><p>Why.</p></sec><sec><title>Results</title><p>5 of 50 died.</p></sec></abstract>
<abstract abstract-type="graphical"><p>Picture.</p></abstract></article-meta></front>
<body><sec><title>Results</title><p>Deaths are in <table-wrap><label>Table 1</label><caption><p>Deaths</p></caption>
<table><tr><th>Arm</th><th>n</th></tr><tr><td>Drug</td><td>5/50</td></tr></table></table-wrap> the table.</p></sec></body>
<back><ack><p>Thanks.</p></ack><ref-list><ref>Cited work.</ref></ref-list></back></article>'''


def test_an_article_keeps_its_abstract_headings_tables_and_back_matter_without_references():
    body, fields = library.convert(ARTICLE)
    assert body.splitlines()[:8] == ['A trial', '', 'Abstract', 'Background', 'Why.', 'Results', '5 of 50 died.', '']
    assert 'Table 1\nDeaths\nArm\tn\nDrug\t5/50' in body and 'Deaths are in the table.' in body and 'Thanks.' in body
    assert 'Cited work' not in body and 'Picture' not in body
    assert fields == {'title': 'A trial', 'doi': '10.1/x', 'year': 2010, 'authors': ['Ana Lee'],
                      'abstract': 'Background\nWhy.\nResults\n5 of 50 died.'}


def test_authors_without_a_contributor_type_are_kept_and_editors_are_not():
    contributors = (b'<contrib-group><contrib><name><surname>Rehm</surname><given-names>Susan</given-names></name></contrib>'
                    b'<contrib><string-name>Bo Chen</string-name></contrib><contrib contrib-type="author"><collab>Trial Group</collab></contrib>'
                    b'<contrib contrib-type="editor"><name><surname>Ed</surname></name></contrib><contrib/></contrib-group>')
    _, fields = library.convert(ARTICLE.replace(b'<contrib-group><contrib contrib-type="author"><name><surname>Lee</surname>'
                                                b'<given-names>Ana</given-names></name></contrib></contrib-group>', contributors))
    assert fields['authors'] == ['Susan Rehm', 'Bo Chen', 'Trial Group']


def test_a_scanned_body_and_an_ncbi_article_set_are_read():
    scanned = ARTICLE.replace(b'<body><sec>', b'<body><preformat>Line  one\nLine two</preformat><sec>')
    body, _ = library.convert(b'<pmc-articleset>' + scanned + b'</pmc-articleset>')
    assert 'Line one\nLine two' in body
    with pytest.raises(ValueError, match='No article metadata'):
        library.convert(b'<pmc-articleset></pmc-articleset>')


def test_the_library_is_written_by_split_from_saved_downloads_and_reports_abstract_only_articles(tmp_path):
    reference = tmp_path / 'reference.json'
    reference.write_text(json.dumps([{'pmcid': 1, 'split': 'TEST'}, {'pmcid': 1, 'split': 'TEST'}, {'pmcid': 2, 'split': 'DEV'}]))
    raw = tmp_path / 'library' / 'raw'
    raw.mkdir(parents=True)
    (raw / 'PMC1.xml').write_bytes(ARTICLE)
    (raw / 'PMC2.xml').write_bytes(ARTICLE.split(b'<body>')[0] + b'</article>')
    report = library.build(reference, tmp_path / 'library')
    assert report == {'splits': {'DEV': {'articles': 1, 'written': 1}, 'TEST': {'articles': 1, 'written': 1}}, 'failed': [],
                      'abstract_only': [{'pmcid': '2', 'split': 'DEV'}]}
    assert (tmp_path / 'library' / 'test' / 'PMC1.txt').read_text().startswith('A trial')
    assert json.loads((tmp_path / 'library' / 'test-metadata.jsonl').read_text())['file'] == 'PMC1.txt'


def test_a_malformed_article_is_reported_as_failed_and_the_rest_are_still_written(tmp_path):
    reference = tmp_path / 'reference.json'
    reference.write_text(json.dumps([{'pmcid': 1, 'split': 'TEST'}, {'pmcid': 3, 'split': 'TEST'}]))
    raw = tmp_path / 'library' / 'raw'
    raw.mkdir(parents=True)
    (raw / 'PMC1.xml').write_bytes(ARTICLE)
    (raw / 'PMC3.xml').write_bytes(b'<article><front>')
    report = library.build(reference, tmp_path / 'library')
    assert report['splits'] == {'TEST': {'articles': 2, 'written': 1}}
    assert [(f['pmcid'], f['error'].startswith('Malformed XML')) for f in report['failed']] == [('3', True)]
    with pytest.raises(ValueError, match='Malformed XML'):
        library.convert(b'not xml')
