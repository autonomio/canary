"""Claim envelopes in Resolvent contribution protocol 1.6, built from what Canary recorded for each claim."""
from fractions import Fraction
import json
import re
from collections.abc import Iterator
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import envelope_text, study_table
from .envelope_text import DECIMAL_LENGTH, POWER, power_value
from .coverage_protocol import ALLOCATIONS, RANDOMISED_ARMS, SCOPE_LISTS, SCOPE_TEXTS, TIME_UNITS
from .coverage_protocol import TIME_ORIGINS as PROTOCOL_ORIGINS
from .synthesize import _CITE_RE, _NUM_RE

if TYPE_CHECKING:
    from jsonschema import Draft202012Validator

Record = dict[str, Any]
DECIMAL = re.compile(r'-?(0|[1-9][0-9]*)(\.[0-9]+)?')
STATES = {'measured_not_reported': ('unreported', None), 'unclear': ('unknown', None),
          'not_measured': ('not_applicable', 'Not measured by the study.')}
UNCERTAINTY_KINDS = ('confidence_interval', 'standard_deviation', 'standard_error', 'interquartile_range')
SUBJECT = re.compile(r'envelope:(?P<claim>[^/\s]+)')
SUBJECT_SCHEMA_PATTERN = r'^envelope:[^/\s]+$'


@lru_cache(maxsize=1)
def resolvent_schema() -> Record:
    """The envelope and study record definitions of Resolvent contribution protocol 1.6."""
    return json.loads(files('canary').joinpath('resolvent_envelope_1_6.json').read_text(encoding='utf-8'))


@lru_cache(maxsize=4)
def _validator(name: str) -> 'Draft202012Validator':
    from jsonschema import Draft202012Validator
    return Draft202012Validator(definition(name))


def definition(name: str) -> Record:
    """One 1.6 definition, self-contained, for validating a single envelope or study record."""
    found = resolvent_schema()
    return {'$schema': found['$schema'], '$defs': found['$defs'], '$ref': '#/$defs/' + name}


def schema() -> Record:
    """What a person records for a claim under envelope:CLAIM: its asserted scope, its assertion, or both, each
    replacing what the research model recorded. A person's asserted scope may leave out its quantities and time point,
    which then stay as the model recorded them."""
    from .coverage_protocol import ASSERTED_NUMBERS, _asserted_scope_schema, _assertion_schema
    scope = dict(_asserted_scope_schema()['anyOf'][0])
    scope['required'] = [name for name in scope['required'] if name not in ASSERTED_NUMBERS]
    return {'type': 'object', 'minProperties': 1, 'additionalProperties': False,
            'properties': {'asserted_scope': scope, 'assertion': _assertion_schema()['anyOf'][0]}}


def validate(decision: Record) -> None:
    """Raise ValueError when a person's record of a claim's asserted scope or assertion cannot be recorded."""
    import jsonschema
    subject = str(decision.get('subject_id') or decision.get('subject') or '')
    if not SUBJECT.fullmatch(subject):
        raise ValueError('An envelope decision names its claim as envelope:CLAIM')
    found = decision.get('envelope')
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema()).iter_errors(found))
    if error is not None:
        raise ValueError('Invalid envelope decision at ' + error.json_path + ': ' + error.message[:160])


def unstated(state: str, note: str | None = None) -> Record:
    return {'state': state, **({'note': note} if note else {})}


def _rows(value: Any) -> list[Record]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _recorded_text(value: Any) -> str | None:
    """A recorded value as text: a string as written, or a number recorded as a JSON number as its plain decimal."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return envelope_text._text(value)
    return _text(value)


class Values:
    """How one run's fields without a value read: `null_applies` when the run records states, so null means the field
    does not apply; otherwise null means nothing was recorded and the field is left out."""

    def __init__(self, null_applies: bool) -> None:
        self.null_applies = null_applies

    def text(self, field: Any) -> Any:
        """A bound field as text or its unstated state; None when the envelope leaves it out."""
        if isinstance(field, dict) and field.get('state') in STATES:
            state, note = STATES[field['state']]
            return unstated(state, note)
        found = _recorded_text(field.get('value')) if isinstance(field, dict) else None
        if found:
            return found
        if field is None and self.null_applies:
            return unstated('not_applicable', 'Recorded as not applying.')
        return None


def number(field: Any, values: Values, issues: list[Record], where: str) -> Any:
    """A bound value as a 1.6 number of exact decimal text, or its unstated state. A value read from a source keeps
    the text it was recorded with; a calculated one has no written places, so its trailing zeros are dropped, as in 3
    for 72 hours over 24 recorded as 3.0000000000."""
    found = values.text(field)
    if isinstance(found, str):
        if DECIMAL.fullmatch(found) and len(found) <= DECIMAL_LENGTH:
            if isinstance(field, dict) and field.get('origin') == 'calculated' and '.' in found:
                found = found.rstrip('0').rstrip('.')
                found = '0' if found == '-0' else found
            return {'decimal': found}
        issues.append({'kind': 'value_not_decimal', 'where': where, 'text': found})
        return unstated('unknown', f'Recorded as "{found}", which is not a plain decimal.')
    return found if found is not None else unstated('unknown', 'Not recorded.')


def _described(found: Any) -> str:
    """A value as words for a note: text as written, a state with its note, or a typed time point as value, unit and
    start."""
    if isinstance(found, str):
        return found
    if not isinstance(found, dict):
        return json.dumps(found, sort_keys=True)
    if 'state' in found:
        return f"{found['state']} ({found['note'].rstrip('.')})" if found.get('note') else found['state']
    if 'value' in found and 'from' in found:
        start = found['from'] if isinstance(found['from'], str) else found['from'].get('other') or _described(found['from'])
        return ' '.join(_described(part.get('decimal', part) if isinstance(part, dict) and 'decimal' in part else part)
                        for part in (found['value'], found['unit'])) + f" from {str(start).replace('_', ' ')}"
    return json.dumps(found, sort_keys=True)


def _merge(found: list[Any], field: str) -> Any:
    """One value from several study results: their shared value, or the differing values named in a note."""
    known = [f for f in found if f is not None]
    if not known:
        return None
    distinct = list(dict.fromkeys(json.dumps(f, sort_keys=True) for f in known))
    if len(distinct) == 1:
        return known[0]
    texts = [_described(f) for f in known]
    return unstated('unknown', f'The study results record different values for {field}: ' + '; '.join(
        dict.fromkeys(texts)) + '.')


def _merge_lists(found: list[Any], field: str) -> Any:
    """The values several study results record for a list field: their union when every result that records the field
    names values; otherwise their shared state, or each differing value and state named in a note."""
    items = [f for f in found if isinstance(f, str)]
    if items and len(items) == len([f for f in found if f is not None]):
        return list(dict.fromkeys(items))
    return _merge(found, field)


def observed_scope(results: list[Record], studies: dict[str, Record], values: Values,
                   shared: frozenset = frozenset()) -> tuple[Record, list[str]]:
    """Where the evidence was gathered, from the claim's study results and their studies, with notes on sources. A study
    ID recorded more than once names no one study, so its population is unknown."""
    notes = []
    populations = []
    for result in results:
        if result.get('study_id') in shared:
            populations.append(unstated('unknown', f"Study {result['study_id']} is recorded more than once."))
            notes.append(f"Population for {result['id']} is unknown: its study ID {result['study_id']} is recorded more than once.")
            continue
        study = studies.get(result.get('study_id')) or {}
        characteristics = study.get('characteristics') if isinstance(study.get('characteristics'), dict) else {}
        found = values.text(characteristics['population']) if 'population' in characteristics else None
        if found is not None:
            populations.append(found)
            notes.append(f"Population for {result['id']} is study {study['id']}'s population.")
        else:
            populations.append(values.text((result.get('fields') or {}).get('setup')))
            notes.append(f"Population for {result['id']} is the result's system, as the study records no population.")
    fields = [result.get('fields') or {} for result in results]
    outcomes = [result.get('outcome_result') or {} for result in results]
    scope = {'population': _merge(populations, 'population'),
             'interventions': _merge_lists([values.text(f.get('intervention')) for f in fields], 'interventions'),
             'comparators': _merge_lists([values.text(f.get('comparator')) for f in fields], 'comparators'),
             'setting': _merge([values.text(((studies.get(r.get('study_id')) or {}).get('characteristics') or {}).get('setting'))
                                if studies.get(r.get('study_id')) else None for r in results], 'setting'),
             'conditions': _merge_lists([values.text(f.get('conditions')) for f in fields], 'conditions'),
             'time': _merge([values.text(o.get('time_point')) for o in outcomes], 'time')}
    for name in SCOPE_LISTS:
        if isinstance(scope[name], str):
            scope[name] = [scope[name]]
    return {k: v for k, v in scope.items() if v is not None}, notes


def asserted_numbers(claim: Record, person: Record, disputed: Record) -> Record:
    """The quantities and time point a claim records it asserts: a person's where every standing decision on the
    claim gives the same, a decision that leaves one out counting as the research model's; a field people record
    differently is left unrecorded."""
    from .coverage_protocol import ASSERTED_NUMBERS
    model = claim.get('asserted_scope') if isinstance(claim.get('asserted_scope'), dict) else {}
    found = {name: model.get(name) for name in ASSERTED_NUMBERS}
    scopes = [value for _, value in disputed.get('asserted_scope') or []]
    if not scopes and isinstance(person.get('asserted_scope'), dict):
        scopes = [person['asserted_scope']]
    for name in ASSERTED_NUMBERS:
        given = [json.dumps(s.get(name) if name in s else found[name], sort_keys=True) for s in scopes
                 if isinstance(s, dict)]
        if given and len(set(given)) > 1:
            found[name] = None
        elif given:
            found[name] = json.loads(given[0])
    return found


def person_numbers(person: Record, disputed: Record) -> set[str]:
    """The asserted numbers people decided: those every standing decision on the claim records, the same in each. A
    field a decision leaves out stays the research model's, even where the decisions differ on another field."""
    from .coverage_protocol import ASSERTED_NUMBERS
    scopes = [value for _, value in disputed.get('asserted_scope') or []]
    if not scopes and isinstance(person.get('asserted_scope'), dict):
        scopes = [person['asserted_scope']]
    if not scopes or not all(isinstance(s, dict) for s in scopes):
        return set()
    return {name for name in ASSERTED_NUMBERS if all(name in s for s in scopes)
            and len({json.dumps(s[name], sort_keys=True) for s in scopes}) == 1}


def asserted_scope(recorded: Any) -> Record | None:
    """The scope a claim asserts, as recorded; a field the statement does not name is left out."""
    if not isinstance(recorded, dict):
        return None
    scope = {}
    for name in SCOPE_TEXTS:
        if _text(recorded.get(name)):
            scope[name] = recorded[name].strip()
    for name in SCOPE_LISTS:
        items = [i.strip() for i in recorded.get(name) or [] if _text(i)]
        if items:
            scope[name] = list(dict.fromkeys(items))
    return scope


def _outcome_key(link: Record) -> tuple[str, str | None] | None:
    identifier, version = link.get('id'), link.get('protocol_version')
    if isinstance(identifier, str) and identifier and (version is None or isinstance(version, str)):
        return identifier, version
    return None


TIME_ORIGINS = ('randomization', 'start_of_treatment', 'end_of_treatment')


def typed_time_point(timing: Any, values: Values, issues: list[Record] | None, result_id: Any) -> Record | None:
    """A result's recorded time point as a 1.6 typed time point, or None when the result records it in words only. A
    unit, start or named start in a shape the protocol does not record is listed, and the time point is left to its
    words."""
    if not isinstance(timing, dict) or not isinstance(timing.get('value'), dict):
        return None
    malformed = [name for name, allowed in (('unit', TIME_UNITS), ('from', PROTOCOL_ORIGINS))
                 if timing.get(name) is not None and timing.get(name) not in allowed]
    if timing.get('from_other') is not None and not isinstance(timing.get('from_other'), str):
        malformed.append('from_other')
    if malformed:
        if issues is not None:
            issues.append({'kind': 'timing_malformed', 'study_result_id': result_id, 'fields': malformed})
        return None
    written = timing['value'].get('value')
    field = dict(timing['value'], value=written.replace(',', '')) if isinstance(written, str) and \
        re.fullmatch(r'\s*\d{1,3}(?:,\d{3})+(?:\.\d+)?\s*', written) else timing['value']
    found = number(field, values, issues if issues is not None else [], f'{result_id}/outcome_result/timing/value')
    if 'state' in found:
        return None
    unit = timing.get('unit')
    start = timing.get('from')
    other = _text(timing.get('from_other'))
    return {'value': found,
            'unit': unit if unit in ('day', 'week', 'month', 'year') else unstated('unknown', 'No unit was recorded.'),
            'from': start if start in TIME_ORIGINS else {'other': other} if start == 'other' and other
            else unstated('unreported', 'The study does not say what the time point is counted from.')
            if start == 'not_reported' else unstated('unknown', 'The start the time point is counted from is not recorded.')}


def outcome(results: list[Record], protocol: list[Record], synthesis: Record | None, values: Values,
            shared_outcomes: dict[str, Record], issues: list[Record] | None = None) -> Record:
    """What was measured: the planned outcome from the protocol, with the results' metric, unit and time point. Each
    result's unit is the one it reports; the protocol's unit stands in only when the result reports none, and a result
    reporting another unit is listed."""
    defined = {key: o for o in _rows(protocol) if (key := _outcome_key(o))}
    names, metrics, units, times = [], [], [], []
    for result in results:
        link = result.get('outcome')
        if not isinstance(link, dict):
            link = {}
        planned = defined.get(key, {}) if (key := _outcome_key(link)) else {}
        recorded = result.get('outcome_result') or {}
        fields = result.get('fields') or {}
        names.append(_text(planned.get('name')) or _text(link.get('name')) or values.text(fields.get('outcome')))
        metrics.append(values.text(recorded.get('effect_measure')) if 'effect_measure' in recorded
                       else _text(planned.get('effect_measure')))
        reported, protocol_unit = values.text(fields.get('units')), _text(planned.get('unit'))
        units.append(protocol_unit if 'units' not in fields and protocol_unit else reported)
        if isinstance(reported, str) and protocol_unit and reported.strip().casefold() != protocol_unit.strip().casefold() \
                and issues is not None:
            issues.append({'kind': 'unit_differs_from_protocol', 'study_result_id': result.get('id'),
                           'reported': reported, 'protocol': protocol_unit})
        typed = typed_time_point(recorded.get('timing'), values, issues, result.get('id'))
        times.append(typed if typed is not None else values.text(recorded.get('time_point')) if 'time_point' in recorded
                     else _text(planned.get('time_point')))
    if synthesis is not None:
        names = [_text(synthesis.get('outcome'))] if _text(synthesis.get('outcome')) else names
        metrics = [_text(synthesis.get('effect_measure'))] if _text(synthesis.get('effect_measure')) else metrics
    names = [shared_outcomes.get(study_table._outcome_name(name), {}).get('name', name)
             if isinstance(name, str) else name for name in names]
    found = {'name': _merge(names, 'the outcome'), 'metric': _merge(metrics, 'the effect measure'),
             'unit': _merge(units, 'the unit'), 'time_point': _merge(times, 'the time point'),
             'comparison': _text((synthesis or {}).get('comparison'))}
    return {k: v for k, v in found.items() if v is not None}


