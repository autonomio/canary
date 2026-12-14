"""PRISMA checklist answers taken from what Canary itself records: its searches, roles, study table and syntheses."""
from collections.abc import Sequence

from . import effect_sizes

from .methods import UNEVALUATED
from .methods_automation import EARLIER_RESEARCH_LABELS, ROLES
from .review_history import subject_id
from .source_adapters import LABELS, NAMES, ldh_date_restricted
from .study_table import PRECISION_PARTS, STATE_WORDS, describe_precision, field_state, typed_precision

SOURCES = {'openalex': 'OpenAlex', 'local_text': 'Local text library', **LABELS}

Answer = tuple[str, list[dict]]


def _rows(value: object) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _indexed(value: object) -> list[tuple[int, dict]]:
    return [(index, row) for index, row in enumerate(value) if isinstance(row, dict)] if isinstance(value, list) else []


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _key(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and any(character.isalnum() for character in value) else None


def _passage(text: str, *evidence: str) -> dict:
    return dict(text=text, evidence=list(evidence), supplier='run')


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 'es' if word.endswith('ch') else 's'}"


def label(source: object) -> str:
    """The name a reader knows a search source by."""
    return SOURCES.get(source, source) if isinstance(source, str) and source else 'Source unknown'


def searches(view: dict, appendix: dict | None) -> dict[str, Answer]:
    """Item 6: the date each source was last searched, the registers searched, and any citation search."""
    if appendix is None or not isinstance(appendix.get('searches'), list):
        return {}
    attempted = [(index, row) for index, row in enumerate(appendix['searches']) if isinstance(row, dict) and row.get('attempted')]
    by_source: dict[str, list[tuple[int, dict]]] = {}
    for index, row in attempted:
        by_source.setdefault(_key(row.get('source')) or '', []).append((index, row))
    lines, evidence, undated = [], [], []
    for source, found in by_source.items():
        dated = [(row['last_search'], index) for index, row in found if _text(row.get('last_search'))]
        if dated:
            last, index = max(dated)
            lines.append(f"{label(source)}: last searched {last[:10]} ({_plural(len(found), 'recorded search')}).")
            evidence.append(f'/methods/searches/{index}')
        else:
            undated.append(label(source))
            lines.append(f"{label(source)}: {_plural(len(found), 'recorded search')}, with no recorded date.")
    answers = ({'6:1': ('partial' if undated else 'complete', [_passage('\n'.join(lines), *(evidence or ['/methods/searches']))])}
               if attempted else {'6:1': ('missing', [_passage('The saved review records no search that was run.', '/methods/searches')])})
    registers = [source for source in by_source if source in NAMES]
    if registers:
        lines = []
        for source in registers:
            dates = sorted(row['last_search'][:10] for _, row in by_source[source] if _text(row.get('last_search')))
            when = f', last on {dates[-1]}' if dates else ', with no recorded date'
            dated_query = source == 'legaldatahunter' and any(ldh_date_restricted(row.get('search')) for _, row in by_source[source])
            restriction = ('Some searches limit documents by date; the dates are in the recorded queries.' if dated_query
                           else 'No date restriction is recorded.')
            lines.append(f"{label(source)}: {_plural(len(by_source[source]), 'search')}{when}. {restriction}")
        answers['6:3'] = ('partial', [_passage('\n'.join(lines), *(f'/methods/searches/{index}' for source in registers
                                                                       for index, _ in by_source[source]))])
    leads = _dict(view.get('coverage')).get('citation_leads')
    if isinstance(leads, dict) and isinstance(leads.get('anchors'), list):
        anchors = [str(a) for a in leads['anchors'] if a]
        cited = {str(r.get('id')): _dict(r.get('paper')) for r in _rows(_dict(view.get('answer')).get('references'))}
        named = [f"{a}: {_text(cited[a].get('title')) or 'title not recorded'}" if a in cited else a for a in anchors]
        ranked = _text(leads.get('ranked_at'))
        text = ['Citation search over the reference lists of the OpenAlex records the searches returned, '
                + (f'ranked {ranked[:10]}.' if ranked else 'ranked on an unrecorded date.'),
                f"Records examined: {leads.get('openalex_works', 'not recorded')}; with reference lists: "
                f"{leads.get('works_with_references', 'not recorded')}.",
                'Reports it started from: ' + ('; '.join(named) if named else 'none recorded') + '.']
        complete = bool(anchors) and all(a in cited and _text(cited[a].get('title')) for a in anchors) and ranked is not None
        answers['6:8'] = ('complete' if complete else 'partial', [_passage('\n'.join(text), '/coverage/citation_leads')])
    return answers


def _entries(appendix: dict, title: str) -> list[tuple[str, dict]]:
    for number, section in _indexed(appendix.get('sections')):
        if section.get('title') == title:
            return [(f'/methods/sections/{number}/entries/{index}', entry) for index, entry in _indexed(section.get('entries'))
                    if _text(entry.get('label')) and _text(entry.get('text'))]
    return []


