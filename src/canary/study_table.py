"""Studies behind the reviewed reports, bound to the passages that describe them."""
import json
import math
import re
from collections import Counter
from typing import TypedDict

SUBJECTS = ('participants', 'specimens', 'experiments', 'datasets', 'other')
MATCHES = ('confirmed', 'uncertain', 'disputed')
REPORT_KINDS = ('registration', 'protocol', 'interim', 'primary', 'follow_up', 'secondary_analysis', 'other')
SECONDARY_KINDS = ('secondary_analysis', 'other')
CHARACTERISTICS = ('design', 'setting', 'population', 'sample_size', 'follow_up', 'funding')
PRECISION_KINDS = ('confidence_interval', 'standard_deviation', 'standard_error', 'interquartile_range', 'range',
                   'not_reported', 'other')
FIELD_STATES = ('not_measured', 'measured_not_reported', 'unclear')
REGISTRY_NUMBERS = {
    'nct': r'NCT[0-9]{8}', 'isrctn': r'ISRCTN[0-9]{8}', 'euctr': r'[0-9]{4}-[0-9]{6}-[0-9]{2}',
    'ctis': r'[0-9]{4}-[0-9]{6}-[0-9]{2}-[0-9]{2}', 'actrn': r'ACTRN[0-9]{14}',
    'chictr': r'ChiCTR([0-9]{10}|-[A-Z]{3,4}-[0-9]{8})', 'drks': r'DRKS[0-9]{8}',
    'ctri': r'CTRI/(19|20)[0-9]{2}/(0[1-9]|1[0-2]|091)/[0-9]{6}', 'jrct': r'jRCT[0-9s][0-9]{9}',
    'umin': r'UMIN[0-9]{9}', 'pactr': r'PACTR[0-9]{15}', 'irct': r'IRCT(1[34]|20)[0-9]{6}[0-9]{1,8}N[0-9]{1,3}',
    'prospero': r'CRD[0-9]{11,12}'}
REGISTRIES = (*REGISTRY_NUMBERS, 'other')
SHARED_COUNTS = ('shared', 'size', 'other_size')
ANALYSIS_POPULATIONS = ('intention_to_treat', 'per_protocol', 'as_treated', 'other', 'not_reported', 'not_applicable')
STATED_POPULATIONS = tuple(p for p in ANALYSIS_POPULATIONS if p != 'not_reported')
STATE_WORDS = {'not_measured': 'not measured', 'measured_not_reported': 'measured but not reported', 'unclear': 'unclear'}
PRECISION_PARTS = ('level', 'low', 'high', 'number', 'text')
QUANTITY_PARTS = ('value', 'low', 'high')


def _rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _fields(study):
    characteristics = study.get('characteristics') if isinstance(study.get('characteristics'), dict) else {}
    for name in CHARACTERISTICS:
        yield name, characteristics.get(name)
    for group in _rows(study.get('groups')):
        yield 'group ' + str(group.get('id')), group.get('description')
        yield 'group ' + str(group.get('id')) + ' sample size', group.get('sample_size')
    for variable in _rows(study.get('planned_variables')):
        yield 'variable ' + str(variable.get('name')), variable.get('value')


def allocation_record(study):
    """The study's recorded allocation as Canary reads it, or None for a study recorded before it was asked: the value
    when it is one of the allocation values, else None, the basis when it is text, and the passage IDs that are text.
    A malformed allocation is kept with what can be read of it, so a reader never falls back to the design text."""
    from .coverage_protocol import ALLOCATIONS
    characteristics = study.get('characteristics') if isinstance(study, dict) and isinstance(study.get('characteristics'), dict) else {}
    if 'allocation' not in characteristics:
        return None
    found = characteristics['allocation'] if isinstance(characteristics['allocation'], dict) else {}
    passages = found.get('passage_ids')
    return {'value': found.get('value') if found.get('value') in ALLOCATIONS else None,
            'basis': found.get('basis') if isinstance(found.get('basis'), str) else None,
            'passage_ids': [pid for pid in passages if isinstance(pid, str)] if isinstance(passages, list) else []}


def _malformed_allocation(study):
    """Whether the study records an allocation that is not an allocation value with its basis and a list of passage IDs."""
    found = (study.get('characteristics') or {}).get('allocation') if isinstance(study.get('characteristics'), dict) else None
    read = allocation_record(study)
    return read is not None and (read['value'] is None or not isinstance(found, dict) or found.get('basis') != read['basis']
                                 or found.get('passage_ids') != read['passage_ids'])


def _cited(owner, name, ids, passages, allowed, outside='undeclared_study_report'):
    if not isinstance(owner, dict):
        owner = {'study_id': owner}
    if not ids:
        yield {'kind': 'lacks_study_passage', **owner, 'field': name}
    for pid in ids:
        passage = passages.get(pid)
        if passage is None:
            yield {'kind': 'missing_study_passage', **owner, 'field': name, 'passage_id': pid}
        elif allowed is not None and passage.get('reference_id') not in allowed:
            yield {'kind': outside, **owner, 'field': name,
                   'passage_id': pid, 'reference_id': passage.get('reference_id')}


def _key(value):
    return value if value is None or isinstance(value, (str, int)) else json.dumps(value, sort_keys=True, default=str)


