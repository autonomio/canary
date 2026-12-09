"""PRISMA 2020 for Abstracts answers and the availability statement, read from the saved review and its methods appendix."""
from typing import TypedDict

from .disclosures import FIELDS, MATERIALS, Disclosure, public_link, statement_lines
from .source_adapters import LABELS
from .record_flow import waiting
from .study_table import summary

SOURCES = {'openalex': 'OpenAlex', 'local_text': 'Local text index', **LABELS}
Answer = tuple[str, list[dict]]


class Availability(TypedDict):
    label: str
    text: str


class Title(TypedDict):
    text: str | None
    description: str | None
    systematic: bool
    unfinished: list[str]


STOPS = {'paper_target': 'Screening stopped when the paper target was reached.',
         'time': 'Work stopped at its time limit.',
         'budget': 'Work paused when model usage ran out.'}
KINDS = {'narrative': 'Narrative', 'swim': 'Synthesis without meta-analysis (SWiM)', 'statistical': 'Statistical',
         'imported': 'Imported analysis', 'other': 'Other'}
SETTLED = ('core', 'supporting', 'irrelevant')
SEARCHES = {'not_searched': 'not searched yet', 'incomplete': 'search unfinished', 'failed': 'search failed'}


def _rows(value: object) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _texts(value: object) -> list[str]:
    if isinstance(value, str):
        value = [value]
    return [v.strip() for v in value if isinstance(v, str) and v.strip()] if isinstance(value, list) else []


def _passage(text: str, *evidence: str) -> dict:
    return dict(text=text, evidence=list(evidence), supplier='run')


def _plural(number: int, one: str, many: str) -> str:
    return f"{number:,} {one if number == 1 else many}"


def sources(appendix: dict) -> dict[str, Answer]:
    """Name the sources searched and the last search date recorded for each."""
    latest: dict[str, str | None] = {}
    for row in _rows(appendix.get('searches')):
        if row.get('attempted'):
            name = SOURCES.get(row.get('source'), str(row.get('source')))
            dates = [d for d in (latest.get(name), row.get('last_search')) if isinstance(d, str) and d]
            latest[name] = max(dates) if dates else None
    if not latest:
        return {}
    dates = [f"{name}: last searched {date[:10]}" if date else f"{name}: last search date not recorded"
             for name, date in latest.items()]
    known = [date for date in latest.values() if date]
    return {'abstract-4:1': ('complete', [_passage('Sources searched: ' + ', '.join(latest) + '.', '/methods/searches')]),
            'abstract-4:2': ('complete' if len(known) == len(latest) else 'partial' if known else 'missing',
                             [_passage('\n'.join(dates), '/methods/searches')])}


def _studies(view: dict, appendix: dict) -> list[dict]:
    recorded = _rows((view.get('answer') or {}).get('studies'))
    kept = appendix.get('studies')
    return [s for s in recorded if str(s.get('id')) in kept] if isinstance(kept, dict) else recorded


def totals(view: dict, appendix: dict) -> dict:
    """The included study count and subject totals; either stays unknown when the record cannot settle it."""
    counted = appendix.get('study_count')
    papers = (view.get('coverage') or {}).get('reviewed_papers')
    papers = papers if type(papers) is int and papers >= 0 else None
    studies = counted.get('count') if isinstance(counted, dict) else None
    reports = counted.get('included_reports') if isinstance(counted, dict) else None
    recorded = _studies(view, appendix) if studies is not None else []
    kept = appendix.get('studies')
    unrecorded = sorted(set(kept) - {str(s.get('id')) for s in recorded}) if studies and isinstance(kept, dict) else []
    subjects = summary(recorded)['subjects'] if studies is not None else []
    participants = None if any(s['subject'] is None for s in subjects) else next(
        (s['total'] for s in subjects if s['subject'] == 'participants'), None)
    return dict(studies=studies, reports=reports, papers=papers, reasons=list((counted or {}).get('reasons') or []),
                subjects=subjects, unrecorded=unrecorded, participants=None if unrecorded else participants)


