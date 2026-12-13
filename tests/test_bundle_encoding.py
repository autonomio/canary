"""Lossless delivered JSON, independent of model behavior or scientific judgment."""
import base64
import copy
import hashlib
import json
import lzma
import subprocess
import tracemalloc

import jsonschema
import pytest

from canary import bundle_connectors, bundle_encoding as codec
from test_compact_bundle import prepared


def earlier_layout(contribution):
    """Version 1 as recorded before the bundle manifest was compressed: both artifacts reference-packed."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(codec, 'COMPRESSED', None)
        return codec.encode(contribution)


def research(contribution):
    return next(a['content'] for a in contribution['result']['artifacts'] if a['name'] == 'canary-research.json')


@pytest.fixture
def contribution(tmp_path):
    prepared(tmp_path)
    result = bundle_connectors.resolvent(tmp_path)
    text = 'Synthetic Unicode quotation — αβγ; tabs\tand newlines\n' * 50
    result['method_metadata']['a~/b'] = text
    repeated = {'reading': 'Synthetic repeated reading note. ' * 40, 'unknown': None, 'values': [1, 1.5, False]}
    result['method_metadata']['canary_view'] = {'first': repeated, 'second': copy.deepcopy(repeated),
        'quote': text, 'literal': [{codec.REF: '/not/a/reference'}, {codec.VALUE: 0},
                                  {codec.LITERAL: {codec.REF: '/still/literal'}}, {codec.NUMBER: 'literal'},
                                  {codec.OBJECT: 'literal'}]}
    return result


def test_extension_checksum_bounds_memory_for_large_unicode_artifacts():
    content = json.dumps({'text': 'a' * (8 * 1024**2) + '\U0001d6fc', 'escaped': '"\\\n'},
                         ensure_ascii=False)
    value = {'view': {'z': [1.0, -0.0, None], 'a': {'b': '\t', 'a': '\u03b1'}},
             'artifacts': ['', content, 'another artifact']}
    expected = hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                        separators=(',', ':')).encode('utf-8')).hexdigest()
    tracemalloc.start()
    try:
        actual = codec._digest(value)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert actual == expected
    assert peak < 2 * len(content)


def test_reference_roundtrip_keeps_every_value_and_native_contract(contribution):
    original = copy.deepcopy(contribution)
    encoded = codec.encode(contribution)
    assert codec.header(encoded)['format'] == 'canary.references'
    assert len(codec.dumps(encoded).encode()) < len(codec.dumps(original).encode())
    assert codec.expand(json.loads(codec.dumps(encoded))) == original
    assert contribution == original
    assert codec.encode(encoded) == encoded
    for field in ('claims', 'evidence', 'sources'):
        assert encoded[field] == original[field]
    from pathlib import Path
    schema = json.loads((Path(__file__).parent/'fixtures/resolvent-submission.schema.json').read_text())
    jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker()).validate(encoded)


def test_expansion_accepts_consumer_context_and_does_not_share_mutable_aliases(contribution):
    encoded = codec.encode(contribution)
    encoded['method_metadata']['consumer_context'] = {'question_snapshot': 'Synthetic extra context'}
    expected = copy.deepcopy(contribution)
    expected['method_metadata']['consumer_context'] = encoded['method_metadata']['consumer_context']
    decoded = codec.expand(encoded)
    assert decoded == expected
    decoded['method_metadata']['canary_view']['first']['values'].append(2)
    assert decoded['method_metadata']['canary_view']['second']['values'] == [1, 1.5, False]
    assert codec.expand(encoded) == expected


def test_browser_json_roundtrip_preserves_original_numbers_and_artifact_strings(contribution):
    numbers = {'float': 1.0, 'negative_zero': -0.0, 'padding': 'Synthetic native floating point. '*20}
    contribution['method_metadata']['native_float_fixture'] = numbers
    view = contribution['method_metadata']['canary_view']
    view['floats'] = copy.deepcopy(numbers)
    view['large_integer'] = 9007199254740993
    ordered = {'10': 'First numeric key. '*20, '2': 'Second numeric key. '*20, 'tail': 'Keep insertion order.'}
    contribution['method_metadata']['native_order_fixture'] = ordered
    view['ordered_fixture'] = copy.deepcopy(ordered)
    artifact = contribution['result']['artifacts'][1]
    raw = json.loads(artifact['content'])
    raw['numeric_fixture'] = {'float': 1.0, 'large_integer': 9007199254740993, 'negative_zero': -0.0}
    raw['ordered_fixture'] = copy.deepcopy(ordered)
    artifact['content'] = json.dumps(raw, ensure_ascii=False)
    encoded = codec.encode(contribution)
    browser = subprocess.run(['node', '-e',
        "let s='';process.stdin.setEncoding('utf8');process.stdin.on('data',x=>s+=x);"
        "process.stdin.on('end',()=>process.stdout.write(JSON.stringify(JSON.parse(s))));"],
        input=codec.dumps(encoded), text=True, capture_output=True, timeout=15, check=True)
    decoded = codec.expand(json.loads(browser.stdout))
    assert decoded == contribution
    assert decoded['result']['artifacts'][1]['content'] == artifact['content']


def test_unrecognized_artifact_format_is_preserved_byte_for_byte(contribution):
    content = json.dumps({'format': 'Synthetic pretty JSON', 'verbatim': 'α\nβ'}, ensure_ascii=False, indent=2)+'\n'
    for artifact in contribution['result']['artifacts']:
        artifact['content'] = content
    encoded = codec.encode(contribution)
    # The research artifact is kept verbatim; the bundle manifest is compressed whole.
    assert research(encoded) == content
    assert codec.expand(encoded) == contribution


def test_legacy_and_small_contributions_need_no_encoding():
    plain = {'result': {'artifacts': []}, 'method_metadata': {}}
    assert codec.encode(plain) == plain
    assert codec.expand(plain) == plain
    assert codec.header(plain) is None


def test_multimegabyte_repetition_is_reconstructed_without_shortening(contribution):
    text = 'Synthetic large exact value — ' * 18000
    contribution['method_metadata']['large_fixture'] = text
    contribution['method_metadata']['canary_view']['large_copies'] = [text]*6
    assert len(codec.dumps(contribution).encode()) > 3_000_000
    encoded = codec.encode(contribution)
    assert len(codec.dumps(encoded).encode()) < 2_097_152
    assert codec.expand(encoded) == contribution


def test_large_native_record_is_complete_even_when_it_cannot_shrink():
    text = 'Synthetic native value. ' * 140000
    plain = {'result': {'artifacts': []}, 'method_metadata': {},
             'sources': [{'id': 's1', 'excerpt': text}], 'claims': [], 'evidence': []}
    assert len(codec.dumps(plain).encode()) > 3_000_000
    encoded = codec.encode(plain)
    assert encoded == plain and encoded['sources'][0]['excerpt'] == text


@pytest.mark.parametrize('failure', ['version', 'bool_version', 'null_header', 'missing_view', 'index', 'cycle',
                                    'pointer', 'missing', 'artifact_index', 'duplicate_artifact', 'checksum',
                                    'base64', 'trailing_data', 'larger_than_recorded', 'smaller_than_recorded',
                                    'beyond_limit', 'compressed_checksum', 'compressed_and_listed',
                                    'compressed_research', 'compressed_header'])
def test_invalid_reference_encoding_is_reported(contribution, failure):
    encoded = codec.encode(contribution)
    header = encoded['method_metadata']['canary_encoding']
    manifest = header['compressed'][0]
    artifact = encoded['result']['artifacts'][manifest['index']]
    stream = base64.b64decode(artifact['content'])
    if failure == 'version': header['version'] = 2
    elif failure == 'bool_version': header['version'] = True
    elif failure == 'null_header': encoded['method_metadata']['canary_encoding'] = None
    elif failure == 'missing_view': del encoded['method_metadata']['canary_view']
    elif failure == 'index': encoded['method_metadata']['canary_view'] = {codec.VALUE: -1}
    elif failure == 'cycle':
        header['values'][0] = {codec.VALUE: 0}
        encoded['method_metadata']['canary_view'] = {codec.VALUE: 0}
    elif failure == 'pointer': encoded['method_metadata']['canary_view'] = {codec.REF: '/method_metadata/canary_view'}
    elif failure == 'missing': encoded['method_metadata']['canary_view'] = {codec.REF: '/sources/999999/excerpt'}
    elif failure == 'artifact_index': header['artifacts'][0]['index'] = -1
    elif failure == 'duplicate_artifact': header['artifacts'].append(copy.deepcopy(header['artifacts'][0]))
    elif failure == 'checksum': header['sha256'] = '0'*64
    elif failure == 'base64': artifact['content'] = '!' + artifact['content']
    elif failure == 'trailing_data': artifact['content'] = base64.b64encode(stream + b'trailing').decode()
    elif failure == 'larger_than_recorded': manifest['bytes'] -= 1
    elif failure == 'smaller_than_recorded': manifest['bytes'] += 1
    elif failure == 'beyond_limit': manifest['bytes'] = codec.COMPRESSED_LIMIT + 1
    elif failure == 'compressed_checksum': manifest['sha256'] = '0'*64
    elif failure == 'compressed_and_listed': manifest['index'] = header['artifacts'][0]['index']
    elif failure == 'compressed_research': manifest['name'] = 'canary-research.json'
    elif failure == 'compressed_header': header['compressed'] = manifest
    with pytest.raises(ValueError): codec.expand(encoded)


def test_compressed_manifest_cannot_inflate_beyond_its_recorded_size(contribution):
    encoded = codec.encode(contribution)
    manifest = encoded['method_metadata']['canary_encoding']['compressed'][0]
    bomb = lzma.compress(b' ' * 2 * 1024 * 1024)  # 2 MiB from a few hundred bytes.
    encoded['result']['artifacts'][manifest['index']]['content'] = base64.b64encode(bomb).decode()
    manifest['bytes'] = 1024
    with pytest.raises(ValueError, match='Invalid compressed'):
        codec.expand(encoded)


def test_receiver_reader_decodes_the_research_artifact_without_the_manifest(contribution):
    # Resolvent's research-state reader decodes version 1: the listed artifacts and view, checked by
    # sha256. It never reads the bundle manifest, here replaced as in its own reader test.
    encoded = codec.encode(contribution)
    header = encoded['method_metadata']['canary_encoding']
    assert header['version'] == 1 and [a['name'] for a in header['artifacts']] == ['canary-research.json']
    assert [c['name'] for c in header['compressed']] == ['canary-bundle.json']
    reader = copy.deepcopy(encoded)
    del reader['method_metadata']['canary_encoding']['compressed']
    reader['result']['artifacts'][header['compressed'][0]['index']]['content'] = 'unused' * 10000
    assert research(codec.expand(reader)) == research(contribution)


def test_earlier_layout_remains_readable_and_is_packed_again_from_its_expansion(contribution):
    earlier = earlier_layout(contribution)
    header = codec.header(earlier)
    assert 'compressed' not in header and {a['name'] for a in header['artifacts']} == codec.ARTIFACTS
    assert codec.expand(json.loads(codec.dumps(earlier))) == contribution
    assert codec.encode(earlier) == earlier  # A recorded contribution is returned as recorded.
    again = codec.encode(codec.expand(earlier))
    assert codec.header(again)['compressed'] and codec.expand(again) == contribution
    for field in ('claims', 'evidence', 'sources'):
        assert again[field] == earlier[field]