def _recorded(entry: tuple[str, dict] | None) -> bool:
    return entry is not None and not entry[1]['text'].startswith('No ')


def _step(entries: list[tuple[str, dict]], name: str) -> tuple[str, dict] | None:
    return next((found for found in entries if found[1]['label'] == name), None)


def _history(entries: list[tuple[str, dict]], name: str) -> list[tuple[str, dict]]:
    return [found for found in entries if found[1]['label'].startswith(name + ' · ')]


def _screened_by_people(entries: Sequence[dict]) -> bool:
    subjects: dict[str, str] = {}
    for row in entries:
        subject = subjects[row['id']] = subject_id(row, subjects.get(row.get('replaces') or '', row['id']))
        decision = _dict(row.get('decision'))
        if (subject.partition(':')[0] in ('screening', 'full-report') and decision.get('status') in ('accepted', 'modified')
                and _dict(decision.get('decided_by')).get('kind') == 'person'):
            return True
    return False


def selection(appendix: dict | None, entries: Sequence[dict] = ()) -> dict[str, Answer]:
    """Items 8 and 9: who screened and extracted, and the language model that did so with its evaluation."""
    if appendix is None:
        return {}
    roles = _entries(appendix, 'Reviewer roles')
    answers: dict[str, Answer] = {}
    screening = [_step(roles, 'Screening'), _step(roles, 'Screening sessions'), _step(roles, 'Full-report check')]
    shown = [found for found in screening if found is not None] + _history(roles, 'Screening') + _history(roles, 'Full-report check')
    if shown:
        lines = [f"{entry['label']}: {entry['text']}" for _, entry in shown]
        evidence = [path for path, _ in shown]
        disagreeing = _dict(_dict(appendix.get('flow')).get('screening')).get('disagreeing')
        if type(disagreeing) is int:
            lines.append(f'Records whose current screening decisions disagree: {disagreeing}. '
                         'A record with disagreeing decisions has no final decision until one is resolved.')
            evidence.append('/methods/flow/screening/disagreeing')
        status = ('complete' if all(_recorded(found) for found in screening) and type(disagreeing) is int else
                  'partial' if any(_recorded(found) for found in shown) else 'missing')
        answers['8:1'] = (status, [_passage('\n'.join(lines), *evidence)])
    extraction = [found for found in [_step(roles, 'Data extraction')] if found is not None] + _history(roles, 'Data extraction')
    if extraction:
        answers['9:1'] = ('complete' if _recorded(_step(roles, 'Data extraction')) else
                          'partial' if any(_recorded(found) for found in extraction) else 'missing',
                          [_passage('\n'.join(f"{entry['label']}: {entry['text']}" for _, entry in extraction),
                                    *(path for path, _ in extraction))])
    research = next((found for found in _entries(appendix, 'Automation and checks')
                     if found[1]['label'].startswith((ROLES['research'], *EARLIER_RESEARCH_LABELS))), None)
    if research is None:
        return answers
    path, entry = research
    lines = entry['text'].split('\n')
    setting = [line for line in lines if line.startswith(('Tool: ', 'Version: ', 'Model: ', 'Reasoning effort: ', 'Prompt template SHA-256: '))]
    tested = [line for line in lines if line.startswith(('Evaluated in ', UNEVALUATED))]
    decided = [line for line in lines if line.startswith('Software made ')]
    excluded = _dict(_dict(_dict(appendix.get('flow')).get('screening')).get('excluded_by'))
    by_software = sum(count for actor, count in excluded.items() if actor != 'person' and type(count) is int)
    evidence = [path, *(['/methods/flow/screening/excluded_by'] if excluded else [])]
    if setting and decided:
        lead = ('A language model screened alongside people, whose decisions 8:1 lists: ' if _screened_by_people(entries)
                else 'A language model replaced a single screener: ')
        text = [lead + decided[0], *setting,
                *([f'Records it excluded at screening: {by_software}.'] if excluded else []), *tested]
        named = all(any(line.startswith(prefix) and line[len(prefix):].strip().lower() not in ('', 'not recorded') for line in setting)
                    for prefix in ('Tool: ', 'Version: ', 'Model: '))
        answers['8:5'] = ('complete' if named and tested else 'partial', [_passage('\n'.join(text), *evidence)])
        text = ['The same language model collected the data: ' + decided[0], *setting,
                'Canary prompts the model with the template above; it does not train it.', *tested]
        answers['9:3'] = ('complete' if named and tested else 'partial', [_passage('\n'.join(text), path)])
    return answers


CHARACTERISTICS = {'design': 'design', 'setting': 'setting', 'population': 'population', 'sample_size': 'sample size',
                   'follow_up': 'follow-up', 'funding': 'funding'}


def _reported(value: object) -> bool:
    return isinstance(value, dict) and _text(value.get('value')) is not None