def included(view: dict, appendix: dict) -> dict[str, Answer]:
    """Give the included study and participant totals, leaving an unknown total open."""
    known = totals(view, appendix)
    reviewed = f"{_plural(known['papers'], 'paper was', 'papers were')} reviewed. A paper count is not a study count." \
        if known['papers'] is not None else None
    if known['studies'] is None:
        unsaved = [] if isinstance(appendix.get('study_count'), dict) else ['The saved methods appendix records no distinct-study count.']
        lines = ['Unknown' + (f" for {_plural(known['reports'], 'included report', 'included reports')}" if known['reports'] is not None else '') + '.',
                 *known['reasons'], *unsaved, *([reviewed] if reviewed else [])]
        study = ('missing', [_passage('\n'.join(lines), '/methods/study_count')])
        people = ('missing', [_passage('\n'.join(['Unknown, because the number of included studies is unknown.',
                                                 *([reviewed] if reviewed else [])]), '/methods/study_count')])
        return {'abstract-7:1': study, 'abstract-7:2': people}
    study = ('complete', [_passage(f"{_plural(known['studies'], 'study', 'studies')} from "
                                   f"{_plural(known['reports'] or 0, 'included report', 'included reports')}.", '/methods/study_count')])
    if not known['studies']:
        return {'abstract-7:1': study, 'abstract-7:2': ('missing', [_passage('No included study was recorded, so there is no participant total.',
                                                                            '/methods/study_count')])}
    missing = [f'Study {identifier} is counted, but the review records no subject total for it.' for identifier in known['unrecorded']]
    if not known['subjects']:
        return {'abstract-7:1': study, 'abstract-7:2': ('missing', [_passage('\n'.join(['No study records a subject total.', *missing]),
                                                                            '/answer/studies')])}
    def counted(s: dict) -> str:
        return (f"{_plural(s['total'], s['subject'] or 'subject', s['subject'] or 'subjects')} across {_plural(s['studies'], 'study', 'studies')}"
                if s['total'] is not None else
                f"{s['subject'] or 'subjects'} not totalled across {_plural(s['studies'], 'study', 'studies')}")

    people = [s for s in known['subjects'] if s['subject'] in ('participants', None)]
    others = [s for s in known['subjects'] if s['subject'] not in ('participants', None)]
    lines = [counted(s) + '.' for s in people] or ['No participant total: no included study records participants.']
    lines.extend(reason for s in people for reason in s['reasons'])
    if others:
        lines.append('Other units counted, not participants: ' + '; '.join(counted(s) for s in others) + '.')
    lines.extend(missing)
    status = 'complete' if known['participants'] is not None else 'missing'
    return {'abstract-7:1': study, 'abstract-7:2': (status, [_passage('\n'.join(lines), '/answer/studies')])}


def _name(synthesis: dict) -> str:
    return ' · '.join(_texts([synthesis.get('outcome'), synthesis.get('comparison')])) or str(synthesis.get('id') or 'Synthesis')


def _number(value: object) -> bool:
    from .meta_analysis import usable
    return usable(value)


def _figure(value: object) -> str:
    return value if isinstance(value, str) else f'{value:g}'


def _primary(synthesis: dict) -> dict | None:
    analyses = _rows((synthesis.get('statistics') or {}).get('analyses'))
    return next((a for a in analyses if a.get('primary') is True and all(_number(a.get(k)) for k in ('estimate', 'lower', 'upper'))), None)


