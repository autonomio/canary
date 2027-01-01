"""Numeric evidence must survive changes in layout and equivalent arithmetic."""

import pytest
from test_cited_figures import calculated, missing

from canary.figure_reader import grouped_counts


@pytest.mark.parametrize('separator', [' ', '  ', '\t'])
@pytest.mark.parametrize('first', [True, False])
@pytest.mark.parametrize('suffix', ['', ' (57%)'])
def test_grouped_partitions(separator: str, first: bool, suffix: str) -> None:
    """Every group must be intact and the total must account for all the groups."""
    parts = ['1 001', '2 002', '10 000']
    parts.insert(0 if first else len(parts), '13 003')
    row = 'People ' + separator.join(parts) + suffix
    assert grouped_counts(row) == {1001, 2002, 10000, 13003}
    assert missing('Total 13003.', row) == []
    for broken in ('1 002', '1  001', '1\t001', '1.001', '1001', '1 001 42'):
        assert not grouped_counts(row.replace('1 001', broken))


def test_only_the_outer_total_can_confirm_an_alternative_reading() -> None:
    """Grouped alternatives supplement literal columns without supporting arithmetic."""
    assert not grouped_counts('People 1 234 2 345')
    assert not grouped_counts('People 1 234 3 579 2 345')
    row = 'People 1 234 2 345 3 579'
    result = calculated([{'name': key, 'value': value, 'passage_ids': ['P1']}
                         for key, value in [('a', '2345'), ('b', '1234')]])
    result['outcome_result']['estimate'].update(text='1111', passage_ids=[])
    assert missing('Read 234, 345, 3579 and 1111.', row, results=['S1'], study_results=[result]) == ['1111']