def _outcome_texts(result: Record, values: Values) -> list[str]:
    """The words a study result records for its outcome: the outcome it links, and its outcome and units fields."""
    link = result.get('outcome') if isinstance(result.get('outcome'), dict) else {}
    fields = result.get('fields') if isinstance(result.get('fields'), dict) else {}
    found = [_text(link.get('name')), values.text(fields.get('outcome')), values.text(fields.get('units'))]
    return [text for text in found if isinstance(text, str)]


def uncertainty(precision: Any, values: Values, issues: list[Record]) -> Any:
    """A result's precision as 1.6 statistical uncertainty, typed as reported."""
    if precision is None:
        return unstated('not_applicable', 'Recorded as not applying.') if values.null_applies else None
    if not isinstance(precision, dict):
        return None
    if precision.get('state') in STATES:
        return values.text(precision)
    kind = precision.get('kind')
    if kind is None:
        text = values.text(precision)
        return unstated('unknown', f'Recorded before precision was typed, as "{text}".') if isinstance(text, str) else None
    if kind not in UNCERTAINTY_KINDS:
        detail = {'range': 'The study reports a range.', 'not_reported': 'The study gives a ± value without naming the kind of precision.',
                  'other': 'The study describes precision in its own words.'}.get(kind, 'The study reports a different kind of precision.')
        return unstated('unknown', detail + ' Canary keeps this precision in the study result and omits it from the envelope.')
    part = lambda name: number(precision.get(name), values, issues, 'precision/' + name)
    if kind == 'confidence_interval':
        level = part('level')
        return {'kind': kind, 'level': level.get('decimal', level), 'low': part('low'), 'high': part('high')}
    if kind == 'interquartile_range':
        return {'kind': kind, 'low': part('low'), 'high': part('high')}
    return {'kind': kind, 'number': part('number')}


def recorded_assertion(claim: Record) -> Record:
    found = claim.get('assertion')
    return found if isinstance(found, dict) else {}


def _value_type(recorded: Record, result: Record | None) -> str | None:
    if recorded.get('value_type'):
        return recorded['value_type']
    found = (result or {}).get('outcome_result') or {}
    if isinstance(found.get('estimate'), dict) and 'value' in found['estimate']:
        return 'quantitative'
    if isinstance(found.get('qualitative'), dict) and 'value' in found['qualitative']:
        return 'qualitative'
    return None


def result_value(kind: str | None, recorded: Record, result: Record, values: Values, issues: list[Record]) -> Any:
    """The assertion's value from one study result, for the value type the claim records."""
    found = result.get('outcome_result') or {}
    fields = result.get('fields') or {}
    estimate = found['estimate'] if 'estimate' in found else fields.get('value')
    if kind == 'quantitative':
        return {'type': kind, 'number': number(estimate, values, issues, 'estimate')}
    if kind == 'distributional':
        statistic = values.text(found.get('effect_measure'))
        return {'type': kind, 'statistic': statistic if statistic is not None else unstated('unknown', 'No effect measure recorded.'),
                'centre': number(estimate, values, issues, 'estimate')}
    if kind == 'interval':
        precision = found.get('precision') if isinstance(found.get('precision'), dict) else {}
        if precision.get('kind') != 'range':
            issues.append({'kind': 'value_type_not_in_result', 'value_type': kind, 'study_result_id': result['id']})
            note = unstated('unknown', 'The study result records no range for this value.')
            return {'type': kind, 'low': note, 'high': note}
        return {'type': kind, 'low': number(precision.get('low'), values, issues, 'precision/low'),
                'high': number(precision.get('high'), values, issues, 'precision/high')}
    if kind == 'qualitative':
        text = values.text(found.get('qualitative')) if 'qualitative' in found else values.text(fields.get('value'))
        return {'type': kind, 'text': text if text is not None else unstated('unknown', 'No result in words recorded.')}
    return recorded_only(kind, recorded, issues)


def recorded_only(kind: str | None, recorded: Record, issues: list[Record]) -> Any:
    """A directional or boolean value, which only the claim's own record can give."""
    if kind == 'directional':
        direction = recorded.get('direction')
        return {'type': kind, 'direction': direction or unstated('unknown', 'No direction was recorded for this claim.')}
    if kind == 'boolean':
        present = recorded.get('present')
        return {'type': kind, 'present': present if isinstance(present, (bool, dict)) else unstated('unknown', 'Not recorded.')}
    if kind is None:
        return unstated('unknown', 'No value type was recorded for this claim.')
    issues.append({'kind': 'value_type_not_in_result', 'value_type': kind})
    return unstated('unknown', f'The claim records a {kind} value that its study results do not give.')


PRECISION_NUMBERS = ('low', 'high', 'number', 'text')
GROUP_NUMBERS = ('value', 'events', 'denominator', 'standard_deviation', 'standard_error', 'size')
RECORDED_NUMBER = re.compile(r'(?<![0-9.,])[-\u2212]?[0-9]+(?:\.[0-9]+)?(?![0-9]|\.[0-9])')


def _written_numbers(node: Any) -> set[str]:
    """Each number in a recorded value, a plain decimal or words alike, as signed decimal text."""
    if isinstance(node, dict):
        node = node.get('value')
    if not isinstance(node, str):
        return set()
    return {found for m in RECORDED_NUMBER.finditer(node) if (found := envelope_text.signed_decimal(m.group())) is not None}


def outcome_numbers(result: Record) -> set[str]:
    """The numbers a study result records as its outcome's result: its estimate, its interval, each group's value,
    events, total, spread and size, and its value and reported uncertainty fields. Numbers that describe who was studied
    or what was given, such as ages, doses and years, are left out."""
    found = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
    fields = result.get('fields') if isinstance(result.get('fields'), dict) else {}
    numbers = _written_numbers(found.get('estimate')) | _written_numbers(fields.get('value')) \
        | _written_numbers(fields.get('reported_uncertainty'))
    precision = found.get('precision') if isinstance(found.get('precision'), dict) else {}
    numbers |= {n for key in PRECISION_NUMBERS for n in _written_numbers(precision.get(key))}
    for group in found.get('groups') or []:
        if isinstance(group, dict):
            numbers |= {n for key in GROUP_NUMBERS for n in _written_numbers(group.get(key))}
    return numbers


_NUMBER, _DASH = envelope_text.NUMBER, envelope_text.DASH
_SPAN = rf'({_NUMBER})(?:\s*(?:[{_DASH}]|to)\s*({_NUMBER}))?'
INCIDENTAL = (
    re.compile(rf'(?<![0-9.,]){_SPAN}[\s-]*(?:mg|g|µg|μg|mcg|ml|mL|IU|CFU)\b'),
    re.compile(rf'\b(?:aged|ages?|(?:mean|median|average)\s+age)(?:\s+(?:was|were|of|is))?\s*[:=]?\s*'
               rf'(?:(?:from|between)\s+)?({_NUMBER})'
               rf'(?:\s*(?:[{_DASH}]|to|and)\s*({_NUMBER}))?', re.IGNORECASE),
    re.compile(rf'(?<![0-9.,]){_SPAN}[\s-]*(?:years?|months?|weeks?)[\s-]+(?:old|of\s+age)\b', re.IGNORECASE),
    re.compile(rf'(?<![0-9.,])({_NUMBER})\s*%\s*(?:CI\b|confidence|credible)', re.IGNORECASE),
    re.compile(rf'\bp\s*(?:[<>=≤≥]|&lt;|&gt;)+\s*({_NUMBER}|\.[0-9]+)', re.IGNORECASE),
)
RANGE_AFTER = re.compile(rf'\s*(?:[{_DASH}]|to)\s*[0-9.]')
RANGE_BEFORE = re.compile(rf'[0-9]\s*(?:[{_DASH}]|to)\s*$')


def incidental_places(statement: str) -> set[tuple[int, int]]:
    """The places a statement writes a number that is not an outcome's result: each dose and age the quantity reader
    takes, a dose written alone, as a range or joined to its unit, as in "0.15–0.30 mg/kg" or "a 0.15-mg dose", an age
    after "aged", "age", "age was" or "mean age", or before "years old" or "-year-old", a confidence level, as in "95% CI",
    and a p-value, as in "p < 0.05"."""
    places = {(n['span']['start'], n['span']['end']) for row in envelope_text.quantities(statement, spans=True)
              if row['kind'] in ('dose', 'age') for n in (row.get('value'), row.get('low'), row.get('high'))
              if isinstance(n, dict) and isinstance(n.get('span'), dict)}
    return places | {m.span(i) for pattern in INCIDENTAL for m in pattern.finditer(statement)
                     for i in range(1, (pattern.groups or 0) + 1) if m.group(i) is not None}


def _in_range(statement: str, start: int, end: int) -> bool:
    return bool(RANGE_AFTER.match(statement, end) or RANGE_BEFORE.search(statement[max(0, start - 12):start]))


def stated_result(statement: str, mine: list[Record]) -> Record | None:
    """Of a claim's several own study results, the one whose outcome numbers the statement writes at the most places,
    with their signs, when it writes more places of that result's numbers than of any other's; None when it writes none
    or ties. A result competes only when the statement writes two or more places of its numbers, so one number that
    happens to equal a result's, such as a p-value threshold, a lone interval bound or an age, never picks it. When the
    statement writes some result's estimate on its own, outside a range, only such results compete, so an interval
    bound never outweighs the estimate written. A place counts once however many of a result's numbers it writes, as
    1.20 writes both 1.2 and 1.20, and a place that writes a dose, an age, a confidence level or a p-value never
    counts."""
    incidental = incidental_places(statement)
    counts, explicit = [], []
    for result in mine:
        places = {place for found in outcome_numbers(result) for place in written_places(statement, found)
                  if not any(a < place[1] and place[0] < b for a, b in incidental)}
        count = len(places) if len(places) > 1 else 0
        counts.append(count)
        estimate = _written_numbers((result.get('outcome_result') or {}).get('estimate')
                                    if isinstance(result.get('outcome_result'), dict) else None)
        explicit.append(count > 0 and any(place in places and not _in_range(statement, *place)
                                          for found in estimate for place in written_places(statement, found)))
    if any(explicit):
        counts = [count if alone else 0 for count, alone in zip(counts, explicit)]
    best = max(counts, default=0)
    return mine[counts.index(best)] if best and counts.count(best) == 1 else None


def imported_result(synthesis: Record | None, results: dict[Any, Record]) -> Record | None:
    """The one study result an imported synthesis without statistics reads its published estimate from, or None."""
    if not isinstance(synthesis, dict) or isinstance(synthesis.get('statistics'), dict) \
            or (synthesis.get('method') or {}).get('kind') != 'imported':
        return None
    ids = synthesis.get('study_result_ids') or []
    return results.get(ids[0]) if len(ids) == 1 and isinstance(ids[0], str) else None


def synthesis_value(kind: str | None, recorded: Record, synthesis: Record, issues: list[Record],
                    corrected: list[Record] | None = None) -> tuple[Any, Any]:
    """The assertion's value and uncertainty from a synthesis, for the value type the claim records: a pooled estimate,
    interval or distribution only from its primary analysis when Canary reproduced it and no study result it used has
    since been corrected; a directional or boolean value from the claim's own record; a qualitative one in the synthesis's
    words."""
    statistics = synthesis.get('statistics') if isinstance(synthesis.get('statistics'), dict) else None
    words = _text((synthesis.get('explanation') or {}).get('direction')) or _text((synthesis.get('method') or {}).get('description'))
    if kind in ('directional', 'boolean'):
        return recorded_only(kind, recorded, issues), None
    if kind == 'qualitative' or (kind is None and statistics is None):
        return {'type': 'qualitative', 'text': words or unstated('unknown', 'The synthesis records no result in words.')}, None
    if statistics is None:
        issues.append({'kind': 'value_type_not_in_result', 'value_type': kind, 'synthesis_id': synthesis.get('id')})
        return unstated('unknown', f'The claim records a {kind} value and the synthesis records no statistics.'), None
    if corrected:
        issues.append({'kind': 'synthesis_uses_corrected_value', 'synthesis_id': synthesis.get('id'),
                       'study_result_ids': [i.get('study_result_id') for i in corrected], 'edition': corrected[0].get('edition')})
        return unstated('unknown', 'A study result this synthesis used has been corrected since it was pooled, so no '
                                   'pooled value is sent.'), None
    analyses = _rows(statistics.get('analyses'))
    checks = synthesis.get('reproduction') if isinstance(synthesis.get('reproduction'), list) else []
    primary = [(a, checks[i] if i < len(checks) else {}) for i, a in enumerate(analyses) if a.get('primary') is True]
    if len(primary) != 1:
        issues.append({'kind': 'no_primary_analysis', 'synthesis_id': synthesis.get('id'), 'primary': len(primary)})
        return unstated('unknown', 'The synthesis has no single primary analysis.'), None
    analysis, check = primary[0]
    if check.get('status') != 'reproduced':
        issues.append({'kind': 'pooled_estimate_not_reproduced', 'synthesis_id': synthesis.get('id'),
                       'model': analysis.get('model'), 'status': check.get('status')})
        return unstated('unknown', 'Canary did not reproduce the primary analysis, so no pooled estimate is sent.'), None
    decimal = lambda text: {'decimal': text} if isinstance(text, str) and DECIMAL.fullmatch(text) else \
        unstated('unknown', 'Not recorded as a plain decimal.')
    interval = {'kind': 'confidence_interval', 'level': unstated('unreported', 'The analysis records no interval level.'),
                'low': decimal(analysis.get('lower')), 'high': decimal(analysis.get('upper'))}
    if kind == 'interval':
        return {'type': 'interval', 'low': interval['low'], 'high': interval['high']}, None
    if kind == 'distributional':
        measure = _text(synthesis.get('effect_measure'))
        return {'type': 'distributional', 'statistic': measure or unstated('unknown', 'No effect measure recorded.'),
                'centre': decimal(analysis.get('estimate'))}, interval
    return {'type': 'quantitative', 'number': decimal(analysis.get('estimate'))}, interval


def fits(name: str, key: str) -> bool:
    """Whether a key matches the 1.6 pattern for its kind, such as doi_key."""
    pattern = resolvent_schema()['$defs'][name]
    return isinstance(key, str) and len(key) <= pattern['maxLength'] and re.match(pattern['pattern'], key) is not None


def registration_keys(study: Record) -> list[str]:
    """A study's registrations as 1.6 keys, such as nct:NCT01234567; only numbers that fit their registry."""
    from .study_table import registration_number_fits
    keys = []
    for entry in _rows(study.get('registrations')):
        registry, found = entry.get('registry'), _text(entry.get('number'))
        if registry != 'other' and found and registration_number_fits(registry, found) \
                and fits('registration_key', f'{registry}:{found}'):
            keys.append(f'{registry}:{found}')
    return list(dict.fromkeys(keys))