def whole_count(value: object) -> int | None:
    """Read a whole JSON number as an integer, including a count written with a decimal point."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value if type(value) is int else None


def _population(entry):
    return _key(entry.get('analysis_population'))


def issues(studies, *, references, passages, reviews, plan):
    """Mechanical defects in the recorded studies; scientific judgments stay with the audit."""
    studies = _rows(studies)
    counts = Counter(study.get('id') for study in studies)
    found = [{'kind': 'duplicate_study_id', 'study_id': key} for key, count in counts.items() if count > 1]
    planned = [v for v in plan.get('other_variables', []) if isinstance(v, str)] if isinstance(plan, dict) else []
    members = {}
    report_kinds = {}
    outcome_labels = {}

    def shared_name(entry: dict) -> str:
        name = _key(entry.get('outcome'))
        return outcome_labels.setdefault(_outcome_name(name), name)

    for study in studies:
        identifier = study.get('id')
        reports = [r.get('reference_id') for r in _rows(study.get('reports'))]
        for reference in reports:
            members.setdefault(reference, set()).add(identifier)
            if reference not in references:
                found.append({'kind': 'missing_study_report', 'study_id': identifier, 'reference_id': reference})
        for report in _rows(study.get('reports')):
            found.extend(_cited(identifier, 'report ' + str(report.get('reference_id')), report.get('passage_ids', []),
                                passages, [report.get('reference_id')]))
            kind = report.get('kind')
            report_kinds.setdefault((report.get('reference_id'), identifier), set()).add(kind if isinstance(kind, str) else None)
        for entry in _rows(study.get('registrations')):
            place = {'study_id': identifier, 'registry': entry.get('registry'), 'number': entry.get('number')}
            found.extend(_cited(identifier, 'registration ' + str(entry.get('number')), entry.get('passage_ids', []),
                                passages, reports))
            if not registration_number_fits(entry.get('registry'), entry.get('number')):
                found.append({'kind': 'registration_number_format', **place})
            if entry.get('registry') == 'other' and not str(entry.get('registry_name') or '').strip():
                found.append({'kind': 'registry_not_named', **place})
        allocation = allocation_record(study)
        if allocation is not None:
            malformed = _malformed_allocation(study)
            if malformed:
                found.append({'kind': 'malformed_allocation', 'study_id': identifier})
            found.extend(issue for issue in _cited(identifier, 'allocation', allocation['passage_ids'], passages, reports)
                         if issue['kind'] != 'lacks_study_passage' or not (malformed or allocation['value'] == 'unclear'))
        for name, field in _fields(study):
            if isinstance(field, dict) and not field_state(field):
                found.extend(_cited(identifier, name, field.get('passage_ids', []), passages, reports))
            elif field_state(field) and field.get('passage_ids'):
                found.extend(issue for issue in _cited(identifier, name, field['passage_ids'], passages, reports)
                             if issue['kind'] != 'lacks_study_passage')
        groups = Counter(g.get('id') for g in _rows(study.get('groups')))
        found.extend({'kind': 'duplicate_study_group', 'study_id': identifier, 'group_id': key}
                     for key, count in groups.items() if count > 1)
        named = [v.get('name') for v in _rows(study.get('planned_variables'))]
        found.extend({'kind': 'duplicate_planned_variable', 'study_id': identifier, 'variable': key}
                     for key, count in Counter(named).items() if count > 1)
        links = Counter((link.get('study_id'), link.get('shares')) for link in _rows(study.get('shared_with')))
        found.extend({'kind': 'duplicate_shared_link', 'study_id': identifier, 'shared_study_id': shared, 'shares': shares}
                     for (shared, shares), count in links.items() if count > 1)
        found.extend({'kind': 'missing_planned_variable', 'study_id': identifier, 'variable': name}
                     for name in planned if name not in named)
        for link in _rows(study.get('shared_with')):
            shared = link.get('study_id')
            if shared == identifier or shared not in counts:
                found.append({'kind': 'unknown_shared_study', 'study_id': identifier, 'shared_study_id': shared})
            found.extend(_cited(identifier, 'shared with ' + str(shared), link.get('passage_ids', []), passages, None))
            place = {'study_id': identifier, 'shared_study_id': shared}
            outcomes = _rows(link.get('outcomes'))
            found.extend({'kind': 'duplicate_shared_outcome', **place, 'outcome': name, 'analysis_population': population}
                         for (name, population), count in
                         Counter((shared_name(o), _population(o)) for o in outcomes).items() if count > 1)
            for entry in outcomes:
                numbers = [entry.get(k) for k in SHARED_COUNTS]
                if any(n is not None for n in numbers):
                    population = _population(entry)
                    found.extend(_cited(identifier, f"shared with {shared} for {entry.get('outcome')}"
                                        + (f" ({population.replace('_', ' ')})" if isinstance(population, str) else ''),
                                        entry.get('passage_ids', []), passages, None))
                shared_count, *sizes = (whole_count(n) for n in numbers)
                if shared_count is not None and any(n is not None and shared_count > n for n in sizes):
                    found.append({'kind': 'shared_count_exceeds_size', **place, 'outcome': entry.get('outcome'),
                                  'analysis_population': _population(entry),
                                  **{k: entry.get(k) for k in SHARED_COUNTS}})
    counted, populations = {}, {}
    for study in studies:
        for link in _rows(study.get('shared_with')):
            for entry in _rows(link.get('outcomes')):
                pair = (study.get('id'), link.get('study_id'))
                key = (*sorted(pair, key=str), _key(link.get('shares')), shared_name(entry), _population(entry))
                sizes = (entry.get('size'), entry.get('other_size'))
                own = sizes if pair[0] == key[0] else sizes[::-1]
                counted.setdefault(key, set()).add((entry.get('shared'), *own))
                sides = populations.setdefault(key[:4], {})
                sides.setdefault(pair[0], set()).add(key[4])
    found.extend({'kind': 'shared_counts_disagree', 'study_ids': [first, second], 'shares': shares, 'outcome': outcome,
                  'analysis_population': population}
                 for (first, second, shares, outcome, population), seen in counted.items()
                 if len(seen) > 1 and (population is None or population in STATED_POPULATIONS))
    for (first, second, shares, outcome), sides in populations.items():
        values = {value for recorded in sides.values() for value in recorded}
        if len(sides) != 2 or values == {None}:
            continue
        place = {'study_ids': [first, second], 'shares': shares, 'outcome': outcome,
                 'analysis_populations': {side: sorted(recorded, key=str) for side, recorded in sides.items()}}
        if any(value not in STATED_POPULATIONS for value in values):
            found.append({'kind': 'shared_population_unstated', **place})
        elif len({frozenset(recorded) for recorded in sides.values()}) > 1:
            found.append({'kind': 'shared_populations_differ', **place})
    registered = {}
    for study in studies:
        for entry in _rows(study.get('registrations')):
            named = str(entry.get('registry_name') or '').strip().casefold() if entry.get('registry') == 'other' else ''
            key = (entry.get('registry'), named, entry.get('number'))
            registered.setdefault(key, []).append(study.get('id'))
    found.extend({'kind': 'registration_in_two_studies', 'registry': registry, 'number': number,
                  'study_ids': list(dict.fromkeys(owners))}
                 for (registry, _, number), owners in registered.items() if len(set(owners)) > 1)
    only_secondary = {key for key, kinds in report_kinds.items() if kinds <= set(SECONDARY_KINDS)}
    found.extend(_membership_issues(reviews, members, only_secondary))
    return found


def _membership_issues(reviews, members, only_secondary=frozenset()):
    """A review's own report must sit in the studies its review names. A study that records the review only as a secondary
    description of its trial, as `other` or `secondary_analysis`, may add to them."""
    for review in reviews:
        reference = review.get('work_id')
        declared = {s for s in review.get('related_study_ids', []) if isinstance(s, str)}
        recorded = {s for s in members.get(reference, set()) if isinstance(s, str)}
        if not recorded:
            yield {'kind': 'report_without_study', 'reference_id': reference, 'review_study_ids': sorted(declared)}
        elif declared - recorded or {s for s in recorded - declared if (reference, s) not in only_secondary}:
            yield {'kind': 'study_membership_mismatch', 'reference_id': reference,
                   'review_study_ids': sorted(declared), 'study_ids': sorted(recorded)}


def recorded_accounting_issues(studies, reviews):
    """Reconstruct only ledger scopes whose serialized message can be matched exactly."""
    counts = Counter(study.get('id') for study in _rows(studies))
    members = {}
    for study in _rows(studies):
        for report in _rows(study.get('reports')):
            members.setdefault(report.get('reference_id'), set()).add(study.get('id'))
    for key, count in counts.items():
        if count > 1:
            yield {'kind': 'duplicate_study_id', 'study_id': key}
    yield from _membership_issues(reviews, members)


UNIT_ALIASES = {'N/mm2': 'MPa', 'kN/mm2': 'GPa', 'N/m2': 'Pa', 'kN/m2': 'kPa', 'percent': '%'}
NO_VALUE = {'', 'none', 'null', 'n/a', 'na', 'not reported', 'unreported'}


def _unit(text):
    text = ''.join(str(text).split()).replace('²', '2').replace('^2', '2').replace('·', '')
    return UNIT_ALIASES.get(text, text)


def _text(field):
    return field.get('text') if isinstance(field, dict) else None


def field_state(field):
    """Why a field holds no value: not_measured, measured_not_reported or unclear; None for a value, or a null field."""
    return field.get('state') if isinstance(field, dict) and field.get('state') in FIELD_STATES else None


def registration_number_fits(registry, number):
    """Whether a number has its registry's format, such as NCT and eight digits; a registry Canary does not list
    has no format to check, so its number fits when it is written at all."""
    if not isinstance(number, str) or not number.strip():
        return False
    pattern = REGISTRY_NUMBERS.get(registry)
    return pattern is None or re.fullmatch(pattern, number) is not None


def report_identifiers(reference):
    """A report's DOI, OpenAlex work ID and PubMed ID from its reference metadata, each null when unknown."""
    from .retrieval import normalize_doi
    reference = reference if isinstance(reference, dict) else {}
    metadata = reference.get('paper_metadata') if isinstance(reference.get('paper_metadata'), dict) else {}
    attributes = metadata.get('attributes') if isinstance(metadata.get('attributes'), dict) else {}
    ids = attributes.get('ids') if isinstance(attributes.get('ids'), dict) else {}
    def last(value, pattern):
        found = re.search(r'(?:^|/)(' + pattern + r')/?$', value.strip()) if isinstance(value, str) else None
        return found.group(1) if found else None
    doi = normalize_doi(reference.get('doi') or attributes.get('doi') or ids.get('doi')) or None
    openalex = next((found for value in (reference.get('openalex_id'), metadata.get('provider_id'), ids.get('openalex'))
                     if (found := last(value, r'W[1-9][0-9]*'))), None)
    pmid = last(ids.get('pmid') or reference.get('pmid'), r'[1-9][0-9]*')
    return {'doi': doi, 'openalex': openalex, 'pmid': pmid}