def variables(view: dict) -> dict[str, Answer]:
    """Item 10b:1: the study characteristics and the protocol's other variables Canary sought for every study."""
    graph = _dict(view.get('answer'))
    studies = _rows(graph.get('studies'))
    planned = _dict(view.get('query_net')).get('other_variables')
    named = [name for name in map(_text, planned if isinstance(planned, list) else []) if name]
    if not studies and not named:
        return {}
    lines, evidence = [], []
    if studies:
        found = [f"{label} ({sum(_reported(_dict(s.get('characteristics')).get(key)) for s in studies)})"
                 for key, label in CHARACTERISTICS.items()]
        lines.append(f'Study characteristics sought for each of the {len(studies)} studies, with the number reporting each: '
                     + ', '.join(found) + '.')
        evidence.append('/answer/studies')
    if named:
        reported = {name: sum(any(v.get('name') == name and _reported(v.get('value')) for v in _rows(s.get('planned_variables')))
                              for s in studies) for name in named}
        lines.append('Other variables the protocol names: ' + '; '.join(
            f'{name} ({reported[name]})' if studies else name for name in named) + '.')
        lines.append('The protocol names these variables without defining them.')
        evidence.append('/query_net/other_variables')
    return {'10b:1': ('partial', [_passage('\n'.join(lines), *evidence)])}


def _stated(value: object) -> str | None:
    """A value's text, or the words for the state it records instead, such as measured but not reported."""
    return _said(value) or (STATE_WORDS[field_state(value)] if field_state(value) else None)


def _said(value: object) -> str | None:
    found = (_text(value.get('value')) or _text(value.get('text'))) if isinstance(value, dict) else _text(value)
    return _text(found.rstrip('.')) if found else None


def _latest_outcomes(graph: dict) -> list[tuple[int, dict]]:
    latest: dict[str, tuple[int, dict]] = {}
    def version(outcome: dict) -> int:
        number = outcome.get('protocol_version_number')
        return number if type(number) is int else -1
    for index, outcome in _indexed(graph.get('protocol_outcomes')):
        name = _text(outcome.get('name'))
        if name and (name not in latest or version(outcome) >= version(latest[name][1])):
            latest[name] = (index, outcome)
    return list(latest.values())


def effect_measures(view: dict) -> dict[str, Answer]:
    """Item 12:1: the effect measure the protocol defines for each outcome and the one each synthesis used."""
    graph = _dict(view.get('answer'))
    planned = _latest_outcomes(graph)
    syntheses = _indexed(graph.get('syntheses'))
    if not planned and not syntheses:
        return {}
    lines, evidence = [], []
    for index, outcome in planned:
        measure = _said(outcome.get('effect_measure'))
        lines.append(f"Protocol · {outcome['name']}: {measure or 'no effect measure defined'}.")
        evidence.append(f'/answer/protocol_outcomes/{index}')
    used = 0
    for index, synthesis in syntheses:
        measure = _said(synthesis.get('effect_measure'))
        used += measure is not None
        name = ' · '.join(filter(None, [_text(synthesis.get('id')), _text(synthesis.get('outcome'))])) or f'Synthesis {index + 1}'
        lines.append(f"Synthesis {name}: {measure or 'no effect measure recorded'}.")
        if measure:
            evidence.append(f'/answer/syntheses/{index}/effect_measure')
        else:
            evidence.append(f'/answer/syntheses/{index}')
    if not syntheses:
        lines.append('No synthesis was recorded, so no effect measure used in one can be given.')
    measured = {_text(synthesis.get('outcome')) for _, synthesis in syntheses if _said(synthesis.get('effect_measure'))}
    defined = all(_said(outcome.get('effect_measure')) or outcome['name'] in measured for _, outcome in planned)
    status = 'complete' if syntheses and used == len(syntheses) and defined else 'partial'
    return {'12:1': (status, [_passage('\n'.join(lines), *evidence)])}


MODELS = {'inverse_variance_fixed': 'fixed-effect, inverse-variance', 'dersimonian_laird_random': 'random-effects, inverse-variance'}
HETEROGENEITY = (('q', "Cochran's Q"), ('i2', 'I²'), ('tau2', 'τ²'))
SWIM = {'summary_of_effects': 'summary of effect estimates', 'combined_p_values': 'combined P values',
        'vote_counting_direction': 'vote counting based on the direction of effect'}


def _named(index: int, synthesis: dict) -> str:
    return ' · '.join(filter(None, [_text(synthesis.get('id')), _text(synthesis.get('outcome'))])) or f'Synthesis {index + 1}'