def _report_keys(report: Record) -> Record:
    ids = report.get('identifiers') if isinstance(report.get('identifiers'), dict) else {}
    return {name: f'{name}:{ids[name]}' for name in ('doi', 'openalex', 'pmid')
            if _text(ids.get(name)) and fits(name + '_key', f'{name}:{ids[name]}')}


def study_key(study: Record) -> str | None:
    """The identifier a study already has: its registration number, else its main report's DOI, else its OpenAlex or
    PubMed ID."""
    registrations = registration_keys(study)
    if registrations:
        return registrations[0]
    main = next((r for r in _rows(study.get('reports')) if r.get('kind') == 'primary'), None)
    keys = _report_keys(main) if main else {}
    return next((keys[name] for name in ('doi', 'openalex', 'pmid') if name in keys), None)


def _analysis_population(entry: Record) -> str | Record:
    population = entry.get('analysis_population')
    if population in ('intention_to_treat', 'per_protocol'):
        return population
    if population == 'as_treated':
        return {'other': 'as treated'}
    if population == 'other':
        return unstated('unknown', 'Canary recorded the population as “other” without its name.')
    if population == 'not_applicable':
        return unstated('not_applicable')
    if population == 'not_reported':
        return unstated('unreported')
    return unstated('unknown', 'The study names no specific analysis population.')


def _shared_outcomes(protocol: list[Record], results: list[Record]) -> tuple[dict[str, Record], dict[str, set[str]]]:
    """Match the protocol's spelling and use a time only if every recorded follow-up agrees. Each result's time point is
    the one its claims' outcome takes, its typed time point when it records one and else its words, and these must
    agree; the protocol's time point and the results' words must agree too, so a result in words beside one typed, or
    a protocol naming another time, leaves the shared time point unknown."""
    defined = {key: o for o in _rows(protocol) if (key := _outcome_key(o))}
    names: dict[str, str] = {}
    words: dict[str, set[str]] = {}
    points: dict[str, dict[str, Any]] = {}
    incomplete: set[str] = set()
    by_study: dict[str, set[str]] = {}

    def label(name: str | None, study: Any = None) -> str | None:
        if not name:
            return None
        key = study_table._outcome_name(name)
        names.setdefault(key, name)
        if isinstance(study, str):
            by_study.setdefault(study, set()).add(key)
        return key

    for planned in _rows(protocol):
        if (key := label(_text(planned.get('name')))) and (time := _text(planned.get('time_point'))):
            words.setdefault(key, set()).add(time)
    for result in results:
        link = result.get('outcome')
        if not isinstance(link, dict):
            continue
        planned = defined.get(key, {}) if (key := _outcome_key(link)) else {}
        key = label(_text(planned.get('name')) or _text(link.get('name')), result.get('study_id'))
        if key is None:
            continue
        recorded = result.get('outcome_result') if isinstance(result.get('outcome_result'), dict) else {}
        point = recorded.get('time_point')
        written = _text(point.get('value')) if isinstance(point, dict) else None
        typed = typed_time_point(recorded.get('timing'), Values(False), None, result.get('id'))
        if written:
            words.setdefault(key, set()).add(written)
        found = typed or written
        if found:
            points.setdefault(key, {})[json.dumps(found, sort_keys=True)] = found
        else:
            incomplete.add(key)
    outcomes: dict[str, Record] = {}
    for key, name in names.items():
        said, found = words.get(key, set()), list(points.get(key, {}).values())
        if key not in incomplete and len(said) <= 1 and len(found) == 1:
            time = found[0]
        elif key not in points and key not in incomplete and len(said) == 1:
            time = next(iter(said))
        else:
            time = unstated('unknown', 'No single time point for the shared outcome.')
        outcomes[key] = {'name': name, 'time_point': time}
    return outcomes, by_study


def study_record(study: Record, keys: dict[str, str], values: Values, outcomes_by_name: dict[str, Record]) -> Record:
    """A study as a 1.6 study record: its key, every identifier it has, its design and what it shares."""
    main = next((r for r in _rows(study.get('reports')) if r.get('kind') == 'primary'), None)
    reports = [dict(main=r is main, **_report_keys(r), source_ids=[r['reference_id']]) if _text(r.get('reference_id'))
               else dict(main=r is main, **_report_keys(r)) for r in _rows(study.get('reports')) if _report_keys(r)]
    if reports and not any(r['main'] for r in reports):
        reports = []
    characteristics = study.get('characteristics') if isinstance(study.get('characteristics'), dict) else {}
    size = values.text(characteristics.get('sample_size'))
    design = {'type': values.text(characteristics.get('design')), 'population': values.text(characteristics.get('population')),
              'sample_size': int(size) if isinstance(size, str) and size.isdigit() else
              (size if isinstance(size, dict) else None),
              'funding': values.text(characteristics.get('funding'))}
    record: Record = {'id': keys[study['id']], 'identifiers': {'registrations': registration_keys(study), 'reports': reports},
              'design': {k: v for k, v in design.items() if v is not None}}
    sharing = []
    for link in _rows(study.get('shared_with')):
        other = keys.get(link.get('study_id'))
        outcomes = [{'outcome': outcomes_by_name.get(study_table._outcome_name(o['outcome']), {
                         'name': o['outcome'], 'time_point': unstated('unknown', 'No single time point for the shared outcome.')}),
                     'analysis_population': _analysis_population(o),
                     **{n: value if (value := study_table.whole_count(o.get(n))) is not None else unstated('unknown', 'Not recorded.')
                        for n in study_table.SHARED_COUNTS}}
                    for o in _rows(link.get('outcomes')) if _text(o.get('outcome'))]
        if other and outcomes:
            shares = link.get('shares')
            if shares == 'datasets':
                shares = 'data'
            elif shares not in ('participants', 'data'):
                shares = unstated('unknown')
            sharing.append({'study_id': other, 'shares': shares, 'outcomes': outcomes})
    if sharing:
        record['sharing'] = sharing
    return record


def _actor(entry: Record) -> str | None:
    actor = entry.get('decided_by') if isinstance(entry.get('decided_by'), dict) else {}
    name = _text(actor.get('name'))
    return f"{name}, {actor['role']}" if name and _text(actor.get('role')) else name


def _method(entry: Record) -> Any:
    method = entry.get('method') if isinstance(entry.get('method'), dict) else {}
    name = _text(method.get('name'))
    return ' '.join(filter(None, [name, _text(method.get('version'))])) if name else unstated('unknown')


def not_assessed(kind: str, reason: str, **place: str) -> Record:
    return {'kind': kind, 'method': unstated('unknown'), 'judgement': unstated('unknown', 'Not assessed: ' + reason),
            'decided_by': unstated('unknown'), **place}


def assessed(kind: str, view: Record | None, judgement, subject: str, **place: str) -> Record:
    """A decided, undisputed assessment, or one marked not assessed with the reason a reader needs."""
    if not view:
        return not_assessed(kind, f'no {subject} was recorded.', **place)
    if view.get('disputed'):
        return not_assessed(kind, f'the current {subject}s disagree and no resolution was recorded.', **place)
    decided = [e for e in view.get('current') or [] if e.get('counts_as_review_assessment')]
    if not decided:
        reason = 'only a proposal no one has decided.' if view.get('proposals') else f'no {subject} was decided.'
        return not_assessed(kind, reason, **place)
    entry = decided[-1]
    return {'kind': kind, 'method': _method(entry), 'judgement': judgement(entry) or unstated('unknown'),
            'decided_by': _actor(entry) or unstated('unknown'), **place,
            'notes': [n for n in [_text(view.get('subject_id')), _text(entry.get('standing'))] if n]}


def study_assessments(study_ids: list[str], keys: dict[str, str], bias: Record, issues: list[Record]) -> list[Record]:
    views = {row.get('study_id'): row for row in _rows(bias.get('studies'))}
    found = []
    for identifier in study_ids:
        if identifier not in keys:
            issues.append({'kind': 'bias_not_sent', 'study_id': identifier,
                           'reason': 'The study has no study record that can be sent, so the assessment cannot name it.'})
            continue
        subjects = _rows((views.get(identifier) or {}).get('assessments'))
        if not subjects:
            found.append(not_assessed('study_bias', 'no risk-of-bias assessment was recorded.', study_id=keys[identifier]))
        for view in subjects:
            found.append(assessed('study_bias', view, lambda e: _text(((e.get('overall') or {}).get('judgement') or {}).get('text')),
                                  'risk-of-bias assessment', study_id=keys[identifier]))
    return found


def synthesis_assessments(synthesis: Record, missing: Record, certainty: Record) -> list[Record]:
    identifier = synthesis.get('id')
    gap = next((r.get('missing_results') for r in _rows(missing.get('syntheses')) if r.get('synthesis_id') == identifier), None)
    rated = next((r.get('certainty') for r in _rows(certainty.get('syntheses')) if r.get('synthesis_id') == identifier), None)
    return [assessed('missing_results_bias', gap, lambda e: _text((e.get('judgement') or {}).get('text')),
                     'missing-results assessment'),
            assessed('certainty', rated, lambda e: _text(((e.get('rating') or {}).get('level') or {}).get('value')),
                     'certainty rating')]


def _derivation(result: Record) -> Any:
    found = result.get('outcome_result') or {}
    estimate = found.get('estimate') if isinstance(found.get('estimate'), dict) else None
    if estimate is None or estimate.get('origin') not in ('reported', 'calculated'):
        return None
    if estimate['origin'] == 'reported':
        return {'kind': 'reported'}
    calculation = estimate.get('calculation') if isinstance(estimate.get('calculation'), dict) else {}
    inputs = [f"{i.get('name')} = {i.get('value')}" for i in _rows(calculation.get('inputs'))]
    return {'kind': 'calculated', 'method': _text(calculation.get('formula')) or unstated('unknown'),
            'inputs': list(dict.fromkeys(inputs)) or unstated('unknown')}


RANDOMISED_DESIGNS = ('randomised', 'randomised_trials_only')
ASSIGNED_TEXT = re.compile(r'(?i)\b(?:randomi[sz]ed|randomi[sz]ation|RCTs?|randomly\s+(?:assigned|allocated)'
                           r'|random\s+(?:assignment|allocation)|(?:assigned|allocated)\s+(?:at\s+)?random(?:ly)?'
                           r'|(?:allocation|assignment)[^\w.;]+(?:(?:was|were|is)\s+)?random\b(?!-))\b')
HEDGING_ADVERBS = r'(?:clearly|explicitly|adequately|properly|reliably|fully)'
ASSIGNMENT_NOUN = (r'(?:randomi[sz]ation|allocation|assignment|random\s+sequence|allocation\s+sequence)'
                   r'(?:[^\w.;]+(?:and|or)[^\w]+\w+)?'
                   r'(?:[^\w]+(?:details|procedures?|methods?|process|schedule|sequence|status))?'
                   r'(?:[^\w]+(?:is|was|were|are|has\s+been|had\s+been|remains|remained))?[^\w]+')
NEGATED_TEXT = re.compile(r'(?i)\b(?:non|un)-?\s?randomi[sz]|\bnon-?\s?random(?:ly)?\b|\bnot\s+(?:been\s+|being\s+|formally\s+|actually\s+)?'
                          r'randomi[sz]ed\b|\bnot\s+randomly\s+(?:assigned|allocated)\b|\bnot\s+(?:at\s+)?random\b'
                          r'|\b(?:without|no|lack\s+of|absence\s+of)\s+(?:formal\s+|any\s+|prior\s+|true\s+|actual\s+)?'
                          r'(?:randomi[sz]|random\s+(?:assignment|allocation))'
                          r'|\brandomi[sz]ation\s+(?:was|were|is|has\s+been|had\s+been)\s+(?:not|never)\s+'
                          r'(?:performed|done|used|undertaken|conducted|applied|carried\s+out)\b'
                          r'|\b' + ASSIGNMENT_NOUN + r'(?:no|none|absent)\b')
UNCLEAR_TEXT = re.compile(r'(?i)\b(?:quasi|pseudo|semi)-?\s?randomi[sz]|\balternat(?:e|ed|ing|ion)\b[^.;]{0,30}\b(?:allocat|assign)\w*'
                          r'|\b(?:allocat|assign)\w*\s+(?:\w+\s+){0,2}(?:by|on|according\s+to)\s+(?:the\s+)?(?:date\s+of\s+birth|birth\s+date'
                          r'|(?:medical\s+|hospital\s+)?record\s+number|hospital\s+number|day\s+of\s+(?:the\s+)?week|admission\s+(?:date|day)'
                          r'|alternation|odd\s+or\s+even|even\s+or\s+odd)')
MIXED_TEXT = re.compile(r'(?i)\b(?:observational|case-?\s?control|cross-?\s?sectional|before\s?(?:-|/|and)\s?after'
                        r'|historical(?:ly)?-?\s?controll?(?:ed|s)?|interrupted\s+time-?\s?series'
                        r'|(?:adherent|compliant|compliers|responders?|completers?)\s+(?:and|or|versus|vs\.?)\s+(?:non-?\s?)?'
                        r'(?:adherent|compliant|compliers|responders?|completers?)'
                        r'|compar\w*\s+(?:\w+\s+){0,2}by\s+(?:treatment\s+received|adherence|compliance|response)'
                        r'|as-?\s?treated\s+compar\w+|analys[ie]s\s+of\s+(?:[\w-]+\s+){0,3}completers|completers?\s+only)\b')
MIXED_REVIEW_TEXT = re.compile(r'(?i)\b(?:cohorts?|registry|registries|non-?\s?randomi[sz]ed|retrospective|uncontrolled|single-?\s?arm'
                               r'|case\s+series|(?<!randomised\s)(?<!randomized\s)controlled\s+clinical\s+trials|CCTs|mixed\s+(?:study\s+)?(?:designs?|methods)'
                               r'|(?:any|all|other)\s+(?:study\s+)?designs?)\b'
                               r'|\brandomi[sz]ed(?:\s*[,/&]\s*|\s+(?:and|or)\s+)(?!(?:placebo-?\s?)?controlled\b|double-?\s?blind|blinded\b|clinical\b)\w+'
                               r'|(?<!randomised\s)(?<!randomized\s)\b(?:comparative|prospective|controlled|other)\s+'
                               r'(?:studies|comparisons|reports|series)\b')
REVIEW_TEXT = re.compile(r'(?i)\b(?:(?:systematic|narrative|literature|scoping|umbrella|cochrane)\s+review|meta-?\s?analys[ie]s'
                         r'|review\s+of\s+(?:[\w-]+\s+){0,3}(?:randomi[sz]ed|RCTs?|trials|studies)'
                         r'|overview\s+of\s+(?:\w+\s+)?reviews|(?:evidence|systematic)\s+synthesis|synthesis\s+of|pooled\s+analys[ie]s'
                         r'|(?:pooled|reviewed)\s+(?:[\w-]+\s+){0,6}(?:trials|studies))\b')
