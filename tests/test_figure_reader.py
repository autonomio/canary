from fractions import Fraction

import pytest

from canary.figure_reader import figures, values


@pytest.mark.parametrize('source, expected', [
    ('Two hundred and fifteen participants', {215}),
    ('Two hundred patients, then three hundred', {200, 300}),
    ('One thousand seven hundred and sixty', {1760}),
    ('Twenty–two events', {22}),
    ('twenty participants and two controls', {20, 2}),
    ('Mean 40.2361.98 minutes', {'40.23', '1.98'}),
    ('Mean 40.239 minutes', {'40.239'}),
    ('CI [1,000, 2,000] [17]', {1000, 2000}),
    ('CI [10,20] [18–20]', {10, 20}),
    ('At 90/60 mmHg, 1/5 had symptoms', {90, 60, 1, 5}),
    ('At 2 × 10³ and 3e-2', {2000, '0.03'}),
    ('1 760, 2 134 and 23 455', {1760, 2134, 23455}),
    ('0.9% saline, 0-9 years', {'0.9', 0, 9}),
])
def test_only_complete_values_are_available(source, expected):
    assert values(source) == {Fraction(v) for v in expected}


@pytest.mark.parametrize('separator', [' ', ',', '\u00a0', '\u2009', '\u202f', ''])
def test_grouping_preserves_the_value_and_the_source_offsets(separator):
    for value in (1760, 12345, 1000000, 12345678):
        written = f'{value:,}'.replace(',', separator)
        source = f'A total of {written} participants [23].'
        assert values(source) == {value}
        assert [source[f.start:f.end] for f in figures(source)] == [written]


@pytest.mark.parametrize('dash', ['-', '‐', '–', '—', '−', ' to '])
@pytest.mark.parametrize('point', ['.', '·'])
def test_range_endpoints_are_indivisible(dash, point):
    for left, right in [('0.9', '1.2'), ('1.05', '1.45'), ('0.09', '0.99')]:
        source = f'CI {left}{dash}{right} mg [27]'.replace('.', point)
        assert values(source) == {Fraction(left), Fraction(right)}


@pytest.mark.parametrize('sign', ['', '-', '−', '+'])
@pytest.mark.parametrize('scale', ['·10⁹', ' × 10^9', 'e9', ' x 10⁹'])
def test_exponents_belong_to_one_number(sign, scale):
    assert values(sign + '5' + scale) == {5000000000}