def typed_precision(precision):
    """Whether a precision is typed by its kind; one saved before 0.24.0 is a single value as reported."""
    return isinstance(precision, dict) and 'kind' in precision


def _part_text(part):
    if not isinstance(part, dict):
        return None
    found = part.get('value') if 'value' in part else part.get('text')
    return found.strip() or None if isinstance(found, str) else None


def describe_precision(precision):
    """A precision in words, such as 95% CI 1.2 to 3.4, or None when nothing is recorded."""
    if field_state(precision):
        return 'precision ' + STATE_WORDS[field_state(precision)]
    if not typed_precision(precision):
        return _part_text(precision)
    part = {name: _part_text(precision.get(name)) for name in PRECISION_PARTS}
    bounds = f"{part['low'] or 'not recorded'} to {part['high'] or 'not recorded'}"
    level = part['level'] + '% ' if part['level'] else ''
    level_words = ' (level ' + STATE_WORDS[field_state(precision.get('level'))] + ')' if field_state(precision.get('level')) else ''
    words = {'confidence_interval': f"{level}CI{level_words} {bounds}",
             'not_reported': f"± {part['number'] or 'not recorded'} (kind not reported)",
             'interquartile_range': f'IQR {bounds}', 'range': f'range {bounds}',
             'standard_deviation': f"SD {part['number'] or 'not recorded'}",
             'standard_error': f"SE {part['number'] or 'not recorded'}"}.get(precision.get('kind'))
    if precision.get('kind') == 'other' or words is None:
        return part['text']
    return words if any(part.values()) else None