def syntheses(view: dict) -> dict[str, Answer]:
    """Describe each synthesis, its study counts, its summary estimate and which group it favours."""
    graph = view.get('answer') or {}
    recorded = _rows(graph.get('syntheses'))
    if not recorded:
        return {}
    results = {r.get('id'): r for r in _rows(graph.get('study_results'))}
    recorded_studies = _rows(graph.get('studies'))
    methods, counts, estimates, directions = [], [], [], []
    statistical = False
    for index, synthesis in enumerate(recorded):
        path, name = f'/answer/syntheses/{index}', _name(synthesis)
        method = synthesis.get('method') or {}
        kind = KINDS.get(method.get('kind'), str(method.get('kind') or 'Method not recorded').capitalize())
        methods.append(_passage(' '.join([f"{name}: {kind}.", *_texts([method.get('description'), synthesis.get('display')])]),
                                path + '/method'))
        studies = sorted({str(results[r]['study_id']) for r in _texts(synthesis.get('study_result_ids'))
                          if r in results and results[r].get('study_id')})
        subjects = summary([s for s in recorded_studies if str(s.get('id')) in studies])['subjects'] if studies else []
        people = None if any(subject['subject'] is None for subject in subjects) else next(
            (subject['total'] for subject in subjects if subject['subject'] == 'participants'), None)
        missing = [s for s in studies if s not in {str(r.get('id')) for r in recorded_studies}]
        people = None if missing else people
        kinds = [subject['subject'] for subject in subjects if subject['subject'] not in ('participants', None)]
        why = [reason for subject in subjects if subject['subject'] in ('participants', None) for reason in subject['reasons']]
        why += [f'Study {s} is not recorded.' for s in missing]
        why += [f"Its studies count {' and '.join(kinds)}, not participants."] if kinds else []
        counts.append((people is not None, _passage(f"{name}: {_plural(len(studies), 'study', 'studies')}, " + (
            _plural(people, 'participant', 'participants') + '.' if people is not None else
            'participant total unknown.' + ''.join(' ' + reason for reason in why)), path + '/study_result_ids')))
        if synthesis.get('statistics') or method.get('kind') == 'statistical':
            statistical = True
            primary = _primary(synthesis)
            measure = ' '.join(_texts(synthesis.get('effect_measure')))
            estimates.append((primary is not None, _passage(
                f"{name}: {measure + ' ' if measure else ''}{_figure(primary['estimate'])} (95% interval {_figure(primary['lower'])} to {_figure(primary['upper'])}), "
                f"{primary.get('model')}." if primary else f"{name}: no summary estimate was recorded.", path + '/statistics')))
        direction = ' '.join(_texts((synthesis.get('statistics') or {}).get('direction'))) or \
            ' '.join(_texts((synthesis.get('explanation') or {}).get('direction')))
        directions.append((bool(direction), _passage(f"{name}: {direction or 'the direction of the result was not recorded.'}", path)))

    def status(rows: list[tuple[bool, dict]]) -> str:
        return 'complete' if all(ok for ok, _ in rows) else 'partial' if any(ok for ok, _ in rows) else 'missing'

    counted = 'complete' if all(ok for ok, _ in counts) else 'partial'
    answers = {'abstract-6:1': ('complete', methods), 'abstract-8:2': (counted, [p for _, p in counts]),
               'abstract-8:4': (status(directions), [p for _, p in directions])}
    answers['abstract-8:3'] = (status(estimates), [p for _, p in estimates]) if statistical else \
        ('inapplicable', [_passage('No synthesis combined results statistically.', '/answer/syntheses')])
    return answers


def characteristics(view: dict) -> dict[str, Answer]:
    """Summarise each recorded setting once, citing every study result that records it."""
    passages: dict[str, dict] = {}
    for index, result in enumerate(_rows((view.get('answer') or {}).get('study_results'))):
        setup = (result.get('fields') or {}).get('setup') if isinstance(result.get('fields'), dict) else None
        if isinstance(setup, dict) and _texts(setup.get('value')):
            text = _texts(setup['value'])[0]
            passage = passages.setdefault(text, dict(text=text, supplier='run', evidence=[]))
            passage['evidence'].extend(e for e in [f'/answer/study_results/{index}/fields/setup/value', *_texts(setup.get('paragraph_ids'))]
                                       if e not in passage['evidence'])
    return {'abstract-7:3': ('partial', list(passages.values()))} if passages else {}


def limitations(view: dict) -> dict[str, Answer]:
    """Gather the recorded caveats and selection limits."""
    graph = view.get('answer') or {}
    passages = [_passage(text, '/answer/caveats') for text in _texts(graph.get('caveats'))]
    passages += [_passage(text, '/paper_selection/selection/selection_limitations')
                 for text in _texts(((view.get('paper_selection') or {}).get('selection') or {}).get('selection_limitations'))]
    return {'abstract-9:1': ('partial', passages)} if passages else {}


def _disclosure(disclosed: dict[str, Disclosure], field: str, unanswered: str) -> tuple[str, list[dict]]:
    item = disclosed.get(field)
    if item is None or item['status'] == 'unanswered':
        return 'missing', [_passage(unanswered, '/disclosures/' + field)]
    passages = [dict(text='\n'.join(statement_lines(s)), supplier='author' if s['entry'] else 'run',
                     evidence=[s['entry'], *s['public_links'], *s['other_locations']] if s['entry'] else ['/disclosures/' + field])
                for s in item['statements']]
    warned = item['status'] == 'disagreeing' or any(s['warning'] for s in item['statements'])
    return ('partial' if warned else 'complete'), passages


def disclosures(disclosed: list[Disclosure]) -> dict[str, Answer]:
    """Answer the funding and registration items from the disclosures; an unanswered one says so."""
    fields = {item['field']: item for item in disclosed}
    if not fields:
        return {}
    registration = _disclosure(fields, 'registration', 'Registration was not disclosed. Record it as disclosure:registration.')
    return {'abstract-11:1': _disclosure(fields, 'support', 'Funding was not disclosed. Record it as disclosure:support.'),
            'abstract-12:1': registration, 'abstract-12:2': registration}


