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
def test_only_complete_values_are_available(source: str, expected: set) -> None:
    assert values(source) == {Fraction(v) for v in expected}


@pytest.mark.parametrize('separator', [' ', ',', '\u00a0', '\u2009', '\u202f', ''])
def test_grouping_preserves_the_value_and_the_source_offsets(separator: str) -> None:
    for value in (1760, 12345, 1000000, 12345678):
        written = f'{value:,}'.replace(',', separator)
        source = f'A total of {written} participants [23].'
        assert values(source) == {value}
        assert [source[f.start:f.end] for f in figures(source)] == [written]


@pytest.mark.parametrize('dash', ['-', '‐', '–', '—', '−', ' to '])
@pytest.mark.parametrize('point', ['.', '·'])
def test_range_endpoints_are_indivisible(dash: str, point: str) -> None:
    for left, right in [('0.9', '1.2'), ('1.05', '1.45'), ('0.09', '0.99')]:
        source = f'CI {left}{dash}{right} mg [27]'.replace('.', point)
        assert values(source) == {Fraction(left), Fraction(right)}


@pytest.mark.parametrize('sign', ['', '-', '−', '+'])
@pytest.mark.parametrize('scale', ['·10⁹', ' × 10^9', 'e9', ' x 10⁹'])
def test_exponents_belong_to_one_number(sign: str, scale: str) -> None:
    assert values(sign + '5' + scale) == {5000000000}


@pytest.mark.parametrize('row, expected', [
    ('THA 52-0 (21-1) 21-7 (20-7) 35-8 (26.8)**', {'52', '21.1', '21.7', '20.7', '35.8', '26.8'}),
    ('Placebo 57-0 (22 0) 43-1 (28-7)* 42-9 (26 0)**', {'57', '22', '43.1', '28.7', '42.9', '26'}),
    ('0-9 (2.1)', {0, 9, '2.1'}),
    ('90/60 120/80 0/001', {90, 60, 120, 80, '0.001'}),
    ('Range (0-9)   35-8 (26.8)', {0, 9, '35.8', '26.8'}),
    ('0/83    0/001    24/19    824/35    1', {'0.83', '0.001', '24.19', '824.35', 1}),
    ('0/05  90/60 mmHg 1/5', {'0.05', 90, 60, 1, 5}),
    ('12/05  05/2019  1/5', {12, 5, 2019, 1}),
])
def test_table_conventions_are_local_to_the_cells(row: str, expected: set) -> None:
    assert values(row) == {Fraction(v) for v in expected}


def test_direction_marks_in_a_statistical_row_preserve_offsets_and_neighboring_counts() -> None:
    row = '    '.join(f'\u202b\u202a{cell}\u202c\u202c' for cell in ('0/83', '0/001', '24/19', '824/35'))
    text = f'1/5 patients\n{row}\nBP 90/60'
    assert values(text) == {1, 5, Fraction('0.83'), Fraction('0.001'), Fraction('24.19'), Fraction('824.35'), 90, 60}
    assert [text[n.start:n.end] for n in figures(text) if n.value == Fraction('24.19')] == ['24/19']


@pytest.mark.parametrize('mark', ['\u200e', '\u200f', '\u2066', '\u2067', '\u2068', '\u2069'])
def test_direction_marks_between_table_cells(mark: str) -> None:
    row = (mark + ' ').join(['0/83', '0/001', '24/19', '824/35'])
    assert values(row) == {Fraction(n) for n in ('0.83', '0.001', '24.19', '824.35')}


@pytest.mark.parametrize('row, expected', [
    ('Cohort 3 2015', [3, 2015]),
    ('27 2011', [27, 2011]),
    ('27,2011', [27, 2011]),
    ('3 123 4567', [3123, 4567]),
    ('Placebo 45 120', [45, 120]),
    ('Control 45 120 187', [45, 120, 187]),
    ('Control 1 760 patients', [1760]),
    ('A total of 45 120 patients', [45120]),
    ('F[1,370]', [1, 370]),
    ('F(1,370)', [1, 370]),
    ('F(1, 370)', [1, 370]),
])
def test_whole_tokens_survive_column_and_argument_boundaries(row: str, expected: list[int]) -> None:
    assert [f.value for f in figures(row)] == expected


def test_df_column_precedes_the_test_statistic_and_probability() -> None:
    assert values('Organised  3.59     1,134   6.60   .011*   .05') == {
        Fraction('3.59'), 1, 134, Fraction('6.60'), Fraction('.011'), Fraction('.05')}
    assert values('A total of 1,134 participants') == {1134}


def test_a_final_mean_can_use_the_preceding_cell_but_not_a_different_row() -> None:
    cells = 'THA         4-7 (2-1)       4-2 (2-1)*        4-5 (2.3)*'
    assert values(cells) == {Fraction(v) for v in ('4.7', '2.1', '4.2', '4.5', '2.3')}
    assert values(cells + '\nChildren aged 5-9 (7.2) years') - values(cells) == {5, 9, Fraction('7.2')}


@pytest.mark.parametrize('row, expected', [
    ('Group A 23 145 (48%)', {23, 145, 48}),
    ('Placebo 45 120 0.32 (n)', {45, 120, Fraction('0.32')}),
    ('Table 2 150 patients', {2, 150}),
    ('In Table 2 150 patients', {2, 150}),
    ('Table 2 1 760 patients', {2, 1760}),
    ('Control 1 760 patients', {1760}),
    ('aged 5-9 (7.2) and 6-8 (7.1) years', {5, 9, 6, 8, Fraction('7.2'), Fraction('7.1')}),
    ('ages 5-9 (7.2) versus 6-8 (7.1)', {5, 9, 6, 8, Fraction('7.2'), Fraction('7.1')}),
])
def test_columns_and_prose_keep_their_numeric_boundaries(row: str, expected: set) -> None:
    assert values(row) == expected