REVIEW_OF_TRIALS = re.compile(r'(?i)\b(?:of|from|including|pooling|pooled|reviewed)\s+(?:[\w-]+\s+){0,4}(?:randomi[sz]ed|RCTs?)\b')
DOUBTS = r'(?:unclear|uncertain|unknown|unverified|unresolved|questionable|doubtful|disputed|predictable|conflicting|inconsistent(?:ly)?)'
DOUBT_AFTER = re.compile(r'(?i)\b' + ASSIGNMENT_NOUN + r'(?:not\s+(?:been\s+)?(?:clearly\s+)?(?:established|confirmed|verified)|'
                         + DOUBTS + r'|(?:described|reported|asserted|stated)\s+' + DOUBTS + r')\b')
UNDESCRIBED_AFTER = re.compile(r'(?i)\b' + ASSIGNMENT_NOUN + r'(?:not\s+(?:\w+\s+)?(?:described|reported|stated|specified|documented)'
                               r'|unreported|unspecified)\b')
MENTION = r'(?:randomi[sz]\w*|random\s+(?:sequence|allocation|assignment)|allocation|assignment|RCTs?)\b'
DOUBT_BEFORE = re.compile(r'(?i)\b(?:(?:unclear|uncertain|unknown)\s+(?:whether|if)\s+(?:\w+\s+){0,3}' + MENTION
                          + r'|' + DOUBTS + r'(?:\s+[\w-]+)?\s+' + MENTION
                          + r'|not\s+' + HEDGING_ADVERBS + r'\s+randomi[sz]'
                          + r'|not\s+(?:described|reported|stated)\s+as\s+randomi[sz])')
ELSEWHERE = re.compile(r'(?i)(?:\b(?:planned|proposed|future|forthcoming|subsequent|upcoming|later|prior|previous|earlier|parent'
                       r'|preceding|ahead\s+of|prior\s+to)\s+(?:an?\s+|the\s+|its\s+)?(?:[\w-]+\s+)?'
                       r'|\b(?:pilot|feasibility|preparatory|planning)\s+(?:study\s+|work\s+|phase\s+)?(?:for|toward|towards|before)\s+'
                       r'(?:an?\s+|the\s+)?(?:[\w-]+\s+)?'
                       r'|\b(?:not|no|without|never|lack\s+of|absence\s+of)\s+(?:[\w-]+\s+)?)$')
DASHES = re.compile('[‐‑‒–—−­]')
SPACES = re.compile('[    ]')
RELATION_NOT_RANDOMISED = 'relation_not_randomised'


def allocation(study: Record | None, values: Values) -> Record:
    """How a study assigned what it compares, with where Canary read it: the study's recorded allocation, or, for a
    study recorded before allocation was, its design text. A recorded allocation that is not an allocation value with
    a text basis and a list of text passage IDs is unclear.

    The design text is read with Unicode hyphens and spaces as plain ones. A mention of the assignment is randomised,
    randomisation, RCT, randomly or at random assigned or allocated, random assignment or allocation, or an allocation
    that was random. A mention does not count when a description of it follows (not described, reported, stated,
    specified or documented; unreported; unspecified), when a negation and at most one word precede it (not, no,
    without, never, lack of, absence of), or when it names another study (planned, proposed, future, prior, previous,
    parent or preceding, or a pilot or feasibility study for it). A doubt makes the text unclear, unless it is not a
    review and negates the assignment: one after a mention of randomisation, allocation, assignment or the random
    sequence, or their details, procedure, method, process, schedule, sequence or status (not established, confirmed or
    verified; unclear, uncertain, unknown, unverified, unresolved, questionable, doubtful, disputed, predictable,
    conflicting, inconsistent), with any punctuation between, or one directly before a mention, as unclear whether or
    not clearly randomised. Punctuation never separates a mention from what follows it.

    A review (a systematic, narrative, literature, scoping, umbrella or Cochrane review, a review of trials or studies,
    a meta-analysis, an overview of reviews, a synthesis of studies, or pooled or reviewed trials) is
    randomised_trials_only when it says it is of randomised studies or RCTs and names no other design, negation or
    doubt: no cohort, registry, nonrandomised, retrospective, uncontrolled, single-arm, case series, controlled clinical
    trials, mixed or other designs, and no comparative, prospective, controlled or other studies besides the randomised
    ones. Otherwise it is unclear. Any other study is non_randomised when it negates the assignment (non- or
    un-randomised, nonrandom, not randomised, not random, without, no, lack of or absence of formal, any, prior, true or
    actual randomisation, randomisation was not performed, or randomisation: no); unclear when it is quasi-, pseudo- or
    semi-randomised, allocates by alternation, date of birth, record number, day of the week or admission date, carries
    a doubt, names an observational design (observational, case-control, cross-sectional, before-after, historical
    control, interrupted time series), or compares groups formed after randomisation (adherent and non-adherent,
    compliers, responders or completers, by treatment received, adherence or response, as treated, or completers only);
    randomised when a mention counts; and unclear otherwise."""
    characteristics = (study or {}).get('characteristics') if isinstance((study or {}).get('characteristics'), dict) else {}
    if 'allocation' in characteristics:
        found = characteristics['allocation'] if isinstance(characteristics['allocation'], dict) else {}
        cited = found.get('passage_ids', found.get('paragraph_ids'))
        whole = (found.get('value') in ALLOCATIONS and isinstance(found.get('basis'), str)
                 and isinstance(cited, list) and all(isinstance(pid, str) for pid in cited))
        return {'allocation': found['value'] if whole else 'unclear', 'from': 'allocation'}
    text = values.text(characteristics.get('design')) if characteristics.get('design') is not None else None
    if not isinstance(text, str):
        return {'allocation': 'unclear', 'from': 'design'}
    text = SPACES.sub(' ', DASHES.sub('-', text))
    review = REVIEW_TEXT.search(text)
    doubted = DOUBT_AFTER.search(text) or DOUBT_BEFORE.search(text)
    undescribed = [m.start() for m in UNDESCRIBED_AFTER.finditer(text)]
    stated = [m for m in ASSIGNED_TEXT.finditer(text) if not any(m.start() <= u <= m.end() for u in undescribed)
              and not ELSEWHERE.search(text[:m.start()])]
    if review:
        mixed = NEGATED_TEXT.search(text) or doubted or UNCLEAR_TEXT.search(text) or MIXED_TEXT.search(text) or MIXED_REVIEW_TEXT.search(text)
        found = 'randomised_trials_only' if stated and not mixed and REVIEW_OF_TRIALS.search(text) else 'unclear'
    elif NEGATED_TEXT.search(text):
        found = 'non_randomised'
    elif doubted or UNCLEAR_TEXT.search(text) or MIXED_TEXT.search(text):
        found = 'unclear'
    else:
        found = 'randomised' if stated else 'unclear'
    return {'allocation': found, 'from': 'design'}


def design_of(study_ids: list[str], studies: Record, results: list[Record], values: Values) -> Record:
    """The design a claim's comparison rests on: each study it names with its allocation, and each study result with
    whether it compares randomised arms; a result recorded before that was asked is listed as not_recorded."""
    return {'studies': [{'study_id': s, **(allocation(studies[s], values) if s in studies else
                                           {'allocation': 'unclear', 'from': 'no_study_record'})} for s in study_ids],
            'results': [{'study_result_id': r.get('id'),
                         'compares_randomised_arms': r['compares_randomised_arms']
                         if r.get('compares_randomised_arms') in (*RANDOMISED_ARMS, None) else 'unclear'}
                        if 'compares_randomised_arms' in r else
                        {'study_result_id': r.get('id'), 'compares_randomised_arms': 'not_recorded'} for r in results]}


def randomised_relation(assertion: Record, scope: Record | None, recorded_by: str | None, design: Record,
                        issues: list[Record]) -> None:
    """Send a model's causal relation for a comparison only when the comparison is randomised: every study it names is
    randomised, or a review of randomised trials only, and every result it rests on compares randomised arms (a result
    recorded before that was asked is judged by its study alone). A comparison is a group-comparison value or a scope
    that names a comparator. Otherwise the relation is sent as comparative, listed as `relation_not_randomised` with the
    studies and results that are not randomised, and the edition keeps the model's relation in
    `claim_envelopes.relations`. A relation a person recorded is sent as recorded."""
    if assertion.get('relation') != 'causal' or recorded_by != 'model':
        return
    value = assertion.get('value')
    grouped = isinstance(value, dict) and value.get('type') == 'group_comparison'
    named = isinstance(scope, dict) and any(isinstance(scope.get(part), dict) and isinstance(scope[part].get('comparators'), list)
                                            and scope[part]['comparators'] for part in ('observed', 'asserted'))
    if not (grouped or named):
        return
    studies = [s for s in design['studies'] if s['allocation'] not in RANDOMISED_DESIGNS]
    results = [r for r in design['results'] if r['compares_randomised_arms'] not in ('yes', 'not_recorded')]
    if studies or results or not design['studies']:
        assertion['relation'] = 'comparative'
        issues.append({'kind': RELATION_NOT_RANDOMISED, 'recorded': 'causal', 'sent': 'comparative',
                       'studies': studies, 'results': results})


def provenance(claim: Record, results: list[Record], synthesis: Record | None, valued_by: Record | None = None) -> Record:
    """Where the envelope comes from: the claim's evidence, the reports its results cite and how its value was got: from
    `valued_by`, the one study result the value was taken from, when there is one, as for an imported estimate or a
    synthesis without statistics; otherwise from the synthesis that pooled it or the claim's one result."""
    sources = list(dict.fromkeys(s for r in results for s in r.get('source_ids') or [] if _text(s)))
    found: Record = {}
    if claim.get('evidence_ids'):
        found['evidence_ids'] = list(dict.fromkeys(claim['evidence_ids']))
    if sources:
        found['source_ids'] = sources
    if valued_by is not None:
        if _derivation(valued_by) is not None:
            found['derivation'] = _derivation(valued_by)
    elif synthesis is not None:
        method = synthesis.get('method') if isinstance(synthesis.get('method'), dict) else {}
        found['derivation'] = {'kind': 'calculated', 'method': ': '.join(filter(None, [method.get('kind'), _text(method.get('description'))]))
                               or unstated('unknown'), 'inputs': list(synthesis.get('study_result_ids') or []) or unstated('unknown')}
    elif len(results) == 1 and _derivation(results[0]) is not None:
        found['derivation'] = _derivation(results[0])
    return found


def passages(results: list[Record]) -> Record:
    """The passages and report copies each part of the envelope was read from, kept beside it for the audit."""
    from .study_table import PRECISION_PARTS
    found = {}
    for result in results:
        recorded = result.get('outcome_result') or {}
        named = {'fields/' + k: v for k, v in (result.get('fields') or {}).items() if isinstance(v, dict)}
        named.update({'outcome_result/' + k: recorded.get(k) for k in ('estimate', 'qualitative', 'time_point', 'effect_measure')})
        precision = recorded.get('precision')
        if isinstance(precision, dict) and 'kind' in precision:
            named.update({'outcome_result/precision/' + p: precision.get(p) for p in PRECISION_PARTS})
        for path, field in named.items():
            if isinstance(field, dict) and (field.get('paragraph_ids') or field.get('document_versions')):
                found.setdefault(result['id'], {})[path] = {'passage_ids': list(field.get('paragraph_ids') or []),
                                                            'report_copies': list(field.get('document_versions') or [])}
    return found


def _numbers(node: Any, path: str = '') -> Iterator[tuple[str, Record]]:
    """Each 1.6 number in part of an envelope, with its path."""
    if isinstance(node, dict):
        if 'decimal' in node and isinstance(node.get('decimal'), str):
            yield path, node
            return
        for key, value in node.items():
            yield from _numbers(value, f'{path}/{key}')
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _numbers(value, f'{path}/{index}')


def _stated_parts(envelope: Record) -> Iterator[tuple[str, Record]]:
    """Each number of the parts an envelope says the statement states: its assertion, its asserted scope, the ends of
    each scale its outcome is measured on, and the outcome's time point when it is the one the claim records, which
    carries its span in the statement."""
    def part(node: Any, key: str) -> Any:
        return node.get(key) if isinstance(node, dict) else None

    yield from _numbers(part(envelope, 'assertion') or {}, '/assertion')
    yield from _numbers(part(part(envelope, 'scope'), 'asserted') or {}, '/scope/asserted')
    yield from _numbers(part(part(envelope, 'outcome'), 'scale') or [], '/outcome/scale')
    time = part(part(envelope, 'outcome'), 'time_point')
    if isinstance(time, dict) and isinstance(time.get('value'), dict) and 'span' in time['value']:
        yield '/outcome/time_point/value', time['value']


def _places(text: str, value: str) -> list[re.Match]:
    """Each place `text` writes the decimal `value` as a whole number, with or without zeros after its last digit, as
    995.20 writes 995.2 and 95.0 writes 95. A dash between two numbers, as in 0.23–0.71, joins a range and makes neither
    negative."""
    negative = value.startswith('-')
    signs = re.escape(MINUS)
    pattern = (f'[{signs}]' if negative else '') + re.escape(value.lstrip('-')) + ('0*' if '.' in value else r'(?:\.0+)?')
    return [m for m in re.finditer(rf'(?<![0-9.]){pattern}', text)
            if (negative or m.start() == 0 or text[m.start() - 1] not in MINUS or _ranged(text, m.start()))
            and not (negative and _ranged(text, m.start()))
            and not _continues(text, m.end()) and not _in_notation(text, m.start(), m.end())]


NOT_STATED = 'The statement does not state this number; it stays with the study result.'


def _states_a_number(value: Any) -> bool:
    """Whether an assertion's value says something without a number, or keeps a number the statement writes."""
    if not isinstance(value, dict) or 'state' in value:
        return False
    if value.get('type') in ('directional', 'boolean', 'qualitative'):
        return True
    return any(True for _ in _numbers(value))


def written_places(text: str, value: str) -> list[tuple[int, int]]:
    """Each place `text` writes the signed decimal `value`: as its digits, without the zero before a decimal point, as
    in .03, or with a power of ten whose signed value is exactly it, as in 5 × 10^9 or 1,000 x 10^6."""
    found = [(m.start(), m.end()) for m in _places(text, value)]
    negative = value.startswith('-')
    unsigned = value.lstrip('-')
    signs = re.escape(MINUS)
    if unsigned.startswith('0.'):
        pattern = (f'[{signs}]' if negative else '') + re.escape(unsigned[1:]) + '0*'
        found += [(m.start(), m.end()) for m in re.finditer(rf'(?<![0-9.,]){pattern}', text)
                  if (negative or m.start() == 0 or text[m.start() - 1] not in MINUS or _ranged(text, m.start()))
                  and not (negative and _ranged(text, m.start()))
                  and not _continues(text, m.end()) and not _in_notation(text, m.start(), m.end())]
    try:
        exact = Fraction(value)
    except ValueError:
        return found
    for m in POWER.finditer(text):
        start = m.start(2) if not m.group(1) or _ranged(text, m.start(2)) else m.start(1)
        if start and text[start - 1] in '0123456789.,' + MINUS or _continues(text, m.end()):
            continue
        if power_value(text[start:m.end()]) == exact:
            found.append((start, m.end()))
    return sorted(set(found))


def _written(text: str, value: str) -> bool:
    """Whether `text` writes the decimal `value` in any of the forms `written_places` reads."""
    return bool(written_places(text, value))