def _undecided(eligibilities: list) -> list[str]:
    previews = sum(1 for e in eligibilities if e == 'preview')
    other = sum(1 for e in eligibilities if e not in (*SETTLED, 'preview'))
    return ([f"Full-text work is unfinished: {_plural(previews, 'report was', 'reports were')} seen only as a preview, "
             'so the full report has no eligibility decision.'] if previews else []) + \
        ([f"Full-text work is unfinished: {_plural(other, 'report read in full has', 'reports read in full have')} "
          'no eligibility decision.'] if other else [])


def _screened(view: dict) -> list[str]:
    found = (view.get('coverage') or {}).get('discovered_candidates')
    selection = view.get('paper_selection') or {}
    decisions = {str(d['work_id']): d.get('decision') for d in _rows((selection.get('selection') or {}).get('decisions')) if d.get('work_id')}
    unmatched = ('The saved review keeps no record of which retrieved records the decisions belong to, '
                 'so it cannot show that every retrieved record was screened.')
    if type(found) is not int or (found and not decisions):
        return ['No screening record was saved, so the record cannot show that every retrieved record was screened.']
    decided = sum(1 for d in decisions.values() if d in ('include', 'exclude'))
    deferred = sum(1 for d in decisions.values() if d == 'defer')
    lines = []
    if decided < found:
        lines.append(f"Screening is unfinished: {decided:,} of the {_plural(found, 'record', 'records')} found after removing duplicates "
                     f"{'has' if decided == 1 else 'have'} a decision, so {_plural(found - decided, 'record awaits', 'records await')} one"
                     + (f" ({deferred:,} deferred)." if deferred else '.'))
    reviewed = {str(r.get('work_id')) for r in _rows(selection.get('reviewed_papers'))}
    lines.extend(_undecided([r.get('eligibility') for r in _rows(selection.get('reviewed_papers'))]))
    pending = [w for w, d in decisions.items() if d == 'include' and w not in reviewed]
    if pending:
        lines.append(f"Full-text work is unfinished: {_plural(len(pending), 'included record has', 'included records have')} "
                     'no full-text review or retrieval outcome recorded.')
    return lines + [unmatched]


def unfinished(appendix: dict, view: dict | None = None) -> list[str]:
    """Name each planned search and screening step the saved record shows unfinished; empty when the work is done."""
    planned, lines = appendix.get('planned'), []
    if not isinstance(planned, dict) or not planned.get('recorded'):
        lines.append('The search progress was not saved, so the record cannot show that the planned searches finished.')
    else:
        for query in _rows(planned.get('queries')):
            if query.get('complete') is True:
                continue
            pages = query.get('pages') if type(query.get('pages')) is int else 0
            matched = query.get('matched')
            reached = (f" after {_plural(pages, 'page', 'pages')}" + (f" of {_plural(matched, 'match', 'matches')}" if type(matched) is int else '')
                       if pages else '')
            state = (f"it failed ({query['failure']}){reached}" if query.get('failure') else
                     f"it stopped{reached}" if pages else 'it has not started')
            lines.append(f"Search {query.get('query_id')} on {SOURCES.get(query.get('source'), str(query.get('source')))} is unfinished: {state}.")
        lines.extend(f"{row.get('label') or row.get('source')}: {SEARCHES.get(row.get('status'), 'search status not recorded')}."
                     for row in _rows(planned.get('sources')) if row.get('status') != 'complete')
    flow = appendix.get('flow')
    if not isinstance(flow, dict):
        ended = (((view or {}).get('paper_selection') or {}).get('selection') or {}).get('ended_by')
        return lines + _screened(view or {}) + ([STOPS[ended]] if ended in STOPS else [])
    found, screened, method = flow.get('identification') or {}, flow.get('screening') or {}, flow.get('method') or {}
    if found.get('unique') is None:
        lines.append('The number of records left after removing duplicates is unknown.')
    if screened.get('awaiting'):
        held = waiting({**dict(deferred=0, disagreeing=0), **screened})
        lines.append(f"Screening is unfinished: {_plural(screened['awaiting'], 'retrieved record awaits', 'retrieved records await')} a decision"
                     + (f" ({held})." if held else '.'))
    sought = flow.get('retrieval') or {}
    if sought.get('awaiting'):
        lines.append(f"Full-text work is unfinished: {_plural(sought['awaiting'], 'report awaits', 'reports await')} retrieval or full-text review.")
    lines.extend(_undecided([(r.get('full_text') or {}).get('eligibility') for r in _rows((appendix.get('records') or {}).get('records'))
                             if isinstance(r.get('full_text'), dict)]))
    if flow.get('differences'):
        lines.append('The record flow is a draft: ' + ' '.join(flow['differences']))
    stop = method.get('interrupted') or method.get('ended_by')
    if stop in STOPS:
        lines.append(STOPS[stop])
    return lines