def _per_synthesis(key: str, syntheses: list[tuple[int, dict]], read, missing: str, done=None) -> Answer | None:
    if not syntheses:
        return None
    lines, evidence, found = [], [], 0
    for index, synthesis in syntheses:
        value = read(synthesis)
        found += value is not None
        lines.append(f'{_named(index, synthesis)}: {value if value is not None else missing}')
        evidence.append(f'/answer/syntheses/{index}' + (f'/{key}' if value is not None and key else ''))
    return ('complete' if found == len(syntheses) else 'partial' if found else 'missing',
            [_passage('\n'.join(lines), *evidence)])


def _statistical(graph: dict, syntheses: list[tuple[int, dict]]) -> list[tuple[str, str, dict]]:
    found = []
    for index, synthesis in syntheses:
        if isinstance(synthesis.get('statistics'), dict):
            found.append((f'{_named(index, synthesis)}, computed in the review', f'/answer/syntheses/{index}/statistics',
                          synthesis['statistics']))
    named: dict[str, list[str]] = {}
    for index, synthesis in syntheses:
        if _text(synthesis.get('id')):
            named.setdefault(synthesis['id'].strip(), []).append(_named(index, synthesis))
    for index, record in _indexed(graph.get('analysis_imports')):
        target = named.get(_text(record.get('synthesis_id')) or '')
        if not target:
            continue
        label = target[0] if len(target) == 1 else f"{record['synthesis_id'].strip()} (an ID {len(target)} syntheses share)"
        found.append((f"{label}, imported analysis {_text(record.get('id')) or index + 1}", f'/answer/analysis_imports/{index}', record))
    return found


def synthesis_methods(view: dict) -> dict[str, Answer]:
    """Item 13: how studies were grouped, data prepared and shown, and how each synthesis was computed or summarised."""
    graph = _dict(view.get('answer'))
    syntheses = _indexed(graph.get('syntheses'))
    answers: dict[str, Answer] = {}

    def grouping(synthesis):
        found = _dict(synthesis.get('grouping'))
        decision, reason = _text(found.get('decision')), _said(found.get('reason'))
        if not decision or not reason:
            return None
        apart = [str(x) for x in found.get('kept_apart_from') or [] if x] if isinstance(found.get('kept_apart_from'), list) else []
        return (f"{'Combined' if decision == 'combined' else 'Kept separate'}. Reason: {reason}."
                + (f" Kept apart from {', '.join(apart)}." if apart else ''))

    def method(synthesis):
        found = _dict(synthesis.get('method'))
        described = _said(found.get('description'))
        statistics = _dict(synthesis.get('statistics'))
        why = _said(statistics.get('rationale')) or _said(_dict(synthesis.get('grouping')).get('reason'))
        return f'{described}. Why: {why}.' if described and why else None

    for key, field, read, missing in (
            ('13a:1', 'grouping', grouping, 'no grouping decision with a reason was recorded.'),
            ('13b:1', 'missing_values', lambda s: _said(s.get('missing_values')) and f"{_said(s.get('missing_values'))}.",
             'no handling of missing or converted values was recorded.'),
            ('13c:1', 'display', lambda s: _said(s.get('display')) and f"{_said(s.get('display'))}.", 'no display was recorded.'),
            ('13d:11', 'method', method, 'no account of how the results were brought together, with a reason, was recorded.')):
        found = _per_synthesis(field, syntheses, read, missing)
        if found:
            answers[key] = found
    if '13c:1' in answers:
        shown = answers['13c:1'][1][0]
        answers['13c:2'] = ('partial', [_passage(shown['text'] + '\nEach synthesis records one display; the record does not '
                                                 'separate graphical from tabular display. Canary draws no plot of its own.',
                                                 *shown['evidence'])])
        if _rows(graph.get('study_results')):
            shown['text'] += '\nCanary also lists every result in its study table, with the passage each value came from.'
            shown['evidence'].append('/answer/study_results')
    in_words = [(i, s) for i, s in syntheses if _dict(s.get('method')).get('kind') in ('swim', 'narrative')]

    def summary(synthesis):
        swim = _dict(synthesis.get('swim'))
        technique = SWIM.get(_key(swim.get('technique')))
        parts = [f'Synthesis without meta-analysis by {technique}.' if technique else None,
                 _said(swim.get('prioritisation')) and f"Prioritised: {_said(swim.get('prioritisation'))}.",
                 _said(swim.get('limitations')) and f"Limitations: {_said(swim.get('limitations'))}."]
        return ' '.join(p for p in parts if p) if all(parts) else None
    found = _per_synthesis('swim', in_words, summary, 'no technique, prioritisation and limitations were all recorded.')
    if found:
        answers['13d:2'] = found
    computed = _statistical(graph, syntheses)
    if not computed:
        return answers
    software, models, kinds, spread, random = [], [], [], [], []
    for name, path, record in computed:
        version = _text(record.get('software_version'))
        software.append((f"{name}: {_text(record.get('software'))}" + (f' {version}' if version else ', version not recorded')
                         if _text(record.get('software')) else f'{name}: software not recorded', path, bool(_text(record.get('software')) and version)))
        analyses = _rows(record.get('analyses'))
        named = [MODELS.get(_key(a.get('model')) or '', 'another model') for a in analyses]
        rationale = _said(record.get('rationale'))
        models.append((f"{name}: {', '.join(named) or 'no model recorded'}." + (f' Rationale: {rationale}.' if rationale else ' No rationale recorded.'),
                       path, bool(analyses) and rationale is not None))
        kinds.append((f"{name}: " + (', '.join(sorted({'inverse-variance' if _key(a.get('model')) in MODELS else 'not recorded' for a in analyses}))
                                     or 'not recorded') + '.', path, bool(analyses) and all(_key(a.get('model')) in MODELS for a in analyses)))
        measures = [label for key, label in HETEROGENEITY if any(isinstance(a.get(key), (int, float)) and not isinstance(a.get(key), bool)
                                                               for a in analyses)]
        spread.append((f"{name}: {', '.join(measures)}." if measures else f'{name}: no heterogeneity measure recorded.', path, bool(measures)))
        if any(a.get('model') == 'dersimonian_laird_random' for a in analyses):
            random.append(path)
    for key, rows in (('13d:1', software), ('13d:3', models), ('13d:4', kinds), ('13d:5', spread)):
        status = 'complete' if all(ok for *_, ok in rows) else 'partial' if any(ok for *_, ok in rows) else 'missing'
        answers[key] = (status, [_passage('\n'.join(text for text, _, _ in rows), *dict.fromkeys(path for _, path, _ in rows))])
    if random:
        answers['13d:6'] = ('complete', [_passage('Between-study variance estimated by the DerSimonian and Laird method.',
                                                  *dict.fromkeys(random))])
    return answers