def stated_only(statement: Any, assertion: Record, issues: list[Record]) -> None:
    """Keep in the assertion's value and uncertainty only the numbers the statement writes. Every other number is
    unreported there, and a part none of whose numbers the statement writes is unreported as a whole."""
    text = statement if isinstance(statement, str) else ''
    for part in ('value', 'uncertainty'):
        found = assertion.get(part)
        if not isinstance(found, dict) or 'state' in found:
            continue
        numbers = list(_numbers(found, '/assertion/' + part))
        missing = [(path, number) for path, number in numbers if not _written(text, number['decimal'])]
        issues.extend({'kind': 'value_not_stated', 'where': path, 'decimal': number['decimal']} for path, number in missing)
        if numbers and len(missing) == len(numbers):
            assertion[part] = unstated('unreported', NOT_STATED)
            continue
        for _, number in missing:
            number.clear()
            number.update(unstated('unreported', NOT_STATED))


MINUS = '-\u2212\u2013'


EXPONENT = re.compile(r'\s*(?:[eE]\s*[-+\u2212]?\s*[0-9]|[x\u00d7\u00b7*]\s*10)')


def _in_notation(statement: str, start: int, end: int) -> bool:
    """Whether the number at `start`-`end` is part of scientific notation: the exponent after e or ^, or the 10 of ×10."""
    before = statement[:start]
    if re.search(rf'(?:[0-9.]\s*[eE]|\^)\s*[+{re.escape(MINUS)}]?\s*$', before):
        return True
    return statement[start:end] == '10' and re.search(r'[0-9]\s*[x\u00d7\u00b7*]\s*$', before) is not None \
        and re.match('\\s*[\\^\u207b\u207a\u2070\u00b9\u00b2\u00b3\u2074-\u2079]', statement[end:]) is not None


def _continues(statement: str, end: int) -> bool:
    """Whether the number ending at `end` goes on: more digits, a decimal fraction, or an exponent such as e-3 or ×10."""
    rest = statement[end:]
    return bool(re.match(r'[0-9]|\.[0-9]', rest)) or EXPONENT.match(rest) is not None


def _ranged(statement: str, start: int) -> bool:
    """Whether the dash before the number at `start` joins it to what comes before, as in 6–16 or week-6, rather
    than making it negative."""
    return start >= 2 and statement[start - 1] in MINUS and statement[start - 2].isalnum()


def _same(written: str, decimal: str) -> bool:
    """Whether a span's text writes the decimal as Resolvent's protocol 1.6 admission reads it: the same sign, digits
    and point, allowing thousands separators in groups of three, a minus sign written as U+2212 and a leading plus; the
    same value with the same sign written with a leading point or trailing zeros, as .107 for 0.107 or 995.20 for
    995.2; or a power of ten whose value is exactly the decimal's. A span written 995.20 never writes 9952 or 99.52,
    and .107 never writes -0.107."""
    powered = power_value(written)
    if powered is not None:
        return powered == Fraction(decimal)
    text = written.replace('\u2212', '-')
    grouped = GROUPED.fullmatch(text)
    if grouped:
        text = text.replace(grouped['sep'], '')
    if text == decimal or (not decimal.startswith('-') and text == '+' + decimal):
        return True
    return (FORM.fullmatch(text) is not None and text.startswith('-') == decimal.startswith('-')
            and Fraction(text) == Fraction(decimal))


GROUPED = re.compile(r'[+-]?[0-9]{1,3}(?P<sep>[,\u2009\u202f\u00a0])[0-9]{3}(?:(?P=sep)[0-9]{3})*(?:\.[0-9]+)?')
FORM = re.compile(r'[+-]?(?:(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|\.[0-9]+)')


def check_span(statement: str, found: Record) -> bool:
    """Whether a number's span lies in the statement, quotes it exactly, and writes the value as `_same` decides."""
    span = found.get('span')
    return (isinstance(span, dict) and isinstance(statement, str) and 0 <= span.get('start', -1) < span.get('end', -1)
            <= len(statement) and statement[span['start']:span['end']] == span.get('text')
            and _same(span['text'], found['decimal'])
            and (span['start'] == 0 or statement[span['start'] - 1] not in MINUS + '0123456789.' or _ranged(statement, span['start']))
            and not _continues(statement, span['end'])
            and (power_value(span['text']) is not None or not _in_notation(statement, span['start'], span['end'])))


def _under(path: str, places: list[str]) -> bool:
    return any(path == place or path.startswith(place + '/') for place in places)


def origins(envelope: Record, read: list[str], claimed: list[str] = ()) -> Record:
    """Where each number of an envelope came from: text_checked for one the text reader supplied, at or under a path in
    `read`; claim_field for one the claim records it asserts, at or under a path in `claimed`; and result_field for
    every other, taken from a study result's recorded field."""
    found = {}
    for path, _ in (*_numbers((envelope.get('scope') or {}).get('observed') or {}, '/scope/observed'),
                    *_numbers((envelope.get('scope') or {}).get('asserted') or {}, '/scope/asserted'),
                    *_numbers(envelope.get('outcome') or {}, '/outcome'),
                    *_numbers(envelope.get('assertion') or {}, '/assertion')):
        found[path] = envelope_text.TEXT if _under(path, read) else envelope_text.CLAIM if _under(path, claimed) \
            else envelope_text.FIELD
    return found


QUANTITY_PART = re.compile(r'/scope/asserted/quantities/([0-9]+)/(value|low|high)')
UNIT_NAMES = {'hour': ('h', 'hr', 'hrs', 'hour', 'hours'), 'minute': ('min', 'mins', 'minute', 'minutes'),
              'day': ('d', 'day', 'days'), 'week': ('wk', 'wks', 'week', 'weeks'), 'month': ('mo', 'month', 'months'),
              'year': ('y', 'yr', 'yrs', 'year', 'years'), 'mg': ('mg', 'milligram', 'milligrams'),
              'g': ('g', 'gram', 'grams'), 'microgram': ('\u00b5g', '\u03bcg', 'mcg', 'microgram', 'micrograms'),
              'kg': ('kg', 'kilogram', 'kilograms'), 'ml': ('ml', 'millilitre', 'milliliter', 'millilitres', 'milliliters'),
              'iu': ('iu',), 'cfu': ('cfu',), 'dose': ('dose', 'doses'), 'percent': ('%', 'percent', 'per cent')}
UNIT_OF = {form: name for name, forms in UNIT_NAMES.items() for form in forms}
WRITTEN_UNIT = re.compile(r'[\s-]*(%|(?i:per\s*cent)\b|[^\W\d_]+)', re.UNICODE)
RATE_WORD = r'[^\W\d_]+[23\u00b2\u00b3]?'
RATE_PART = re.compile(rf'\s*/\s*(?P<slash>{RATE_WORD})|\s+[^\W\d_]+\s*/\s*(?P<substance>{RATE_WORD})'
                       rf'|\s*(?i:\bper\b)\s*(?P<per>{RATE_WORD})'
                       rf'|\s*[\u00b7\u22c5\u2219.\uf0d7]?\s*(?P<inverse>{RATE_WORD})'
                       r'\s*\^?\s*[-\u2212\u2013\uf02d\u207b]\s*[1\u00b9](?![0-9])',
                       re.UNICODE)
RATE_UNITS = {'l': 'l', 'litre': 'l', 'liter': 'l', 'litres': 'l', 'liters': 'l', 'dl': 'dl', 'µl': 'µl',
              'μl': 'µl', 'ul': 'µl', 'm2': 'm2', 'm\u00b2': 'm2'}
RATE_WORDS = {'daily': 'day', 'nightly': 'day', 'weekly': 'week', 'hourly': 'hour', 'monthly': 'month'}
TIMES = {'once': 1, 'one': 1, 'twice': 2, 'two': 2, 'thrice': 3, 'three': 3, 'four': 4}
OFTEN = (r'(?:(?:(?P<times>once|twice|thrice|one|two|three|four|[0-9]+)(?:\s+times?)?[\s-]+)?'
         r'(?:(?P<adverb>daily|nightly|weekly|hourly|monthly)\b'
         r'|(?:a|an|per|each|every)\s+(?P<noun>day|week|hour|month)\b)'
         r'|(?:every|q)\s*(?P<hours>[0-9]+)\s*(?:hours?|hrs?|h)\b'
         r'|(?P<abbr>q\.?d|o\.?d|b\.?i\.?d|t\.?i\.?d|q\.?i\.?d)\b\.?)')
FREQUENCY = re.compile(r'(?:\s+(?!(?:and|or|then|to|followed|plus|versus|vs)\b)[^\W\d_]+){0,3}?\s*\(?\s*' + OFTEN,
                       re.IGNORECASE)
FREQUENCY_BEFORE = re.compile(r'\b' + OFTEN, re.IGNORECASE)
CLAUSE_END = re.compile(r'[.;:!?](?=\s)')
ABBREVIATED = {'qd': 1, 'od': 1, 'bid': 2, 'tid': 3, 'qid': 4}
SPREAD = re.compile(r'\s*(?:\u00b1|\+/-|\+-)\s*[0-9][0-9.,]*'
                    r'|\s*\(\s*[0-9][0-9.,]*(?:\s*(?:[-\u2013\u2014]|to)\s*[0-9][0-9.,]*)?\s*\)')
NUMBER_WORDS = {'one': 1, 'single': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8,
                'nine': 9, 'ten': 10, 'eleven': 11, 'twelve': 12}
PER_DOSE = ('dose',)
RATE_TIMES = ('hour', 'minute', 'day', 'week', 'month', 'year')
RANGE_REST = re.compile(r'\s*(?:[\u2013\u2014-]|to)\s*[0-9][0-9.,]*')


def _quantity(envelope: Record, path: str) -> tuple[Record, str] | None:
    """The asserted quantity a path names, with the part of it the path is, or None when it names no quantity."""
    match = QUANTITY_PART.fullmatch(path)
    rows = ((envelope.get('scope') or {}).get('asserted') or {}).get('quantities')
    if match is None or not isinstance(rows, list) or int(match.group(1)) >= len(rows) \
            or not isinstance(rows[int(match.group(1))], dict):
        return None
    return rows[int(match.group(1))], match.group(2)


def unit_words(text: str, end: int) -> tuple[int, str | None]:
    """Where the words after a number that can name its unit end, past the second number of a range it opens, as in
    1\u20136 years, and the word read as the unit, or None when no word follows."""
    joined = RANGE_REST.match(text, end)
    after = joined.end() if joined else end
    word = WRITTEN_UNIT.match(text, after)
    return (word.end(), word.group(1)) if word else (after, None)


def written_unit(text: str, end: int) -> str | None:
    """The unit the words after a number name, after the second number of a range it opens, as in 1\u20136 years, or
    None when they name none Canary knows."""
    word = unit_words(text, end)[1]
    return UNIT_OF.get(re.sub(r'\s+', ' ', word.lower())) if word else None


def _recorded_units(unit: Any) -> set[str]:
    """The units a recorded unit can be written as: itself, and the first unit of a rate, written as mg/kg or as
    milligrams per kilogram."""
    if not isinstance(unit, str) or not unit.strip():
        return set()
    word = unit.strip().lower()
    head = _head(word)
    return {name for name in (UNIT_OF.get(word), UNIT_OF.get(word.split('/')[0].strip()),
                              UNIT_OF.get(head) if isinstance(head, str) else None) if name}


def unit_differs(text: str, end: int, unit: Any) -> bool:
    """Whether the words after a number name a unit other than the quantity's recorded unit."""
    named = written_unit(text, end)
    return named is not None and named not in _recorded_units(unit)


def unit_named(text: str, end: int, unit: Any) -> bool:
    """Whether the words after a number name the quantity's recorded unit."""
    named = written_unit(text, end)
    return named is not None and named in _recorded_units(unit)


QUANTITY_NOT_IN_SOURCE = 'No passage the claim cites states this number with its unit.'
QUANTITY_SOURCES_UNREADABLE = 'No passage the claim cites has readable text, so this number was not checked.'
COMBINED_REST = re.compile(r'(?:\s*/\s*[0-9][0-9.,]*)*')
OTHER_COUNTS = ('trial', 'study', 'studies', 'publication', 'paper', 'report', 'record', 'article', 'site', 'centre',
                'center', 'hospital', 'country', 'countries', 'cohort', 'arm', 'group', 'review', 'database', 'item', 'event')
COUNT_STOPS = ('in', 'of', 'per', 'each', 'with', 'at', 'for', 'and', 'or', 'from', 'to', 'were', 'was',
               'who', 'across', 'among', 'within', 'into', 'over', 'by', 'on', 'that', 'which', 'than', 'versus', 'vs',
               'after', 'before', 'during', 'under', 'between', 'is', 'are', 'had', 'have')
COUNTED_WORD = re.compile(r'[\s-]+([^\W\d_]+)', re.UNICODE)


def _counted_words(text: str, end: int) -> list[str]:
    """The words after a number that name what it counts: up to three, each joined to the one before by spaces or a
    hyphen, ending at any other mark, as the bracket in (n=279) across 10 centres or the comma in 8 trials, 1760
    infants does, and before a word such as in, of, across or with; folded to lower case."""
    words: list[str] = []
    while len(words) < 3:
        found = COUNTED_WORD.match(text, end)
        if found is None or found.group(1).casefold() in COUNT_STOPS:
            break
        words.append(found.group(1).casefold())
        end = found.end()
    return words


def _names_people(word: str) -> bool:
    """Whether a word names people, in the singular or the plural, as infant and infants do."""
    return word.casefold().rstrip('s') in {w.rstrip('s') for w in envelope_text.PEOPLE}


def _counts_other(text: str, end: int) -> bool:
    """Whether the words after a number count something other than people, as trials, studies or publications do,
    so 52 full publications or 14 included trials count no participants, while 110 in each group, 52 trial
    participants and 100 control group patients do."""
    words = _counted_words(text, end)
    if any(_names_people(w) for w in words):
        return False
    return any(w in OTHER_COUNTS or w.rstrip('s') in OTHER_COUNTS for w in words)


def _counts_unit(text: str, end: int, unit: str) -> bool:
    """Whether the words after a number count the thing a sample size is recorded in, as 8 trials counts trials."""
    head = unit.split()[0].casefold().rstrip('s')
    return any(w.rstrip('s') == head for w in _counted_words(text, end))


def _rate(text: str, end: int) -> list[str]:
    """The rate written after a unit, each part as the unit it names, so mg/kg/day gives kg and day, as do mg per kg
    per day, mg/kg daily, mg/kg orally once daily, mg/kg once a day, mg/kg qd and mg/kg every 24 hours. A dose given
    more than once in the period keeps the count, so twice daily, bid and every 12 hours give day×2. Per dose restates
    the dose and gives nothing, and a period already written is not given again by a later one, as in mg/kg/day
    divided twice daily. A part is a word naming a unit, litres and m2 included, as L in mg/L; reading stops at one
    that names none, as at protocol in per protocol and cycle in weeks/cycle."""
    parts = []
    while (found := RATE_PART.match(text, end)) is not None:
        word = next(w for w in found.groups() if w).lower()
        named = UNIT_OF.get(word) or RATE_UNITS.get(word)
        if named is None:
            break
        if named not in PER_DOSE:
            parts.append(named)
        end = found.end()
    often = FREQUENCY.match(text, end)
    if often is not None and not any(_timed(part) for part in parts):
        parts.append(_period(often))
    return parts