def _values(result):
    recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
    yield 'estimate', recorded.get('estimate')
    precision = recorded.get('precision')
    if typed_precision(precision):
        for part in PRECISION_PARTS:
            yield 'precision ' + part, precision.get(part)
    else:
        yield 'precision', precision
    for group in _rows(recorded.get('groups')):
        yield 'group ' + str(group.get('group_id')) + ' value', group.get('value')
        if 'events' in group:
            yield 'group ' + str(group.get('group_id')) + ' events', group.get('events')
        yield 'group ' + str(group.get('group_id')) + ' standard deviation', group.get('standard_deviation')
        yield 'group ' + str(group.get('group_id')) + ' denominator', group.get('denominator')
    timing = recorded.get('timing')
    if isinstance(timing, dict):
        yield 'timing value', timing.get('value')
    for index, quantity in enumerate(_rows(recorded.get('quantities'))):
        for part in QUANTITY_PARTS:
            yield f'quantity {index + 1} {quantity.get("kind")} {part}', quantity.get(part)


def _result_fields(result):
    recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
    for name in ('qualitative', 'time_point', 'effect_measure'):
        yield name, recorded.get(name)
    for name, value in _values(result):
        if not isinstance(value, dict):
            continue
        calculation = value.get('calculation') if isinstance(value.get('calculation'), dict) else {}
        if field_state(value):
            if value.get('passage_ids'):
                yield name, value
        elif value.get('origin') != 'calculated' or value.get('passage_ids'):
            yield name, value
        for item in _rows(calculation.get('inputs')):
            yield name + ' input ' + str(item.get('name')), item


def number_of(field):
    """A value's text as an exact number, reading thousands separators, or None when it is no plain number."""
    from fractions import Fraction
    text = field.get('text') if isinstance(field, dict) and not field_state(field) else None
    if not isinstance(text, str) or not re.fullmatch(r'-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?', text.strip()):
        return None
    return Fraction(text.strip().replace(',', ''))