UNKNOWN = ('not known', 'unknown', 'at least', 'at most')


def record_flow(appendix: dict | None) -> dict[str, Answer]:
    """Item 16: the record flow's counts, who excluded records, and each report excluded after full-text review with its reason."""
    if appendix is None:
        return {}
    answers: dict[str, Answer] = {}
    flow = _dict(appendix.get('flow'))
    table = _rows(flow.get('table'))
    excluded = _rows(_dict(appendix.get('records')).get('excluded_after_reading'))
    if table:
        lines = [f"Template: {flow['template']}."] if _text(flow.get('template')) else []
        lines += [f"{row.get('stage')} · {row.get('label')}: {row.get('value')}" for row in table]
        differences = [str(d) for d in flow.get('differences') or [] if d] if isinstance(flow.get('differences'), list) else []
        evidence = ['/methods/flow/table']
        if differences:
            lines.append('The stages disagree, so the flow is a draft: ' + '; '.join(differences))
            evidence.append('/methods/flow/differences')
        if excluded:
            lines.append(f'The reason for each of the {len(excluded)} reports excluded after full-text review is given under 16b.')
        unknown = any(any(word in str(row.get('value')).lower() for word in UNKNOWN) for row in table)
        answers['16a:1'] = ('partial' if differences or unknown else 'complete', [_passage('\n'.join(lines), *evidence)])
    screening = _dict(flow.get('screening'))
    by = screening.get('excluded_by') if isinstance(screening.get('excluded_by'), dict) else None
    if by is not None:
        people = by.get('person') if type(by.get('person')) is int else 0
        software = sum(count for actor, count in by.items() if actor != 'person' and type(count) is int)
        lines = [f'Excluded at screening: {people} by people, {software} by the research session.']
        evidence = ['/methods/flow/screening/excluded_by']
        if excluded:
            people = sum(1 for row in excluded if _text(row.get('decided_by')) and not row['decided_by'].startswith('software '))
            software = sum(1 for row in excluded if _text(row.get('decided_by')) and row['decided_by'].startswith('software '))
            lines.append(f'Excluded after full-text review: {people} by people, {software} by other software, '
                         f'{len(excluded) - people - software} by the research session.')
            evidence.append('/methods/records/excluded_after_reading')
        answers['16a:3'] = ('complete', [_passage('\n'.join(lines), *evidence)])
    if isinstance(appendix.get('records'), dict) and isinstance(appendix['records'].get('excluded_after_reading'), list):
        lines = [f"{_text(row.get('citation')) or _text(row.get('id')) or 'Unidentified report'}: "
                 f"{_said(row.get('reason')) or 'no reason recorded'}."
                 + (f" Decided by {row['decided_by']}." if _text(row.get('decided_by')) else ' Decided by the research session.')
                 for row in excluded]
        answers['16b:1'] = (('complete' if all(_said(row.get('reason')) for row in excluded) else 'partial') if excluded else 'complete',
                            [_passage('\n'.join(lines) or 'No report was excluded after full-text review.',
                                      '/methods/records/excluded_after_reading')])
    return answers


REPORT_KINDS = {'registration': 'registration', 'protocol': 'protocol', 'interim': 'interim report', 'primary': 'primary report',
                'follow_up': 'follow-up report', 'secondary_analysis': 'secondary analysis', 'other': 'other report'}