def _period(often: re.Match) -> str:
    """The period a written dosing frequency gives, with its count when the dose is given more than once in it."""
    if often.group('abbr'):
        count, period = ABBREVIATED[often.group('abbr').replace('.', '').lower()], 'day'
    elif often.group('hours'):
        hours = int(often.group('hours'))
        if hours == 0 or 24 % hours:
            return f'hour/{hours}'
        count, period = 24 // hours, 'day'
    else:
        written = (often.group('times') or 'once').lower()
        count = TIMES.get(written, int(written) if written.isdigit() else 1)
        period = RATE_WORDS.get((often.group('adverb') or '').lower()) or (often.group('noun') or '').lower()
    return period if count == 1 else f'{period}\u00d7{count}'


def _timed(part: str) -> bool:
    """Whether a rate part is a period, as day, day×2 or hour/48 are."""
    return re.split('[\u00d7/]', part)[0] in RATE_TIMES


def _period_before(text: str, start: int) -> list[str]:
    """The period a dosing frequency written before a number in its clause gives, as daily in the daily dose was
    5 mg and twice daily in a twice-daily dose of 5 mg, the nearest one counted."""
    clause = text[:start]
    begin = max((m.end() for m in CLAUSE_END.finditer(clause)), default=0)
    often = list(FREQUENCY_BEFORE.finditer(clause, begin))
    return [_period(often[-1])] if often else []


def _same_rate(text: str, end: int, unit: Any, rate: list[str] | None = None, start: int | None = None) -> bool:
    """Whether the passage writes the quantity's rate after the unit word that ends at `end`: the same parts per
    weight or volume, as kg in mg/kg, and the same period, or any period for a quantity that gives none, so 5 mg/kg
    daily writes 5 mg/kg and 5 mg/kg once daily writes 5 mg/kg/day, while 5 mg/mL never writes 5 mg/kg/day, 5 mg/kg
    never writes 5 mg and 5 mg/kg twice daily never writes 5 mg/kg/day. `rate` is the rate the claim writes after the
    number, used when the recorded unit gives none, as the claim's 6 mg/kg does for a quantity read as 6 mg. A period
    the passage writes nowhere around the number, after the unit or before the number from `start` in its clause,
    does not count against it, as 5 mg (once daily) and the daily dose was 5 mg write 5 mg/day."""
    if not isinstance(unit, str):
        return True
    head = WRITTEN_UNIT.match(unit)
    theirs, mine = _rate(text, unit_words(text, end)[0]), _rate(unit, head.end()) if head else []
    if not mine and rate:
        mine = rate
    if [p for p in theirs if not _timed(p)] != [p for p in mine if not _timed(p)]:
        return False
    periods = [p for p in mine if _timed(p)]
    written = [p for p in theirs if _timed(p)] or (_period_before(text, start) if start is not None else [])
    return not periods or not written or periods == written


def _head(unit: Any) -> Any:
    """A recorded unit without its rate, as mcg for mcg/kg/day."""
    if not isinstance(unit, str):
        return unit
    found = WRITTEN_UNIT.match(unit)
    return re.sub(r'\s+', ' ', found.group(1)) if found else unit


def _part_in_text(kind: str, number: str, unit: Any, text: str, written: str | None = None,
                  rate: list[str] | None = None) -> bool:
    """Whether a passage writes one number of a quantity with its unit: read by the text reader as the same kind and
    amount, counted in the same unit, so 2 weeks is written by 14 days; or written followed by a word naming its unit,
    as 0.9% saline or 0.9 per cent saline writes 0.9 % and 25/75 mg writes 25 mg and 75 mg, either way with the
    quantity's rate, so 5 mg/mL never writes 5 mg/kg/day or 5 mg, while 900 mg daily writes 900 mg; an age and a
    duration read alike, as aged 24 months writes 2 years. A sample size counts wherever the passage writes the whole
    number without a unit or a counted thing other than people after it, as in n = 279 or 185 of the 385 infants, never
    as 30 mg, 30% or 52 full publications; one recorded in a counted thing other than people, as 8 trials, counts only
    where the words after the number name that thing.
    A range's upper end counts after its dash, as 16 in 6–16 years, and a number the claim writes in other notation,
    as 5 × 10^9, counts where a passage writes it the same way."""
    counted, scale = envelope_text._scale(kind, _head(unit))
    amount = envelope_text._fraction(number)
    if amount is not None and counted is not None:
        for row in envelope_text.quantities(text, spans=True):
            theirs, factor = envelope_text._scale(row['kind'], _head(row.get('unit')))
            parts = [row[k] for k in ('value', 'low', 'high') if isinstance(row.get(k), dict)]
            amounts = [envelope_text._fraction(part.get('decimal')) for part in parts]
            written_amounts = [a * factor for a in amounts if a is not None]
            ends = [part['span']['end'] for part in parts if isinstance(part.get('span'), dict)]
            starts = [part['span']['start'] for part in parts if isinstance(part.get('span'), dict)]
            alike = row['kind'] == kind or {row['kind'], kind} == {'age', 'duration'}
            if alike and theirs == counted and amount * scale in written_amounts and \
                    (not ends or _same_rate(text, max(ends), unit, rate, min(starts))):
                return True
    matches = list(envelope_text.places(re.sub(f'[{envelope_text.DASH}]', ' ', text), number))
    if written and written != number:
        matches += list(re.finditer(rf'(?<![0-9.,]){re.escape(written)}(?![0-9]|[.,][0-9])', text))
    words = [w for w, n in NUMBER_WORDS.items() if amount is not None and amount == n]
    if words:
        matches += list(re.finditer(rf'(?i)\b(?:{"|".join(words)})\b', text))
    for match in matches:
        before = re.search(r'([^\W\d_]+)\s*$', text[:match.start()])
        if kind == 'duration' and before and UNIT_OF.get(before.group(1).lower()) in _recorded_units(unit) - {None}:
            return True
        if kind == 'sample_size':
            if isinstance(unit, str) and unit.split() and not _names_people(unit.split()[0]):
                if _counts_unit(text, match.end(), unit):
                    return True
            elif written_unit(text, match.end()) is None and not _counts_other(text, match.end()):
                return True
            continue
        end = COMBINED_REST.match(text, match.end()).end()
        end = SPREAD.match(text, end).end() if SPREAD.match(text, end) else end
        if unit_named(text, end, unit) and _same_rate(text, end, unit, rate, match.start()):
            return True
        elif not _recorded_units(unit) and isinstance(unit, str) and unit.split():
            word = unit_words(text, end)[1]
            if word is not None and word.casefold().rstrip('s') == unit.split()[0].casefold().rstrip('s') and \
                    _same_rate(text, end, unit, rate, match.start()):
                return True
    return False


def stated_in_sources(quantities: list[Record], sources: list[str], issues: list[Record],
                      recorded: int = 0, statement: str = '') -> list[Record]:
    """The quantities the claim states, each number kept only where a passage the claim's study results, or their
    studies' population, setting and groups, cite writes it, as `_part_in_text` reads it: in the quantity's unit or one
    it converts to, a sample size as a count of people. Any other is sent as `unreported` and listed as
    `quantity_not_in_source`, like any number no source gives; when no cited passage has text, it is sent as
    `unreported` and listed as `quantity_sources_unreadable`. The first `recorded` quantities, those a person recorded,
    are sent as recorded and still listed, with `sent` as `as_recorded`. A number the claim writes is held to the rate
    the claim writes after it when its unit gives none."""
    readable = any(isinstance(text, str) and text.strip() for text in sources)
    note = QUANTITY_NOT_IN_SOURCE if readable else QUANTITY_SOURCES_UNREADABLE
    found = []
    for index, quantity in enumerate(quantities):
        row = dict(quantity)
        for part in ('value', 'low', 'high'):
            held = row.get(part)
            if not isinstance(held, dict) or not isinstance(held.get('decimal'), str):
                continue
            span = held.get('span') if isinstance(held.get('span'), dict) else {}
            written = span.get('text')
            rate = [part for part in _rate(statement, unit_words(statement, span['end'])[0]) if not _timed(part)] \
                if statement and isinstance(span.get('end'), int) else None
            if not any(_part_in_text(row['kind'], held['decimal'], row.get('unit'), text, written, rate)
                       for text in sources):
                kept = index < recorded
                if not kept:
                    row[part] = unstated('unreported', note)
                issues.append({'kind': 'quantity_not_in_source' if readable else 'quantity_sources_unreadable',
                               'quantity': index + 1, 'quantity_kind': row['kind'],
                               **({'subject': row['subject']} if row.get('subject') else {}),
                               'decimal': held['decimal'], 'unit': row.get('unit'),
                               **({'sent': 'as_recorded'} if kept else {})})
        found.append(row)
    return found


def anchor(statement: Any, envelope: Record, issues: list[Record]) -> Record:
    """Tie each value in the assertion and the asserted scope to its words in the claim: the span the text reader
    found it at, else the one place the claim writes its exact decimal text. A dose, duration or age placed that way
    keeps no span when the words after it name another unit. A value written nowhere, in more than one place, or
    beside another unit keeps no span and is listed. Two asserted quantities whose values hold the same span keep it
    only for the one whose unit the words name; when neither or both do, both lose it and are listed. Every span is then
    checked against the statement before the envelope is served."""
    counted = {'values': 0, 'anchored': 0}
    text = statement if isinstance(statement, str) else ''
    parts = list(_stated_parts(envelope))
    for path, found in parts:
        counted['values'] += 1
        places = written_places(text, found['decimal']) if 'span' not in found else []
        quantity = _quantity(envelope, path)
        if len(places) == 1:
            start, end = places[0]
            if quantity is not None and quantity[0].get('kind') != 'sample_size' \
                    and unit_differs(text, end, quantity[0].get('unit')):
                issues.append({'kind': 'value_unit_mismatch', 'where': path, 'decimal': found['decimal'],
                               'unit': quantity[0].get('unit'), 'text': text[start:unit_words(text, end)[0]]})
            else:
                found['span'] = {'start': start, 'end': end, 'text': text[start:end]}
        elif 'span' not in found:
            issues.append({'kind': 'value_not_in_claim' if not places else 'value_ambiguous_in_claim', 'where': path,
                           'decimal': found['decimal'], **({'places': len(places)} if places else {})})
        if 'span' in found and not check_span(text, found):
            del found['span']
            issues.append({'kind': 'span_check_failed', 'where': path, 'decimal': found['decimal']})
    shared: dict[tuple[int, int], list[tuple[str, Record, tuple[Record, str]]]] = {}
    for path, found in parts:
        quantity = _quantity(envelope, path)
        if quantity is not None and 'span' in found:
            shared.setdefault((found['span']['start'], found['span']['end']), []).append((path, found, quantity))
    for (_, end), holders in shared.items():
        if len({path.rsplit('/', 1)[0] for path, _, _ in holders}) < 2:
            continue
        fitting = [path for path, _, (row, _) in holders if unit_named(text, end, row.get('unit'))]
        for path, found, (row, _) in holders:
            if len(fitting) == 1 and path == fitting[0]:
                continue
            del found['span']
            issues.append({'kind': 'value_shared_span', 'where': path, 'decimal': found['decimal'],
                           'unit': row.get('unit'), 'with': [other for other, _, _ in holders if other != path]})
    counted['anchored'] = sum('span' in found for _, found in parts)
    return counted


def unanchored_not_in_evidence(statement: Any, claim_id: Any, envelope: Record, quotes: list[Any],
                               issues: list[Record], works: frozenset[tuple[str, int]] = frozenset()) -> None:
    """The number check `synthesize.validate_claims` runs when a claim is written, run on the numbers no envelope value
    carries: with citation markers taken out, each number the statement writes that is not written in the quotes of
    the evidence the claim cites is listed once as `number_not_in_evidence`, with the claim. A number an envelope
    value's span covers is not checked, nor one `measurement.name_number` says names something, such as a publication
    year of the run's `works`, so the check judges the numbers the measurement judges. Nothing else changes."""
    from .measurement import name_number

    text = statement if isinstance(statement, str) else ''
    cited = {i for m in _CITE_RE.finditer(text) for i in range(m.start(), m.end())}
    kept = [i for i in range(len(text)) if i not in cited]
    stripped = ''.join(text[i] for i in kept)
    spans = [found['span'] for _, found in _stated_parts(envelope) if isinstance(found.get('span'), dict)
             and type(found['span'].get('start')) is int and type(found['span'].get('end')) is int]
    quoted = set(_NUM_RE.findall(' '.join(q for q in quotes if isinstance(q, str))))
    listed: list[str] = []
    for match in _NUM_RE.finditer(stripped):
        number = match.group()
        start, end = kept[match.start()], kept[match.end() - 1 - number.endswith('%')] + 1
        if any(span['start'] <= start and end <= span['end'] for span in spans) \
                or name_number(text, start, end, works) is not None:
            continue
        if number not in quoted and number not in listed:
            listed.append(number)
    issues.extend({'kind': 'number_not_in_evidence', 'number': number, 'claim_id': claim_id} for number in listed)


NUMBER_CHECK = 'number_not_in_evidence'
WITHDRAWN = 'The claim was withdrawn by a value correction.'


def number_checks(value: Record, answer: Any) -> Record:
    """The envelope set `value` as served, with `unanchored_not_in_evidence` run on each claim's statement and envelope
    against the evidence quotes and references of the run's `answer`, each failure added to the claim's issues. The
    check is read at each request and never stored, so it changes no stored set, edition or rebuild; `served_issues`
    names it, with how many it lists and how many served claims have any issue, as left out of the set's bytes, counts
    and SHA-256. A withdrawn claim is not checked, and a stored issue, envelope part or span in a shape Canary cannot
    read is kept as stored and passed over, so one malformed row never fails the response."""
    from .measurement import cited_works

    answer = answer if isinstance(answer, dict) else {}
    claims: dict[Any, list[Record]] = {}
    for claim in _rows(answer.get('claims')):
        claims.setdefault(claim.get('id'), []).append(claim)
    quotes = {e.get('id'): e.get('quote') for e in _rows(answer.get('evidence')) if isinstance(e.get('id'), str)}
    works = cited_works({'answer': answer})
    rows = []
    for row in value.get('claims') if isinstance(value.get('claims'), list) else []:
        if not isinstance(row, dict):
            rows.append(row)
            continue
        issues = [i for i in row.get('issues') if not (isinstance(i, dict) and i.get('kind') == NUMBER_CHECK)] \
            if isinstance(row.get('issues'), list) else []
        same = claims.get(row.get('claim_id')) or []
        place = row.get('claim_occurrence') if type(row.get('claim_occurrence')) is int else 1
        claim = same[place - 1] if 0 < place <= len(same) else None
        if claim is not None and row.get('reason') != WITHDRAWN:
            ids = claim.get('evidence_ids') if isinstance(claim.get('evidence_ids'), list) else []
            unanchored_not_in_evidence(row.get('statement'), row.get('claim_id'),
                                       row['envelope'] if isinstance(row.get('envelope'), dict) else {},
                                       [quotes.get(i) for i in ids if isinstance(i, str)], issues, works)
        rows.append(dict(row, issues=issues))
    served = [r for r in rows if isinstance(r, dict)]
    listed = sum(1 for r in served for i in r['issues'] if isinstance(i, dict) and i.get('kind') == NUMBER_CHECK)
    return dict(value, claims=rows,
                served_issues={'kinds': [NUMBER_CHECK], 'listed': listed,
                               'with_issues': sum(1 for r in served if r['issues']),
                               'note': 'Read at each request from the claim and its cited evidence; not part of the '
                                       'stored envelope set, its bytes, its counts or its SHA-256.'})