def _count_issues(owner, recorded, unit=None):
    """A group's events and total, a range's ends, a sample size and a time point's start that cannot be as recorded, a
    binary group's proportion its own events and total cannot give, and a quantity row, typed time point part or new
    number in a shape the protocol does not record."""
    from fractions import Fraction

    from .envelope_text import _recorded_amount, decimal, proportion_disagrees
    binary = recorded.get('outcome_kind') == 'binary' or unit == '%'
    for group in _rows(recorded.get('groups')):
        texts = [group.get(name).get('text') if isinstance(group.get(name), dict) and not field_state(group.get(name))
                 and isinstance(group[name].get('text'), str) else None for name in ('events', 'denominator', 'value')]
        events_text, total_text, share_text = (decimal(text.strip()) if text else None for text in texts)
        if binary and proportion_disagrees(events_text, total_text, share_text, unit):
            yield {'kind': 'proportion_disagrees_with_counts', **owner, 'group_id': group.get('group_id'),
                   'events': texts[0], 'total': texts[1], 'proportion': texts[2]}
        events, total = number_of(group.get('events')), number_of(group.get('denominator'))
        place = {**owner, 'group_id': group.get('group_id')}
        if 'outcome_kind' in recorded and total is not None and (total < 0 or total.denominator != 1):
            yield {'kind': 'total_not_a_count', **place, 'total': group['denominator'].get('text')}
        if events is not None and (events < 0 or events.denominator != 1):
            yield {'kind': 'events_not_a_count', **place, 'events': group['events'].get('text')}
        if events is not None and total is not None and events > total:
            yield {'kind': 'events_exceed_total', **place, 'events': group['events'].get('text'),
                   'total': group['denominator'].get('text')}
    for index, quantity in enumerate(_rows(recorded.get('quantities'))):
        place = {**owner, 'quantity': index + 1, 'quantity_kind': quantity.get('kind')}
        low, high, value = (Fraction(amount) if isinstance(quantity.get(part), dict) and (
            amount := _recorded_amount({'value': quantity[part].get('text')})) is not None else None
                            for part in ('low', 'high', 'value'))
        if low is not None and high is not None and low > high:
            yield {'kind': 'quantity_range_reversed', **place}
        if quantity.get('kind') == 'sample_size' and value is not None and (value < 0 or value.denominator != 1):
            yield {'kind': 'sample_size_not_a_count', **place, 'value': quantity['value'].get('text')}
        if quantity.get('kind') == 'sample_size' and (quantity.get('low') is not None or quantity.get('high') is not None):
            yield {'kind': 'sample_size_range', **place}
    for name, shape in (('timing', dict), ('quantities', list)):
        if recorded.get(name) is not None and not isinstance(recorded[name], shape):
            yield {'kind': 'result_field_malformed', **owner, 'field': f'outcome_result/{name}'}
    from .coverage_protocol import (
        GROUP_ROLES,
        OUTCOME_KINDS,
        QUANTITY_KINDS,
        TIME_ORIGINS,
        TIME_UNITS,
    )
    labels = [('outcome_kind', recorded.get('outcome_kind'), OUTCOME_KINDS)]
    labels += [(f'groups/{g.get("group_id")}/role', g.get('role'), GROUP_ROLES) for g in _rows(recorded.get('groups'))]
    labels += [(f'quantities/{index + 1}/{name}', q.get(name), None) for index, q in enumerate(_rows(recorded.get('quantities')))
               for name in ('unit', 'subject', 'statistic')]
    labels += [(f'quantities/{index + 1}/analysis_population', q.get('analysis_population'), ANALYSIS_POPULATIONS)
               for index, q in enumerate(_rows(recorded.get('quantities')))]
    for field, found, allowed in labels:
        if found is not None and (not isinstance(found, str) if allowed is None else found not in allowed):
            yield {'kind': 'result_field_malformed', **owner, 'field': f'outcome_result/{field}'}
    rows = recorded.get('quantities') if isinstance(recorded.get('quantities'), list) else []
    for index, quantity in enumerate(rows):
        if not isinstance(quantity, dict) or quantity.get('kind') not in QUANTITY_KINDS:
            yield {'kind': 'quantity_malformed', **owner, 'quantity': index + 1}
    typed = 'outcome_kind' in recorded
    numbers = [(f'groups/{g.get("group_id")}/{name}', g.get(name)) for g in _rows(recorded.get('groups'))
               for name in ('events', 'value', 'denominator', 'standard_deviation')
               if name == 'events' or typed and (name != 'standard_deviation' or recorded.get('outcome_kind') == 'continuous')]
    numbers += [(f'quantities/{index + 1}/{part}', q.get(part)) for index, q in enumerate(rows) if isinstance(q, dict)
                for part in ('value', 'low', 'high')]
    timing = recorded.get('timing')
    if isinstance(timing, dict):
        numbers.append(('timing/value', timing.get('value')))
        malformed = [name for name, allowed in (('unit', TIME_UNITS), ('from', TIME_ORIGINS))
                     if timing.get(name) is not None and timing.get(name) not in allowed]
        malformed += ['from_other'] if timing.get('from_other') is not None and not isinstance(timing['from_other'], str) else []
        if malformed:
            yield {'kind': 'timing_malformed', **owner, 'fields': malformed}
    for field, found in numbers:
        if found is not None and not isinstance(found, dict):
            yield {'kind': 'result_field_malformed', **owner, 'field': f'outcome_result/{field}'}
        elif isinstance(found, dict) and not field_state(found) and (
                _recorded_amount({'value': found.get('text')}) is None if field.startswith('quantities/')
                else number_of(found) is None):
            yield {'kind': 'value_not_a_number', **owner, 'field': f'outcome_result/{field}',
                   'text': found.get('text') if isinstance(found.get('text'), str) else repr(found.get('text'))}
    if isinstance(timing, dict) and timing.get('from') == 'other' and not (
            isinstance(timing.get('from_other'), str) and timing['from_other'].strip()):
        yield {'kind': 'timing_start_unnamed', **owner}


def calculation_check(value):
    """Re-run a calculated value's formula; other calculations stay pending verification."""
    if not isinstance(value, dict) or value.get('origin') != 'calculated':
        return None
    from .conversions import Unsupported, evaluate, places, reproduces
    calculation = value.get('calculation')
    if not isinstance(calculation, dict):
        return {'status': 'pending', 'computed': None, 'reason': 'No formula or inputs were recorded.'}
    inputs = {}
    for item in _rows(calculation.get('inputs')):
        if item.get('name') in inputs:
            return {'status': 'pending', 'computed': None,
                    'reason': f"Input {item.get('name')} is recorded more than once."}
        try:
            inputs[item.get('name')] = float(item.get('value'))
            if not math.isfinite(inputs[item.get('name')]):
                raise ValueError(item.get('value'))
        except (TypeError, ValueError, OverflowError):
            return {'status': 'pending', 'computed': None,
                    'reason': f"Input {item.get('name')} is not a plain number: {item.get('value')}"}
    try:
        computed = evaluate(calculation.get('formula'), inputs)
    except Unsupported as error:
        return {'status': 'pending', 'computed': None, 'reason': str(error)}
    if places(value.get('text', '')) is None:
        return {'status': 'pending', 'computed': computed,
                'reason': f"The recorded value is not a plain number: {value.get('text')}"}
    if reproduces(value.get('text', ''), computed):
        return {'status': 'reproduced', 'computed': computed, 'reason': None}
    return {'status': 'not_reproduced', 'computed': computed, 'reason': None}


def _outcome_name(text):
    return ' '.join(str(text).split()).casefold()


def resolve_outcomes(results, versions):
    """Link an outcome named in words to its id in the latest protocol version."""
    latest = versions[-1] if versions else {}
    named = {}
    for outcome in _rows(latest.get('outcomes')):
        named.setdefault(_outcome_name(outcome.get('name', '')), []).append(outcome)
    resolved = []
    for result in _rows(results):
        if isinstance(result.get('outcome'), str):
            matches = named.get(_outcome_name(result['outcome']), [])
            result = dict(result, outcome={'id': matches[0].get('id') if len(matches) == 1 else None,
                                           'protocol_version': latest.get('sha256'), 'name': result['outcome']})
        resolved.append(result)
    return resolved