VALUES = ('estimate', 'precision')


def _status(found: int, total: int) -> str:
    return 'complete' if found == total else 'partial' if found else 'missing'


def _result_name(result: dict) -> str:
    outcome = _dict(result.get('outcome'))
    named = _text(outcome.get('name')) or _text(result.get('outcome'))
    return ' · '.join(filter(None, [_text(result.get('id')) or 'Unnamed result', _text(result.get('study_id')), named]))


def _group_statistics(index: int, result: dict) -> tuple[str, list[str], bool]:
    """A result's summary statistics for each group, the paths it cites and whether every group has what its outcome
    needs: a value and a size, events in place of the value for a binary result that records them, and for a continuous
    outcome a standard deviation too."""
    found = _dict(result.get('outcome_result'))
    groups = _indexed(found.get('groups'))
    measure = _said(found.get('effect_measure'))
    kind = found.get('outcome_kind')
    continuous = kind == 'continuous' if kind in ('binary', 'continuous') else effect_sizes.continuous(measure) or (
        not effect_sizes.counted(measure) and any(_said(_dict(g).get('standard_deviation')) for _, g in groups))
    counted = not continuous and (kind == 'binary' or any(
        _said(_dict(g).get('events')) or field_state(_dict(g).get('events')) for _, g in groups))
    needed = ('value', 'standard_deviation', 'denominator') if continuous else ('events', 'denominator') if counted \
        else ('value', 'denominator')
    labels = {'value': 'mean' if continuous else 'proportion' if counted else 'value', 'events': 'events',
              'standard_deviation': 'SD', 'denominator': 'n'}
    keys = ('events', 'value', 'standard_deviation', 'denominator') if counted else ('value', 'standard_deviation', 'denominator')
    parts, evidence, complete = [], [], bool(groups)
    for g, group in groups:
        said = {key: _said(group.get(key)) for key in keys}
        states = {key: field_state(group.get(key)) for key in said}
        complete = complete and all(said[key] for key in needed)
        stated = [f"{labels[key]} {said[key] or STATE_WORDS[states[key]]}" for key in keys if said[key] or states[key]]
        missing = [labels[key] for key in needed if not said[key] and not states[key]]
        parts.append(f"{_text(group.get('group_id')) or 'unnamed group'} " + ', '.join(
            stated + ([f"{', '.join(missing[:-1]) + ' and ' + missing[-1] if len(missing) > 1 else missing[0]} not recorded"]
                      if missing else [])))
        evidence.extend(f'/answer/study_results/{index}/outcome_result/groups/{g}/{key}' for key in said if said[key] or states[key])
    text = f"{_result_name(result)}: " + ('; '.join(parts) if parts else 'no group statistics recorded') + '.'
    return text, evidence, complete