def successors(everything: list[Record]) -> dict[str, Record]:
    """The entry that replaces each entry, by the ID it replaces, among every recorded entry that carries a decision."""
    return {row['replaces']: row for row in everything
            if isinstance(row, dict) and row.get('replaces') and isinstance(row.get('decision'), dict)}


def retired(row: Record, successor: dict[str, Record]) -> bool:
    """Whether an accepted or modified entry replaces a decision, directly or through proposals to replace it, or a
    rejection replaces it directly. An entry that replaces it with any other status leaves it standing."""
    follower = successor.get(row['id'])
    if follower is not None and follower['decision'].get('status') == 'rejected':
        return True
    while follower is not None:
        status = follower['decision'].get('status')
        if status in ('accepted', 'modified'):
            return True
        if status != 'proposed':
            return False
        follower = successor.get(follower['id'])
    return False


def _standing(history: list[Record], everything: list[Record]) -> list[Record]:
    """A subject's standing decisions. A decision stands until an accepted or modified entry replaces it, directly or
    through proposals to replace it, or a rejection replaces it directly. Rejecting a proposal retires only the proposal.
    The chain is followed through every recorded entry, including one that cannot be read as an envelope decision."""
    successor = successors(everything)
    return [row for row in history if row['decision']['status'] in ('accepted', 'modified') and not retired(row, successor)]


def decided_envelopes(entries: list[Record]) -> dict[str, Record]:
    """Each claim's standing person decisions on its asserted scope and assertion, by claim ID. Each standing decision
    supplies the parts it records; two standing decisions recording different values for one part disagree, and that part
    is listed under disagreements with both, to be sent as neither."""
    from .assessments import _subjects
    rows, _ = _subjects(entries, 'envelope:')
    by_claim: dict[str, list[Record]] = {}
    for row in rows:
        by_claim.setdefault(SUBJECT.fullmatch(row['subject'])['claim'], []).append(row)
    found: dict[str, Record] = {}
    for claim, history in by_claim.items():
        standing = [row for subject in dict.fromkeys(r['subject'] for r in history)
                    for row in _standing([r for r in history if r['subject'] == subject], entries)]
        if not standing:
            continue
        standing.sort(key=lambda row: history.index(row))
        decided: Record = {'entry_id': standing[-1]['id'], 'entry_ids': [row['id'] for row in standing],
                           'decided_by': standing[-1]['decision'].get('decided_by')}
        for part in ('asserted_scope', 'assertion'):
            recorded = [(row['id'], row['decision']['envelope'][part]) for row in standing if part in row['decision']['envelope']]
            distinct = list(dict.fromkeys(json.dumps(value, sort_keys=True) for _, value in recorded))
            if len(distinct) == 1:
                decided[part] = recorded[-1][1]
            elif distinct:
                decided.setdefault('disagreements', {})[part] = recorded
        found[claim] = decided
    return found


def disputed_scope(recorded: list[tuple[str, Any]]) -> tuple[Record, Record]:
    """The asserted scope two or more standing decisions record differently: each field they agree on, and each field
    they differ on as unknown with every recorded value and its entry named."""
    scopes = [(entry, asserted_scope(value) or {}) for entry, value in recorded]
    merged: Record = {}
    differing: Record = {}
    for name in (*SCOPE_TEXTS, *SCOPE_LISTS):
        given = [(entry, scope.get(name)) for entry, scope in scopes]
        distinct = list(dict.fromkeys(json.dumps(value, sort_keys=True) for _, value in given))
        if len(distinct) == 1:
            if given[0][1] is not None:
                merged[name] = given[0][1]
            continue
        said = '; '.join(f"{entry}: {', '.join(value) if isinstance(value, list) else value or 'not recorded'}"
                         for entry, value in given)
        merged[name] = differing[name] = unstated('unknown', f'People recorded different values for {name}: {said}.')
    return merged, differing


ASSERTION_FIELDS = {'relation': 'relations', 'value_type': 'value types', 'direction': 'directions', 'present': 'presences'}


def disputed_assertion(recorded: list[tuple[str, Any]]) -> tuple[Record, Record]:
    """The assertion two or more standing decisions record differently: each field they agree on, and each field they
    differ on as unknown with every recorded value and its entry named."""
    given = [(entry, value if isinstance(value, dict) else {}) for entry, value in recorded]
    merged: Record = {}
    differing: Record = {}
    for name, plural in ASSERTION_FIELDS.items():
        values = [(entry, value.get(name)) for entry, value in given]
        distinct = list(dict.fromkeys(json.dumps(value) for _, value in values))
        if len(distinct) == 1:
            if values[0][1] is not None:
                merged[name] = values[0][1]
            continue
        said = '; '.join(f"{entry}: {'not recorded' if value is None else str(value).lower()}" for entry, value in values)
        merged[name] = differing[name] = unstated('unknown', f'People recorded different {plural}: {said}.')
    return merged, differing