def title(appendix: dict, view: dict | None = None) -> Title:
    """Draft the title from the description, adding the systematic-review label only when the recorded work supports it."""
    item = next((d for d in appendix.get('disclosures') or [] if d['field'] == 'description'), None)
    current = [s for s in item['statements'] if s['source'] == 'decision'] or item['statements'] if item else []
    description = current[-1]['text'].strip() or None if item and item['status'] == 'answered' and current else None
    remaining = unfinished(appendix, view)
    plain = description.rstrip('.') if description else None
    text = f"{plain}: a systematic review" if plain and not remaining else plain
    return Title(text=text, description=description, systematic=not remaining, unfinished=remaining)


def titles(appendix: dict, view: dict) -> dict[str, Answer]:
    """Answer the title items: the template when the recorded work supports it, otherwise what is unfinished."""
    draft = title(appendix, view)
    fields = {d['field']: d for d in appendix.get('disclosures') or []}
    described = _disclosure(fields, 'description', 'No review description was recorded. Record it as disclosure:description.')
    screening = ('/methods/flow',) if isinstance(appendix.get('flow'), dict) else (
        '/coverage/discovered_candidates', '/paper_selection/selection/decisions', '/paper_selection/reviewed_papers')
    evidence = ('/methods/planned', *screening, '/disclosures/description')
    if draft['text'] and draft['systematic']:
        answer = ('complete', [_passage(draft['text'], *evidence)])
    else:
        lines = (['Systematic-review label withheld: the recorded work does not yet support it.', *draft['unfinished']]
                 if draft['unfinished'] else ['The planned searches finished and every retrieved record was screened, '
                                              'so the systematic-review label can be used once the review has a description.'])
        lines.insert(1, f"Draft title: {draft['text']}" if draft['text'] else
                     'The recorded descriptions disagree. Settle them to draft the title.' if described[0] == 'partial'
                     else described[1][0]['text'])
        answer = ('missing', [_passage('\n'.join(lines), *evidence)])
    return {'1:1': answer, 'abstract-1:1': answer, '1:2': described}


def answers(view: dict, appendix: dict | None) -> dict[str, Answer]:
    """Every abstract answer the saved review and its appendix support."""
    recorded = {**characteristics(view), **limitations(view), **syntheses(view)}
    if appendix is None:
        return recorded
    return {**recorded, **sources(appendix), **included(view, appendix), **disclosures(appendix.get('disclosures') or []),
            **titles(appendix, view)}


def retention(view: dict) -> list[str]:
    """State what the bundle keeps: verbatim passages, links a reader can open and saved copies of the papers."""
    graph = view.get('answer') or {}
    references = _rows(graph.get('references'))
    passages = _rows(graph.get('passages'))
    linked = sum(1 for r in references if (r.get('paper') or {}).get('doi')
                 or public_link((r.get('paper') or {}).get('oa_url')) or public_link((r.get('paper') or {}).get('url')))
    excerpts = any(r.get('source_retention') == 'excerpts_only' for r in references)
    saved = sum(1 for r in references if ((r.get('paper') or {}).get('extra') or {}).get('local_file'))
    lines = [f"Passages: the bundle keeps {_plural(len(passages), 'supporting passage', 'supporting passages')} verbatim."]
    if not references:
        return lines + ['Sources: the review records none, so there are no source links or saved papers.']
    lines.append(f"Source links: {linked:,} of {_plural(len(references), 'source', 'sources')} carry a DOI or public link.")
    if excerpts:
        lines.append('Full papers: not retained. The bundle keeps the passages and links only.')
    else:
        lines.append(f"Full papers: {saved:,} of {_plural(len(references), 'source', 'sources')} have a copy saved with the "
                     'bundle. A saved copy is a local file and does not give readers public access.')
    return lines


def availability(view: dict, appendix: dict | None) -> list[Availability]:
    """List each kind of material, whether and where readers can get it, and what the bundle itself retains."""
    fields = {item['field']: item for item in (appendix or {}).get('disclosures') or []}
    rows = []
    for field in MATERIALS:
        item = fields.get(field)
        text = '\n'.join(line for s in item['statements'] for line in statement_lines(s)) \
            if item and item['statements'] else 'Not answered.'
        rows.append(Availability(label=FIELDS[field][0], text=text))
    return rows + [Availability(label='Review bundle', text='\n'.join(retention(view)))]