def result_issues(results, studies, *, versions, passages):
    """Link each study result to its study and to the protocol outcome version it reports.

    versions is None when the protocol cannot be read; outcome versions are then left unchecked.
    """
    found = []
    studies = {study.get('id'): study for study in _rows(studies)}
    recorded_versions = _rows(versions)
    numbers = {version.get('sha256'): version.get('number') for version in recorded_versions}
    outcomes = {version.get('sha256'): {o.get('id'): o for o in _rows(version.get('outcomes'))}
                for version in recorded_versions}
    latest = recorded_versions[-1] if recorded_versions else None
    for result in _rows(results):
        owner = {'study_result_id': result.get('id'), 'study_id': result.get('study_id')}
        declared = result.get('reference_ids', [])
        study = studies.get(result.get('study_id'))
        if study is None:
            found.append({'kind': 'unknown_result_study', **owner})
        else:
            reports = {r.get('reference_id') for r in _rows(study.get('reports'))}
            outside = [r for r in declared if r not in reports]
            if outside:
                found.append({'kind': 'result_outside_study', **owner, 'reference_ids': outside})
        recorded = result.get('outcome_result')
        outcome = result.get('outcome')
        if isinstance(outcome, dict):
            if not isinstance(recorded, dict):
                found.append({'kind': 'missing_outcome_result', **owner, 'outcome_id': outcome.get('id')})
            if versions is not None:
                cited = outcome.get('protocol_version')
                definition = outcomes.get(cited, {}).get(outcome.get('id'))
                if cited is None and 'name' in outcome:
                    found.append({'kind': 'unknown_protocol_outcome', **owner, 'outcome_id': None,
                                  'outcome_name': outcome['name'], 'protocol_version': None})
                elif cited not in outcomes:
                    found.append({'kind': 'unknown_protocol_version', **owner, 'protocol_version': cited})
                elif definition is None:
                    found.append({'kind': 'unknown_protocol_outcome', **owner, 'outcome_id': outcome.get('id'),
                                  **({'outcome_name': outcome['name']} if 'name' in outcome else {})})
                if cited in outcomes and cited != latest.get('sha256'):
                    found.append({'kind': 'superseded_protocol_version', **owner, 'protocol_version': cited,
                                  'version_number': numbers[cited], 'latest_version_number': latest.get('number')})
                if isinstance(recorded, dict) and definition is not None:
                    units = (result.get('fields') or {}).get('units')
                    value = units.get('text') if isinstance(units, dict) else None
                    if value is not None and value.strip().casefold() in NO_VALUE:
                        value = None
                    if definition.get('unit') is not None and (value is None or _unit(value) != _unit(definition['unit'])):
                        found.append({'kind': 'outcome_definition_mismatch', **owner, 'field': 'unit',
                                      'protocol_value': definition['unit'], 'recorded_value': value})
                    agreement = recorded.get('protocol_agreement') if isinstance(recorded.get('protocol_agreement'), dict) else {}
                    for name in ('time_point', 'effect_measure'):
                        if definition.get(name) is not None and agreement.get(name) == 'differs':
                            found.append({'kind': 'outcome_departs_from_protocol', **owner, 'field': name,
                                          'protocol_value': definition[name], 'recorded_value': _text(recorded.get(name)),
                                          'explanation': agreement.get('explanation')})
        if isinstance(recorded, dict):
            favours = recorded.get('larger_value_favours')
            if isinstance(favours, dict):
                found.extend(_cited(owner, 'larger value favours', favours.get('passage_ids', []), passages,
                                    declared, 'undeclared_result_reference'))
            if study is not None:
                groups = {g.get('id') for g in _rows(study.get('groups'))}
                named = [g.get('group_id') for g in _rows(recorded.get('groups'))]
                if isinstance(favours, dict) and favours.get('group_id') is not None:
                    named.append(favours.get('group_id'))
                found.extend({'kind': 'unknown_result_group', **owner, 'group_id': g}
                             for g in dict.fromkeys(named) if g not in groups)
        for name, field in _result_fields(result):
            if isinstance(field, dict):
                found.extend(_cited(owner, name, field.get('passage_ids', []), passages, declared,
                                    'undeclared_result_reference'))
        if isinstance(recorded, dict):
            found.extend(_availability_issues(owner, result, recorded, passages))
            units = (result.get('fields') or {}).get('units') if isinstance(result.get('fields'), dict) else None
            unit = units.get('text') if isinstance(units, dict) and isinstance(units.get('text'), str) else None
            found.extend(_count_issues(owner, recorded, unit))
        precision = recorded.get('precision') if isinstance(recorded, dict) else None
        if typed_precision(precision) and precision.get('kind') == 'other' and not _part_text(precision.get('text')):
            found.append({'kind': 'other_precision_without_text', **owner})
        if typed_precision(precision) and precision.get('kind') == 'confidence_interval' and precision.get('level') is None:
            found.append({'kind': 'confidence_level_missing', **owner})
        for name, value in _values(result):
            check = calculation_check(value)
            if check is not None and value.get('calculation') is None:
                found.append({'kind': 'calculation_missing', **owner, 'field': name})
            elif check is not None and check['status'] == 'not_reproduced':
                found.append({'kind': 'calculation_not_reproduced', **owner, 'field': name,
                              'recorded_value': value.get('text'), 'computed_value': check['computed']})
    if versions is not None and latest is not None:
        cited = {(r.get('study_id'), (r.get('outcome') or {}).get('id')) for r in _rows(results) if isinstance(r.get('outcome'), dict)}
        found.extend({'kind': 'missing_planned_outcome', 'study_id': identifier, 'outcome_id': o.get('id'),
                      'outcome': o.get('name')}
                     for identifier in studies for o in _rows(latest.get('outcomes')) if (identifier, o.get('id')) not in cited)
    return found