def studies_and_results(view: dict) -> dict[str, Answer]:
    """Items 17:1 and 19: each included study's citation, and each result's group statistics, estimate, precision, source
    and any computed value."""
    graph = _dict(view.get('answer'))
    answers: dict[str, Answer] = {}
    studies = _rows(graph.get('studies'))
    if studies:
        cited = [(s, _text(s.get('citation'))) for s in studies]
        answers['17:1'] = (_status(sum(c is not None for _, c in cited), len(cited)), [_passage('\n'.join(
            f"{_text(s.get('id')) or 'Unnamed study'}: {c or 'no citation recorded'}" for s, c in cited), '/answer/studies')])
    results = _indexed(graph.get('study_results'))
    if not results:
        return answers
    statistics = [_group_statistics(index, result) for index, result in results]
    answers['19:1'] = (_status(sum(done for _, _, done in statistics), len(results)), [_passage(
        '\n'.join(text for text, _, _ in statistics), *([e for _, cited, _ in statistics for e in cited] or ['/answer/study_results']))])
    lines: list[str] = []
    evidence: list[str] = []
    complete = 0
    for index, result in results:
        found = _dict(result.get('outcome_result'))
        precision = found.get('precision')
        values = {'estimate': _stated(found.get('estimate')), 'precision': describe_precision(precision)}
        complete += bool(_said(found.get('estimate'))) and bool(values['precision'])
        lines.append(f"{_result_name(result)}: estimate {values['estimate'] or 'not recorded'}; "
                     f"precision {values['precision'] or 'not recorded'}.")
        place = f'/answer/study_results/{index}/outcome_result'
        evidence.extend(f'{place}/{key}' for key in VALUES if values[key] and not (key == 'precision' and typed_precision(precision)))
        if values['precision'] and typed_precision(precision):
            evidence.extend(f'{place}/precision/{part}' for part in PRECISION_PARTS
                            if _said(precision.get(part)) or field_state(precision.get(part)))
    answers['19:2'] = (_status(complete, len(results)), [_passage('\n'.join(lines), *(evidence or ['/answer/study_results']))])
    kinds: dict[tuple[str | None, str | None], str | None] = {}
    for study in studies:
        for report in _rows(study.get('reports')):
            kinds.setdefault((_text(study.get('id')), _key(report.get('reference_id'))), _key(report.get('kind')))
    lines, sourced = [], 0
    for index, result in results:
        references = [str(r) for r in result.get('reference_ids') or [] if r] if isinstance(result.get('reference_ids'), list) else []
        if not references and _text(result.get('source_id')):
            references = [result['source_id']]
        own = _text(result.get('study_id'))
        described = ', '.join(f"{r} ({REPORT_KINDS.get(kinds.get((own, r)) or '', 'report')})" for r in references)
        secondary = result.get('result_type') == 'secondary_report'
        if secondary and not described:
            described = _said(result.get('version_or_cohort_note')) or ''
        sourced += bool(described)
        lead = 'taken from another publication: ' if secondary else 'from '
        lines.append(f"{_result_name(result)}: " + (lead + described if described else 'no source recorded') + '.')
    answers['19:4'] = (_status(sourced, len(results)), [_passage('\n'.join(lines), '/answer/study_results')])
    computed, evidence, explained, reported, unknown = [], [], 0, 0, []
    for index, result in results:
        found = _dict(result.get('outcome_result'))
        places = [(key, found.get(key)) for key in VALUES]
        places += [(f'groups/{g}/{key}', group.get(key)) for g, group in _indexed(found.get('groups')) for key in ('value', 'events', 'standard_deviation', 'denominator')]
        for key, value in places:
            if not isinstance(value, dict) or _said(value) is None:
                continue
            origin = value.get('origin')
            if origin == 'calculated':
                calculation = _dict(value.get('calculation'))
                formula = _said(calculation.get('formula'))
                explained += formula is not None
                computed.append(f"{_result_name(result)}, {key.replace('/', ' ')}: {_said(value)}"
                                + (f', computed as {formula}.' if formula else ', computed by a method not recorded.'))
                evidence.append(f'/answer/study_results/{index}/outcome_result/{key}')
            elif origin == 'reported':
                reported += 1
            else:
                unknown.append(f'/answer/study_results/{index}/outcome_result/{key}')
    lines = list(computed)
    if unknown:
        lines.append('1 recorded value has no recorded origin, so whether it was reported or computed is unknown.'
                     if len(unknown) == 1 else f'{len(unknown):,} recorded values have no recorded origin, so whether they '
                     'were reported or computed is unknown.')
        evidence.extend(unknown)
    if not computed and not unknown:
        lines.append('Every recorded value is reported by its source; none was computed.' if reported
                     else 'The saved review records no value whose origin could be given.')
    status = ('complete' if explained == len(computed) and not unknown and (computed or reported) else
              'missing' if not computed and not reported and not unknown else 'partial')
    answers['19:5'] = (status, [_passage('\n'.join(lines), *(evidence or ['/answer/study_results']))])
    return answers


def _number(value: object) -> str | None:
    from .meta_analysis import usable
    return (value if isinstance(value, str) else f'{value:g}') if usable(value) else None


def _rows_answer(rows: list[tuple[str, str, bool]]) -> Answer:
    return (_status(sum(ok for *_, ok in rows), len(rows)),
            [_passage('\n'.join(text for text, _, _ in rows), *dict.fromkeys(path for _, path, _ in rows))])