def build(graph: Record, *, null_applies: bool, bias: Record, missing: Record, certainty: Record,
          decided: dict[str, Record], passage_text: dict[str, str] | None = None) -> tuple[list[Record], list[Record], list[Record]]:
    """One record per claim: its 1.6 envelope or why it has none, the passages beside it and its issues; the 1.6 study
    records the envelopes name; and any study record that does not meet the 1.6 schema, with why."""
    values = Values(null_applies)
    counted = {name: [r.get('id') for r in _rows(graph.get(name))] for name in ('study_results', 'studies')}
    shared_results = frozenset(i for i in counted['study_results'] if counted['study_results'].count(i) > 1)
    shared_studies = frozenset(i for i in counted['studies'] if counted['studies'].count(i) > 1)
    results = {r.get('id'): r for r in _rows(graph.get('study_results')) if r.get('id') not in shared_results}
    studies = {s.get('id'): s for s in _rows(graph.get('studies')) if s.get('id') not in shared_studies}
    keys: dict[str, str] = {}
    records, unsent = {}, {}
    for identifier, study in studies.items():
        try:
            if key := study_key(study):
                keys[identifier] = key
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
            unsent[identifier] = {'study_id': identifier, 'key': None, 'errors': [f'{type(error).__name__}: {str(error)[:200]}']}
    shared_outcomes, outcomes = _shared_outcomes(graph.get('protocol_outcomes') or [], list(results.values()))
    for identifier in list(keys):
        try:
            study = studies[identifier]
            links = []
            for link in _rows(study.get('shared_with')):
                if link.get('study_id') in keys and not any(_text(o.get('outcome')) for o in _rows(link.get('outcomes'))):
                    names = outcomes.get(identifier, set()) | outcomes.get(link['study_id'], set())
                    if not names:
                        raise ValueError('A known overlap has no outcome to attach its unknown counts to.')
                    link = dict(link, outcomes=[{'outcome': name} for name in sorted(names)])
                links.append(link)
            record = study_record(dict(study, shared_with=links), keys, values, shared_outcomes)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
            unsent[identifier] = {'study_id': identifier, 'key': keys[identifier],
                                  'errors': [f'{type(error).__name__}: {str(error)[:200]}']}
            continue
        problems = [e.json_path + ': ' + e.message[:200] for e in _validator('study').iter_errors(record)]
        if problems:
            unsent[identifier] = {'study_id': identifier, 'key': record['id'], 'errors': problems[:5]}
        else:
            records[identifier] = record
    named_keys = {identifier: keys[identifier] for identifier in records}
    syntheses = _rows(graph.get('syntheses'))
    named: set[str] = set()
    cited: set[str] = set()
    out = []
    claims = _rows(graph.get('claims'))
    shared_ids = {i for i in (c.get('id') for c in claims) if [c.get('id') for c in claims].count(i) > 1}
    seen: dict[Any, int] = {}

    def occurrence(claim: Record) -> Record:
        if claim.get('id') not in shared_ids:
            return {}
        seen[claim.get('id')] = seen.get(claim.get('id'), 0) + 1
        return {'claim_occurrence': claim.get('claim_occurrence') or seen[claim.get('id')]}

    def one(claim: Record, place: Record) -> Record:
        issues: list[Record] = []
        if place and claim.get('id') in decided:
            issues.append({'kind': 'claim_id_ambiguous', 'claim_occurrence': place['claim_occurrence'],
                           'entry_id': decided[claim.get('id')]['entry_id']})
        person = {} if place else decided.get(claim.get('id')) or {}
        disputed = person.get('disagreements') or {}
        recorded = {k: person[k] if k in person else None if k in disputed else claim.get(k) for k in ('asserted_scope', 'assertion')}
        row = {'claim_id': claim.get('id'), **place, 'statement': claim.get('text'),
               'recorded_by': {k: ('people disagree' if k in disputed else 'person' if k in person
                                   else 'model' if claim.get(k) is not None else None) for k in recorded}}
        if person:
            row['decision'] = {'entry_id': person['entry_id'], 'entry_ids': person['entry_ids'], 'decided_by': person['decided_by']}
        parts = {'asserted_scope': disputed_scope, 'assertion': disputed_assertion}
        merged = {part: parts[part](found) for part, found in disputed.items()}
        issues.extend({'kind': 'envelope_decisions_disagree', 'part': part, 'entry_ids': [entry for entry, _ in found],
                       'fields': {name: note['note'] for name, note in merged[part][1].items()}}
                      for part, found in disputed.items())
        if (claim.get('corrected') or {}).get('outcome') == 'withdrawn':
            return dict(row, envelope=None, reason=WITHDRAWN, issues=issues, passages={})
        def linked(ids: list[Any]) -> list[Record]:
            for i in ids:
                if i in shared_results:
                    issues.append({'kind': 'ambiguous_study_result', 'study_result_id': i,
                                   'records': counted['study_results'].count(i)})
            return [results[i] for i in ids if i in results]
        own = linked(claim.get('study_result_ids') or [])
        issues.extend({'kind': 'unknown_study_result', 'study_result_id': i}
                      for i in claim.get('study_result_ids') or [] if i not in results and i not in shared_results)
        using = [s for s in syntheses if claim.get('id') in (s.get('claim_ids') or [])]
        if len(using) > 1:
            issues.append({'kind': 'several_syntheses', 'synthesis_ids': [s.get('id') for s in using]})
        synthesis = using[0] if len(using) == 1 else None
        if synthesis is not None:
            mine = set(claim.get('study_result_ids') or [])
            drawn = list(dict.fromkeys([*(synthesis.get('study_result_ids') or []), *(r['id'] for r in own)]))
            own = linked([i for i in drawn if i not in mine]) + own
            own = sorted(own, key=lambda r: drawn.index(r['id']))
        envelope: Record = {}
        asserted = merged['asserted_scope'][0] if 'asserted_scope' in merged else asserted_scope(recorded['asserted_scope'])
        if own:
            observed, notes = observed_scope(own, studies, values, shared_studies)
            row['scope_notes'] = notes
            envelope['scope'] = {'observed': observed, **({'asserted': asserted} if asserted is not None else {})}
            envelope['outcome'] = outcome(own, graph.get('protocol_outcomes') or [], synthesis, values,
                                          shared_outcomes, issues)
        elif asserted is not None:
            envelope['scope'] = {'asserted': asserted}
        claimed = merged['assertion'][0] if 'assertion' in merged else recorded_assertion({'assertion': recorded['assertion']})
        assertion: Record = {'relation': claimed.get('relation') or unstated('unknown', 'No relation was recorded for this claim.')}
        issues.extend({'kind': name + '_not_recorded'} for name in ('relation', 'value_type') if not claimed.get(name))
        from_single = False
        text = claim['text'] if isinstance(claim.get('text'), str) else ''
        mine = [results[i] for i in claim.get('study_result_ids') or [] if i in results]
        pooled_by = synthesis is not None and isinstance(synthesis.get('statistics'), dict)
        recorded_value = row['recorded_by']['assertion'] in ('person', 'people disagree')
        chosen = stated_result(text, mine) if len(mine) > 1 and not pooled_by and not recorded_value else None
        if chosen is not None:
            issues.append({'kind': 'own_result_chosen', 'study_result_id': chosen['id'],
                           'study_result_ids': [r['id'] for r in mine]})
        basis = mine[0] if len(mine) == 1 else chosen if chosen is not None else \
            None if pooled_by else imported_result(synthesis, results)
        if isinstance(claimed.get('value_type'), dict):
            assertion['value'] = claimed['value_type']
        elif synthesis is not None and (pooled_by or basis is None and not mine):
            stale = [i for i in _rows(graph.get('binding_issues')) if i.get('kind') == 'synthesis_uses_corrected_value'
                     and i.get('synthesis_id') == synthesis.get('id')]
            assertion['value'], pooled = synthesis_value(claimed.get('value_type'), claimed, synthesis, issues, stale)
            if pooled is not None:
                assertion['uncertainty'] = pooled
        elif basis is not None:
            from_single = True
            kind = _value_type(claimed, basis)
            assertion['value'] = result_value(kind, claimed, basis, values, issues)
            spread = uncertainty((basis.get('outcome_result') or {}).get('precision'), values, issues) \
                if isinstance(basis.get('outcome_result'), dict) else None
            if spread is not None:
                assertion['uncertainty'] = spread
        elif mine and synthesis is not None:
            issues.append({'kind': 'several_results_synthesis_without_statistics', 'synthesis_id': synthesis.get('id'),
                           'study_result_ids': [r['id'] for r in mine]})
            assertion['value'] = unstated('unknown', 'The claim rests on several study results and a synthesis of them '
                                                     'that records no statistics.')
        elif mine:
            issues.append({'kind': 'several_results_without_synthesis', 'study_result_ids': [r['id'] for r in mine]})
            assertion['value'] = unstated('unknown', 'The claim rests on several study results and no synthesis of them.')
        else:
            assertion['value'] = recorded_only(claimed.get('value_type'), claimed, issues) \
                if claimed.get('value_type') in ('directional', 'boolean') else \
                unstated('not_applicable', 'The claim rests on no study result.')
        stated_only(text, assertion, issues)
        envelope_text.stated_level(text, assertion, issues, envelope_text.level_sources(basis, passage_text))
        numbers = asserted_numbers(claim, person, disputed)
        recorded_quantities = numbers.get('quantities')
        single = mine[0] if len(mine) == 1 else None if pooled_by else basis
        pairs, protected = envelope_text.duration_pairs(text, single) if single is not None else ([], set())
        quantity_issues: list[Record] = []
        scope_rows, effects = envelope_text.quantity_rows(
            text, recorded_quantities if isinstance(recorded_quantities, list) else [], own, quantity_issues, tuple(pairs))
        durations = tuple(row for _, row in scope_rows if envelope_text.scope_duration(text, row, own))
        read = []
        if single is not None:
            effects.extend(pairs)
            if isinstance(recorded_quantities, list):
                effects.extend(envelope_text.outcome_words(text, single, scope_rows))
            means: set[int] = set()
            estimates: set[int] = set()
            for effect in effects:
                statistic = effect['statistic'].casefold()
                if 'median' in statistic or statistic == 'shorter by':
                    continue
                starts = means if statistic.endswith(('mean', 'means')) and 'difference' not in statistic else estimates
                starts.update(n['span']['start'] for _, n in _numbers(effect) if 'span' in n)
            non_means = [*durations, *(row for row in effects if 'median' in row['statistic'].casefold())]
            reserved = frozenset(n['span']['start'] for _, n in _numbers(non_means) if 'span' in n) | protected
            numbered = _states_a_number(assertion.get('value'))
            found_issues: list[Record] = []
            compared, from_text = envelope_text.group_comparison(text, single, studies.get(single.get('study_id')),
                                                                 found_issues, passage_text, frozenset(means),
                                                                 frozenset(estimates), reserved)
            estimated = compared is not None and from_single and ('estimate' in compared or any(
                i['kind'] in envelope_text.ESTIMATE_LEFT_OUT for i in found_issues))
            if compared is not None and (not numbered or estimated):
                issues.extend(found_issues)
                assertion['value'] = compared
                read.extend('/assertion/value' + path for path in from_text)
                if numbered:
                    assertion.pop('uncertainty', None)
            elif not numbered:
                issues.extend(found_issues)
            else:
                issues.extend(i for i in found_issues if i.get('kind') in envelope_text.ESTIMATE_NOT_SENT)
        tested = envelope_text.test(text, single, issues, passage_text)
        if tested is not None:
            assertion['test'] = tested
            if 'state' not in tested:
                read.append('/assertion/test')
        pooled_ids = [i for s in using for i in s.get('study_result_ids') or [] if isinstance(i, str)]
        rested = list({r['id']: r for r in [*own, *(results[i] for i in pooled_ids if i in results)]}.values())
        named_ids = list(dict.fromkeys([*(i for s in using for i in s.get('study_ids') or [] if isinstance(i, str)),
                                        *(r['study_id'] for r in rested if isinstance(r.get('study_id'), str))]))
        unresolved = [i for i in dict.fromkeys([*(claim.get('study_result_ids') or []), *pooled_ids])
                      if isinstance(i, str) and i not in results]
        design = design_of(named_ids, studies, rested, values)
        design['results'] += [{'study_result_id': i, 'compares_randomised_arms': 'unclear'} for i in unresolved]
        if named_ids or rested or unresolved:
            row['design'] = design
        randomised_relation(assertion, envelope.get('scope'), row['recorded_by']['assertion'], design, issues)
        envelope['assertion'] = assertion
        observed_quantities, observed_read = envelope_text.observed_quantities(own, studies, issues, durations, text)
        if observed_quantities and 'observed' in envelope.get('scope', {}):
            scope_quantities = envelope_text.observed_scope_quantities(observed_quantities, issues)
            envelope['scope']['observed']['quantities'] = list(scope_quantities.values())
            read.extend(f'/scope/observed/quantities/{i}' for i, original in enumerate(scope_quantities)
                        if original in observed_read)
        listed = len(issues)
        times = envelope_text.time_points(own) | envelope_text.claimed_time_point(text, numbers.get('time_point'), own, issues)
        claimed = []
        by_person = 0
        stated_time = None if any(i['kind'] in ('asserted_time_point_malformed', 'time_point_not_in_result')
                                  for i in issues[listed:]) else envelope_text.asserted_time_point(text, numbers.get('time_point'))
        if isinstance(recorded_quantities, list):
            issues.extend(quantity_issues)
            stated_quantities = envelope_text.claimed_quantities(
                scope_rows, observed_quantities, issues, envelope_text.sample_totals(own),
                envelope_text.group_totals(own, studies), envelope_text.stated_roles(assertion.get('value')))
            envelope_text.unrecorded_quantities(text, stated_quantities, times, issues, effects)
            claimed = [f'/scope/asserted/quantities/{i}' for i in range(len(stated_quantities))]
            by_person = len(stated_quantities) if 'quantities' in person_numbers(person, disputed) else 0
        else:
            if recorded_quantities is not None:
                issues.append({'kind': 'asserted_quantity_malformed', 'quantity': None, 'fields': ['quantities']})
            stated_quantities, stated_read = envelope_text.asserted_quantities(text, observed_quantities, issues,
                                                                               observed_read, times)
            read.extend(f'/scope/asserted/quantities/{i}' for i in stated_read)
        reported = None if recorded_value or pooled_by else envelope_text.reported_values(
            text, [s for r in own for s in envelope_text.cited_texts(r, passage_text or {})], issues)
        if reported is not None:
            assertion['value'] = reported
            assertion.pop('uncertainty', None)
            assertion.pop('test', None)
            issues[:] = [i for i in issues if i.get('kind') != 'value_not_stated' or not _under(
                str(i.get('where')), ['/assertion/value', '/assertion/uncertainty', '/assertion/test'])]
            if 'state' not in reported:
                read.append('/assertion/value')
        time_quantities = envelope_text.stated_time_quantities(
            text, [*stated_quantities, *effects], times, [stated_time] if stated_time is not None and isinstance(envelope.get('outcome'), dict) else [])
        read.extend(f'/scope/asserted/quantities/{len(stated_quantities) + i}' for i in range(len(time_quantities)))
        cited_passages = [s for r in own for s in (*envelope_text.cited_texts(r, passage_text or {}),
                                                   *envelope_text.scope_cited_texts(studies.get(r.get('study_id')),
                                                                                    passage_text or {}))]
        stated_quantities = stated_in_sources([*stated_quantities, *time_quantities], cited_passages, issues, by_person,
                                              text)
        if stated_quantities:
            scope = envelope.setdefault('scope', {})
            scope['asserted'] = dict(scope.get('asserted') or {}, quantities=stated_quantities)
        if stated_time is not None and isinstance(envelope.get('outcome'), dict):
            envelope['outcome']['time_point'] = stated_time
            claimed.append('/outcome/time_point')
        if isinstance(envelope.get('outcome'), dict):
            sources = [s for r in own for s in (*_outcome_texts(r, values), *envelope_text.cited_texts(r, passage_text or {}))]
            found_scales = envelope_text.scales(text, sources, issues)
            if found_scales:
                envelope['outcome']['scale'] = found_scales
                read.append('/outcome/scale')
        row['anchors'] = anchor(claim.get('text'), envelope, issues)
        row['origins'] = origins(envelope, read, claimed)
        study_ids = list(dict.fromkeys((synthesis or {}).get('study_ids') or [r.get('study_id') for r in own if r.get('study_id')]))
        cited.update(study_ids)
        if study_ids:
            sent = [named_keys[s] for s in study_ids if s in named_keys]
            unnamed = [s for s in study_ids if s not in named_keys]
            lacking = [s for s in unnamed if s not in unsent and s not in shared_studies]
            if lacking:
                issues.append({'kind': 'study_without_identifier', 'study_ids': lacking})
            issues.extend({'kind': 'ambiguous_study', 'study_id': s, 'records': counted['studies'].count(s)}
                          for s in unnamed if s in shared_studies)
            issues.extend({'kind': 'study_record_not_sent', 'study_id': s, 'key': unsent[s]['key']} for s in unnamed if s in unsent)
            envelope['design'] = {'study_ids': list(dict.fromkeys(sent))} if sent else unstated(
                'unknown', 'Studies ' + ', '.join(unnamed) + ' have no study record that can be sent.')
            named.update(s for s in study_ids if s in named_keys)
        found_provenance = provenance(claim, own, synthesis, basis if from_single else None)
        if found_provenance:
            envelope['provenance'] = found_provenance
        assessments = study_assessments(study_ids, named_keys, bias, issues)
        if synthesis is not None:
            assessments.extend(synthesis_assessments(synthesis, missing, certainty))
        assessments = list({json.dumps(a, sort_keys=True): a for a in assessments}.values())
        if assessments:
            envelope['assessments'] = assessments
        shared = {key: [s for s in study_ids if named_keys.get(s) == key]
                  for key in {named_keys[s] for s in study_ids if s in named_keys}}
        issues.extend({'kind': 'studies_share_identifier', 'key': key, 'study_ids': owners}
                      for key, owners in sorted(shared.items()) if len(owners) > 1)
        reason = None if own or synthesis else 'The claim rests on no study result, so its envelope holds only what the claim records.'
        problems = [e.json_path + ': ' + e.message[:200] for e in _validator('envelope').iter_errors(envelope)]
        if problems:
            issues.append({'kind': 'envelope_not_valid', 'errors': problems[:5]})
            envelope, reason = None, 'The envelope built for this claim does not meet the 1.6 schema, so none is sent.'
        return dict(row, envelope=envelope, reason=reason, issues=issues, passages=passages(own),
                    **({'synthesis_id': synthesis.get('id')} if synthesis else {}))

    for claim in claims:
        place = occurrence(claim)
        try:
            out.append(one(claim, place))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, ArithmeticError) as error:
            out.append({'claim_id': claim.get('id'), **place, 'statement': claim.get('text'), 'envelope': None,
                        'reason': 'Canary could not build an envelope from what this claim records.',
                        'issues': [{'kind': 'envelope_not_built', 'error': f'{type(error).__name__}: {str(error)[:200]}'}],
                        'passages': {}})
    pending = list(named)
    while pending:
        for link in _rows(studies[pending.pop()].get('shared_with')):
            target = link.get('study_id')
            if target in records and target not in named:
                named.add(target)
                pending.append(target)
    return out, [records[s] for s in studies if s in named], [unsent[s] for s in studies if s in unsent and s in cited]


class SchemaUnknown(ValueError):
    """A retained run whose null fields cannot be read: its sealed manifest is missing or unreadable, or records no
    answer while its inventory is not a list or the SHA-256 of its investigation-schema.json is not text or matches no
    schema file Canary has written."""


def null_applies(workspace: Path) -> bool:
    """Whether a null field of the run means it does not apply, as sealing recorded it in the bundle. A bundle sealed
    before the record reads it from the run's investigation-schema.json, or, once retention removed that file, from
    the SHA-256 its sealed inventory holds, matched against every schema file Canary has written: a released schema
    records why a field has no value, and any other does not count. A retained run whose sealed manifest or inventory
    cannot be read, or whose hash is not text or matches none, raises SchemaUnknown rather than guess."""
    from . import compact_bundle
    from .coverage_protocol import INVESTIGATION_SCHEMA_FILES, INVESTIGATION_SCHEMAS
    from .research_bundle import started_with_field_states
    workspace = Path(workspace)
    if not compact_bundle.exists(workspace):
        try:
            sealed = json.loads((workspace / 'bundle.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            sealed = None
        recorded = sealed.get('null_applies') if isinstance(sealed, dict) else None
        return recorded if isinstance(recorded, bool) else started_with_field_states(workspace)
    kept = compact_bundle.sealed_manifest_text(workspace)
    try:
        sealed = None if kept is None else json.loads(kept)
    except (TypeError, ValueError):
        sealed = None
    if isinstance(sealed, dict) and isinstance(sealed.get('null_applies'), bool):
        return sealed['null_applies']
    if not isinstance(sealed, dict) or not isinstance(sealed.get('artifacts'), list):
        raise SchemaUnknown('The retained contribution carries no readable sealed bundle manifest and inventory, so '
                            'Canary cannot tell whether its null fields mean the field does not apply.')
    record = next((a for a in sealed['artifacts']
                   if isinstance(a, dict) and a.get('path') == 'investigation-schema.json'), None)
    if record is None:
        return False
    if not isinstance(record.get('sha256'), str) or record['sha256'] not in INVESTIGATION_SCHEMA_FILES:
        found = str(record.get('sha256'))[:64]
        raise SchemaUnknown(f"The run's investigation-schema.json (SHA-256 {found}) matches no schema file Canary "
                            'has written, so Canary cannot tell whether its null fields mean the field does not apply.')
    return INVESTIGATION_SCHEMA_FILES[record['sha256']] in INVESTIGATION_SCHEMAS


def edition(answer: Record, workspace) -> Record:
    """The contribution edition the envelopes were built from, by number and SHA-256."""
    import hashlib

    from .contribution_editions import sealed_bytes
    found = answer.get('contribution_edition') if isinstance(answer.get('contribution_edition'), dict) else None
    if found:
        return {'number': found['number'], 'sha256': found['sha256']}
    try:
        return {'number': 1, 'sha256': hashlib.sha256(sealed_bytes(workspace)).hexdigest()}
    except (ValueError, KeyError, TypeError, OSError) as error:
        return {'number': None, 'sha256': None, 'reason': 'The run has no sealed contribution: ' + str(error)[:200]}


def read(view: Record, workspace, entries: list[Record], ledger: Record | None, last_entry: str | None, *,
         store=None, editions: list[Record] | None = None) -> Record:
    """Every claim of a finished run with its 1.6 envelope or why it has none, built from the latest contribution
    edition and the decided assessments, with the edition's number and SHA-256."""
    from . import assessments, certainty, missing_results
    from .contribution_editions import annotate
    from .measurement import passage_texts
    answer = view.get('answer') if isinstance(view.get('answer'), dict) else {}
    answer = annotate(answer, workspace, store=store, rows=editions)
    shown = dict(view, answer=answer)
    bias = assessments.review(answer, entries, ledger, last_entry)
    gaps = missing_results.review(answer, entries, last_entry)
    rated = certainty.read(shown, entries, ledger, last_entry)
    claims, studies, unsent = build(answer, null_applies=null_applies(workspace), bias=bias, missing=gaps, certainty=rated,
                            decided=decided_envelopes(entries),
                            passage_text={i: p['text'] for i, p in passage_texts(workspace, view).items()})
    known = {c['claim_id'] for c in claims}
    unattached = [{'claim_id': claim, 'entry_id': found['entry_id']} for claim, found in decided_envelopes(entries).items()
                  if claim not in known]
    from .sealed_envelopes import PROTOCOL
    return {'protocol': PROTOCOL, 'edition': edition(answer, workspace), 'last_entry': last_entry, 'claims': claims,
            'studies': studies, 'studies_not_sent': unsent, 'unattached': unattached,
            'counts': {'claims': len(claims), 'with_envelope': sum(c['envelope'] is not None for c in claims),
                       'with_issues': sum(bool(c['issues']) for c in claims),
                       'values': sum(c.get('anchors', {}).get('values', 0) for c in claims),
                       'values_without_span': sum(c.get('anchors', {}).get('values', 0) - c.get('anchors', {}).get('anchored', 0)
                                                  for c in claims)}}
