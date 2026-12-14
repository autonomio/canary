"""Cheap claim checks: structural failures and explicitly nonsemantic review cues."""
from collections import defaultdict
import re

from . import envelope_text
from .research_spec import digest

CONTEXT = re.compile(r'\b(?:that same|that study|the same cohort|the reviewed evidence|this corpus)\b', re.I)


def check(payload):
    results = {r['id']: r for r in payload.get('study_results', [])}
    records, repeated = [], defaultdict(set)
    for claim in payload.get('claims', []):
        linked = [results[r] for r in claim.get('study_result_ids', []) if r in results]
        if claim.get('kind') == 'reported_finding' and not linked:
            records.append({'kind': 'missing_study_result', 'claim_ids': [claim['id']], 'blocking': True,
                'message': 'Empirical reported finding has no linked typed study result.'})
        matches = sorted({m.group(0) for m in CONTEXT.finditer(claim.get('text', ''))})
        if matches:
            records.append({'kind': 'context_wording', 'claim_ids': [claim['id']], 'blocking': False,
                'message': 'Review possible unresolved references: ' + ', '.join(matches) + '. This cue alone does not establish a defect.'})
        for result in linked:
            fields = {k: v.get('text') if isinstance(v, dict) else None for k, v in result.get('fields', {}).items()}
            if not fields.get('value') or not result.get('reference_ids'):
                continue
            key = digest({'references': sorted(result['reference_ids']), 'fields': fields,
                'result_type': result.get('result_type'), 'version_or_cohort_note': result.get('version_or_cohort_note')})
            repeated[key].add(claim['id'])
    for claim in payload.get('claims', []):
        own = set(claim.get('study_result_ids', []))
        for result in payload.get('study_results', []):
            if result.get('id') in own:
                continue
            written = numbers_written(claim.get('text', ''), result, alone=not own)
            if written:
                records.append({'kind': 'unlinked_result_numbers', 'claim_ids': [claim['id']], 'blocking': False,
                    'study_result_id': result.get('id'), 'numbers': written,
                    'message': f"The statement writes {', '.join(written)}, as study result {result.get('id')} records them, "
                               'but does not link that result. Link it if the claim states its numbers.'})
    for ids in repeated.values():
        if len(ids) > 1:
            records.append({'kind': 'possible_duplicate', 'claim_ids': sorted(ids), 'blocking': False,
                'message': 'Claims cite the same reference and typed value/context fields. Review whether they express distinct propositions; code does not merge them.'})
    return records


def _text(field):
    found = field.get('text') if isinstance(field, dict) and 'state' not in field else None
    return found.strip() if isinstance(found, str) and found.strip() else None


def _written(statement, number, after=''):
    """Whether the statement writes `number` as a whole number, followed by `after`."""
    return number is not None and re.search(rf'(?<![0-9.,]){re.escape(number)}{after}(?![0-9]|[.,][0-9])', statement) is not None


UNITS = {'day': r'\s*-?\s*days?', 'week': r'\s*-?\s*weeks?', 'month': r'\s*-?\s*months?', 'year': r'\s*-?\s*years?'}


def _unit(unit):
    """The pattern of `unit` written after a number: a time unit singular or plural, or any other unit as recorded, not
    the start of a rate such as mg/kg; None for a unit that is not text."""
    word = unit.strip() if isinstance(unit, str) else ''
    if not word:
        return None
    return (UNITS.get(word.lower().rstrip('s')) or rf'\s*{re.escape(word.rstrip("s"))}s?(?![A-Za-z])') + r'(?!\s*/)'


COUNT = r'(?<![0-9.,])(\d{1,3}(?:,\d{3})+|\d+)(?![0-9]|[.,][0-9])'
SHARE = r'(?<![0-9.,])(\d+(?:\.\d+)?)\s*%'


def _count(text, number):
    """Whether written count `text`, thousands separators read, is `number`."""
    return envelope_text._fraction(text.replace(',', '')) == envelope_text._fraction(number)


def _pair(statement, events, total):
    """Whether the statement writes `events` over `total`, as 27/35, 27 of 35 or 27 out of 35."""
    return any(_count(m.group(1), events) and _count(m.group(2), total)
               for m in re.finditer(COUNT + r'\s*(?:/|of|out of)\s*' + COUNT, statement))


def _near(statement, share, total, unit):
    """The percentage the statement writes for proportion `share`, rounded as written, with `total` within one clause and
    sixty characters of it, before or after, or None."""
    for written in re.finditer(SHARE, statement):
        if not envelope_text._same_share(written.group(1), share, unit):
            continue
        start, end = written.start(), written.end()
        stops = [m.start() for m in re.finditer(r';|\.(?![0-9])', statement)]
        clause_start = max([s + 1 for s in stops if s < start] + [start - 60, 0])
        clause_end = min([s for s in stops if s >= end] + [end + 60, len(statement)])
        around = [m for m in re.finditer(COUNT, statement) if clause_start <= m.start() and m.end() <= clause_end
                  and not (start <= m.start() < end)]
        if any(_count(m.group(1), total) for m in around):
            return written.group(1)
    return None


def numbers_written(statement, result, *, alone):
    """The numbers of `result` that `statement` writes in a form that ties them to it: a group's events over its total,
    or its proportion as a percentage together with its total; and, for a claim that links no result at all, the
    result's time point or a dose, duration, age or sample size with its unit."""
    recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
    found = []
    units = (result.get('fields') or {}).get('units') if isinstance(result.get('fields'), dict) else None
    unit = units.get('value', units.get('text')) if isinstance(units, dict) else None
    unit = unit.strip() if isinstance(unit, str) else None
    for group in recorded.get('groups') if isinstance(recorded.get('groups'), list) else []:
        if not isinstance(group, dict):
            continue
        events, total, share = _text(group.get('events')), _text(group.get('denominator')), _text(group.get('value'))
        if events and total and _pair(statement, events, total):
            found.append(f'{events}/{total}')
        elif share and total and (form := _near(statement, share, total, unit)):
            found.append(f'{form}% of {total}')
    if alone:
        timing = recorded.get('timing') if isinstance(recorded.get('timing'), dict) else {}
        rows = [(timing.get('value'), timing.get('unit'))]
        for quantity in recorded.get('quantities') if isinstance(recorded.get('quantities'), list) else []:
            if isinstance(quantity, dict):
                rows += [(quantity.get(part), quantity.get('unit')) for part in ('value', 'low', 'high')]
        for field, unit in rows:
            number, pattern = _text(field), _unit(unit)
            written = f'{number} {str(unit).strip()}' if number and pattern else None
            if written and _written(statement, number, pattern) and written not in found:
                found.append(written)
    return found