def _availability_issues(owner, result, recorded, passages):
    availability = recorded.get('availability') if isinstance(recorded.get('availability'), dict) else {}
    status = availability.get('status')
    values = [v for _, v in _values(result) if isinstance(v, dict) and str(v.get('text') or '').strip()]
    words = isinstance(recorded.get('qualitative'), dict) and str(recorded['qualitative'].get('text') or '').strip()
    if status == 'reported' and not values and not words:
        yield {'kind': 'reported_result_without_value', **owner}
    elif status in ('not_measured', 'measured_not_reported', 'unclear') and values:
        yield {'kind': 'unavailable_result_with_value', **owner, 'status': status}
    ids = availability.get('passage_ids', [])
    if status in ('not_measured', 'measured_not_reported') and not ids:
        yield {'kind': 'missing_availability_evidence', **owner, 'status': status}
    elif ids:
        yield from _cited(owner, 'availability', ids, passages, result.get('reference_ids', []), 'undeclared_result_reference')


def value_passage_ids(field):
    """The passages a value was read from, including those of its calculation inputs."""
    if not isinstance(field, dict):
        return []
    calculation = field.get('calculation') if isinstance(field.get('calculation'), dict) else {}
    return list(dict.fromkeys([*field.get('passage_ids', []),
                               *(pid for item in _rows(calculation.get('inputs')) for pid in item.get('passage_ids', []))]))


def value_documents(field, owners, references):
    """The copy of each report a single value was read from."""
    return document_versions([owners[pid] for pid in value_passage_ids(field) if pid in owners], references)


def export_state(field):
    """A field's state as the export names it: the state, its basis and the passages that show it."""
    return {'state': field['state'], 'basis': field.get('basis'), 'paragraph_ids': list(field.get('passage_ids', []))}


def export_result(result, owners=None, references=None):
    """Name outcome passage links the way exported result fields do."""
    recorded = result.get('outcome_result')
    if not isinstance(recorded, dict):
        return {}
    def bound(field):
        if not isinstance(field, dict):
            return None
        if field_state(field):
            return export_state(field)
        exported = {'value': field.get('text'), 'paragraph_ids': list(field.get('passage_ids', []))}
        if owners is not None and references is not None:
            exported['document_versions'] = value_documents(field, owners, references)
        if 'origin' in field:
            calculation = field.get('calculation')
            exported.update(origin=field.get('origin'), calculation_check=calculation_check(field), calculation=dict(
                calculation, inputs=[dict(i, paragraph_ids=list(i.get('passage_ids', []))) for i in _rows(calculation.get('inputs'))])
                if isinstance(calculation, dict) else None)
        return exported
    favours = recorded.get('larger_value_favours')
    availability = recorded.get('availability')
    precision = recorded.get('precision')
    return {'outcome_result': dict(recorded, **{name: bound(recorded.get(name)) for name in
                                                ('qualitative', 'time_point', 'effect_measure', 'estimate')},
                                   precision=dict(kind=precision['kind'], **{part: bound(precision.get(part)) for part in PRECISION_PARTS})
                                   if typed_precision(precision) else bound(precision),
                                   availability=dict(availability, paragraph_ids=list(availability.get('passage_ids', [])))
                                   if isinstance(availability, dict) else None,
                                   groups=[dict(g, value=bound(g.get('value')), denominator=bound(g.get('denominator')),
                                                **({'standard_deviation': bound(g.get('standard_deviation'))}
                                                   if 'standard_deviation' in g else {}),
                                                **({'events': bound(g.get('events'))} if 'events' in g else {}))
                                           for g in _rows(recorded.get('groups'))],
                                   **({'timing': dict(recorded['timing'], value=bound(recorded['timing'].get('value')))
                                       if isinstance(recorded.get('timing'), dict) else None} if 'timing' in recorded else {}),
                                   **({'quantities': [dict(q, **{part: bound(q.get(part)) for part in QUANTITY_PARTS})
                                                      for q in _rows(recorded.get('quantities'))]}
                                      if 'quantities' in recorded else {}),
                                   larger_value_favours=dict(favours, paragraph_ids=list(favours.get('passage_ids', [])))
                                   if isinstance(favours, dict) else None)}


def result_passage_ids(results):
    """Every passage a study result's outcome fields, availability and favoured group cite."""
    for result in _rows(results):
        for _, field in _result_fields(result):
            if isinstance(field, dict):
                yield from field.get('passage_ids', [])
        recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
        for linked in (recorded.get('larger_value_favours'), recorded.get('availability')):
            if isinstance(linked, dict):
                yield from linked.get('passage_ids', [])


def passage_ids(studies):
    """Every passage the recorded studies cite for their reports, registrations, shared subjects, characteristics and
    allocation."""
    for study in _rows(studies):
        for report in _rows(study.get('reports')):
            yield from report.get('passage_ids', [])
        for entry in _rows(study.get('registrations')):
            yield from entry.get('passage_ids', [])
        for link in _rows(study.get('shared_with')):
            yield from link.get('passage_ids', [])
            for entry in _rows(link.get('outcomes')):
                yield from entry.get('passage_ids', [])
        for _, field in _fields(study):
            if isinstance(field, dict):
                yield from field.get('passage_ids', [])
        yield from (allocation_record(study) or {}).get('passage_ids') or []