def synthesis_results(view: dict) -> dict[str, Answer]:
    """Item 20: the studies and their characteristics behind each synthesis, and each synthesis's result and direction."""
    graph = _dict(view.get('answer'))
    syntheses = _indexed(graph.get('syntheses'))
    if not syntheses:
        return {}
    answers: dict[str, Answer] = {}
    cited: dict[str | None, str | None] = {}
    for study in _rows(graph.get('studies')):
        cited.setdefault(_text(study.get('id')), _text(study.get('citation')))
    explained, contributing, direction, summarised = [], [], [], []
    for index, synthesis in syntheses:
        name, path = _named(index, synthesis), f'/answer/syntheses/{index}'
        explanation = _dict(synthesis.get('explanation'))
        differences, design = _said(explanation.get('differences')), _said(explanation.get('design_and_bias'))
        explained.append((f'{name}: ' + ' '.join(filter(None, [differences and f'Differences: {differences}.',
                                                              design and f'Design and risk of bias: {design}.']))
                          if differences or design else f'{name}: no summary of the studies was recorded.',
                          path + '/explanation' if explanation else path, bool(differences and design)))
        studies = [str(i) for i in synthesis.get('study_ids') or [] if i] if isinstance(synthesis.get('study_ids'), list) else []
        contributing.append((f'{name}: ' + ('; '.join(f'{i} ({cited[i]})' if cited.get(i) else i for i in studies) if studies
                                            else 'no contributing study was recorded') + '.',
                             path + '/study_ids' if studies else path, bool(studies)))
        statistics = _dict(synthesis.get('statistics'))
        said = _said(statistics.get('direction')) or _said(explanation.get('direction'))
        direction.append((f'{name}: {said}.' if said else f'{name}: no direction of effect was recorded.',
                          path + ('/statistics' if _said(statistics.get('direction')) else '/explanation' if said else ''), bool(said)))
        if _dict(synthesis.get('method')).get('kind') in ('swim', 'narrative'):
            size = _said(explanation.get('size'))
            summarised.append((f"{name}: {said or 'no direction recorded'}. " + (f'Size: {size}. ' if size else 'No size recorded. ')
                               + f"{len(studies)} {'study' if len(studies) == 1 else 'studies'}.",
                               path + '/explanation' if explanation else path, bool(said and size and studies)))
    answers['20a:1'] = _rows_answer(explained)
    answers['20a:2'] = _rows_answer(contributing)
    answers['20b:6'] = _rows_answer(direction)
    if summarised:
        answers['20b:4'] = _rows_answer(summarised)
    computed = _statistical(graph, syntheses)
    if computed:
        results, spread = [], []
        for name, path, record in computed:
            for analysis in _rows(record.get('analyses')):
                model = MODELS.get(_key(analysis.get('model')) or '', 'another model')
                estimate, lower, upper = (_number(analysis.get(k)) for k in ('estimate', 'lower', 'upper'))
                interval = estimate is not None and lower is not None and upper is not None
                results.append((f'{name}, {model}: ' + (f'{estimate} (95% interval {lower} to {upper}).' if interval
                                                         else f"{estimate if estimate is not None else 'no estimate'}, interval not recorded."),
                                path, interval))
                measures = [f'{label} {_number(analysis.get(key))}' for key, label in HETEROGENEITY if _number(analysis.get(key)) is not None]
                spread.append((f"{name}, {model}: {', '.join(measures) if measures else 'no heterogeneity measure recorded'}.",
                               path, bool(measures)))
        if results:
            answers['20b:1'] = answers['20b:2'] = _rows_answer(results)
            answers['20b:3'] = _rows_answer(spread)
    outcomes = {outcome['name']: (index, outcome) for index, outcome in _latest_outcomes(graph)}
    mean_differences = []
    for index, synthesis in syntheses:
        if 'mean difference' not in (_said(synthesis.get('effect_measure')) or '').lower():
            continue
        found = outcomes.get(_text(synthesis.get('outcome')))
        unit = _said(found[1].get('unit')) if found else None
        mean_differences.append((f"{_named(index, synthesis)}: unit {unit or 'not recorded'}. Canary records no scale limits, "
                            'direction of benefit or minimally important difference for the outcome.',
                            f'/answer/protocol_outcomes/{found[0]}' if found else f'/answer/syntheses/{index}', False))
    if mean_differences:
        answers['20b:7'] = ('partial', _rows_answer(mean_differences)[1])
    return answers


NO_SYNTHESIS = 'The saved review records no synthesis.'
NO_RESULT = 'The saved review records no study result.'
ABSENT = {'10b:1': (False, 'The saved review records no study table and its protocol names no other variables.'),
          '12:1': (False, 'The saved review records no outcome definition and no synthesis.'),
          '13a:1': (False, NO_SYNTHESIS), '13b:1': (False, NO_SYNTHESIS), '13c:1': (False, NO_SYNTHESIS), '13c:2': (False, NO_SYNTHESIS),
          '13d:11': (False, NO_SYNTHESIS), '20a:1': (False, NO_SYNTHESIS), '20a:2': (False, NO_SYNTHESIS),
          '20b:6': (False, NO_SYNTHESIS), '17:1': (False, 'The saved review records no included study.'),
          '19:1': (False, NO_RESULT), '19:2': (False, NO_RESULT), '19:4': (False, NO_RESULT), '19:5': (False, NO_RESULT),
          '8:1': (True, 'The methods appendix records no reviewer role for screening.'),
          '9:1': (True, 'The methods appendix records no reviewer role for data extraction.'),
          '16a:1': (True, 'The methods appendix records no record flow.'),
          '16b:1': (True, 'The methods appendix records no full-text review.')}


def answers(view: dict, appendix: dict | None, entries: Sequence[dict] = ()) -> dict[str, Answer]:
    """Every checklist answer Canary can give from its own records and the review's decision history. An element that
    is not conditional and whose record is absent stays missing and names the absent record."""
    found = {**searches(view, appendix), **selection(appendix, entries), **variables(view), **effect_measures(view),
             **synthesis_methods(view), **record_flow(appendix), **studies_and_results(view), **synthesis_results(view)}
    for key, (from_appendix, absent) in ABSENT.items():
        if key not in found and (appendix is not None or not from_appendix):
            found[key] = ('missing', [_passage(absent)])
    return found