def summary(studies):
    """Count studies and reports; a subject total stays unknown unless each subject is counted once."""
    studies = _rows(studies)
    kinds = {study.get('id'): study.get('subject') for study in studies}
    repeated = {key for key, count in Counter(study.get('id') for study in studies).items() if count > 1}
    linked = {}
    for study in studies:
        for link in _rows(study.get('shared_with')):
            if link.get('study_id') != study.get('id'):
                pair = tuple(sorted((study.get('id'), link.get('study_id')), key=str))
                linked.setdefault(pair, set()).add(str(link.get('shares')))
    subjects = []
    for subject in dict.fromkeys(study.get('subject') for study in studies):
        members = [study for study in studies if study.get('subject') == subject]
        reasons = [f"Study {study.get('id')} has no single total of {subject or 'subjects'}" + (f": {size}" if size else ".")
                   for study in members if type(study.get('subject_count')) is not int
                   for size in [_text((study.get('characteristics') or {}).get('sample_size'))]]
        reasons.extend(f"Study {key} is recorded more than once." for key in sorted(repeated, key=str)
                       if kinds.get(key) == subject)
        reasons.extend(f"Studies {a} and {b} share {' and '.join(sorted(shared))}, so their counts of {subject} may overlap."
                       for (a, b), shared in sorted(linked.items(), key=str)
                       if kinds.get(a) == subject and kinds.get(b) == subject)
        subjects.append({'subject': subject, 'studies': len(members), 'reasons': reasons,
                         'total': None if reasons else sum(study['subject_count'] for study in members)})
    reports = {r.get('reference_id') for study in studies for r in _rows(study.get('reports'))}
    return {'studies': len(studies), 'reports': len(reports), 'subjects': subjects}


class StudyCount(TypedDict):
    count: int | None
    included_reports: int
    reasons: list[str]
    uncertain: list[str]


def distinct(memberships, included) -> StudyCount:
    """Count the distinct studies behind the included reports, or give the reasons the count is unknown.

    memberships maps each study ID to its (report ID, match status) pairs. An uncertain match still counts, and is
    listed so the count is not read as settled."""
    homes = {}
    for study, reports in memberships.items():
        for reference, status in reports:
            homes.setdefault(reference, []).append((study, status))
    reasons = []
    for reference in sorted(included, key=str):
        places = homes.get(reference, [])
        if not places:
            reasons.append(f"Report {reference} is not linked to a study.")
        elif len({study for study, _ in places}) > 1:
            reasons.append(f"Report {reference} is linked to more than one study: {', '.join(sorted({str(s) for s, _ in places}))}.")
        reasons.extend(f"The match of report {reference} to study {study} is disputed and has no recorded resolution."
                       for study, status in places if status == 'disputed')
        reasons.extend(f"The match of report {reference} to study {study} has no recognized status."
                       for study, status in places if status not in MATCHES)
    counted = {study for reference in included for study, _ in homes.get(reference, [])}
    uncertain = [f"The match of report {reference} to study {study} is uncertain."
                 for reference in sorted(included, key=str) for study, status in homes.get(reference, []) if status == 'uncertain']
    return {'count': None if reasons else len(counted), 'included_reports': len(included), 'reasons': reasons,
            'uncertain': uncertain}


def document_versions(reference_ids, references):
    """The copy of each report the values were read from."""
    versions = []
    for identifier in dict.fromkeys(reference_ids):
        reference = references.get(identifier) or {}
        versions.append({'reference_id': identifier, 'text_sha256': reference.get('text_sha256'),
                         'body_sha256': reference.get('body_sha256')})
    return versions


def message(issue):
    """A study table issue as one line of the mechanical audit."""
    detail = ', '.join(f"{key.replace('_', ' ')} {value}" for key, value in issue.items() if key != 'kind')
    return 'Study table: ' + issue['kind'].replace('_', ' ') + (' (' + detail + ')' if detail else '')


def export(studies, references=None):
    """Name passage links the way exported study results do."""
    def bound(field):
        if field_state(field):
            return export_state(field)
        return {'value': field.get('text'), 'paragraph_ids': list(field.get('passage_ids', []))} if isinstance(field, dict) else None
    exported = []
    for study in _rows(studies):
        characteristics = study.get('characteristics') if isinstance(study.get('characteristics'), dict) else {}
        allocation = allocation_record(study)
        allocated = {'allocation': {'value': None if _malformed_allocation(study) else allocation['value'],
                                    'basis': allocation['basis'], 'paragraph_ids': allocation['passage_ids']}} \
            if allocation is not None else {}
        exported.append(dict(study, characteristics={**{name: bound(characteristics.get(name)) for name in CHARACTERISTICS},
                                                     **allocated},
                             registrations=[dict(r, paragraph_ids=list(r.get('passage_ids', [])),
                                                 number_fits=registration_number_fits(r.get('registry'), r.get('number')))
                                            for r in _rows(study.get('registrations'))],
                             groups=[dict(g, description=bound(g.get('description')), sample_size=bound(g.get('sample_size')))
                                     for g in _rows(study.get('groups'))],
                             planned_variables=[dict(v, value=bound(v.get('value'))) for v in _rows(study.get('planned_variables'))]))
        if references is not None:
            exported[-1]['document_versions'] = document_versions(
                [r.get('reference_id') for r in _rows(study.get('reports'))], references)
            exported[-1]['reports'] = [dict(r, identifiers=report_identifiers(references.get(r.get('reference_id'))))
                                       for r in _rows(study.get('reports'))]
    return exported
