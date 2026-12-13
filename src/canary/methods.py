"""Methods appendix assembled from the saved review."""
import json
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import TypedDict
from urllib.parse import parse_qsl, urlsplit

from .assessments import read_references
from .methods_automation import EARLIER_RESEARCH_LABELS, ROLES, sessions
from .methods_search import routes, searches, working_file
from .record_flow import BOUNDS, Final, Flow, FullText, Ledger, flow, ledger, outcomes, unscreened_record, waiting
from .disclosures import PREFIX, Disclosure, Statement, collect as collect_disclosures, declared, statement_lines
from .report_links import Member, Report, Shared, Study, StudyLink, describe, reports as linked_reports, studies as linked_studies
from .study_table import StudyCount


class _PassageWarning(TypedDict, total=False):
    warning: str
    document: str


class Passage(_PassageWarning):
    source: str
    text: str


class Entry(TypedDict):
    label: str
    text: str
    passages: list[Passage]
    url: str | None
    evaluation: str | None


class Section(TypedDict):
    title: str
    entries: list[Entry]


class _ProtocolRecord(TypedDict, total=False):
    protocol_versions: list[dict]
    records: Ledger
    flow: Flow
    reports: dict[str, Report]
    studies: dict[str, Study]
    study_count: StudyCount
    disclosed: dict[str, list[Statement]] | None
    disclosures: list[Disclosure]
    declaration: str
    planned: dict
    read_by_canary: list[str]


class Appendix(_ProtocolRecord):
    question: str
    searches: list[dict]
    sections: list[Section]


def entry(label: str, text: str, passages: Iterable[Passage] = ()) -> Entry:
    """Build a labelled appendix entry with its supporting passages."""
    return dict(label=label, text=text, passages=list(passages), url=None, evaluation=None)


def rows(values: object) -> list[dict]:
    """Read object rows from an optional saved list."""
    return [v for v in values if isinstance(v, dict)] if isinstance(values, list) else []


def strings(values: object) -> list[str]:
    """Read text saved as a single string or a list."""
    if isinstance(values, str):
        return [values]
    return [v for v in values if isinstance(v, str)] if isinstance(values, list) else []


def criteria_entries(plan: dict) -> list[Entry]:
    """Describe the eligibility rules and screening instructions."""
    eligibility = plan.get('eligibility') or {}
    criteria = [entry(label, eligibility[key]) for key, label in
                [('core', 'Direct evidence'), ('supporting', 'Supporting evidence'), ('exclusion', 'Reasons for exclusion')]
                if eligibility.get(key)]
    criteria.extend(entry('Full-paper check', text) for text in strings(eligibility.get('full_paper_checks')))
    criteria.extend(entry('Screening instruction', text) for text in strings(plan.get('screening_instructions')))
    return criteria


def _filters(submitted: str) -> str:
    query = urlsplit(submitted).query if submitted.startswith('https://') else ''
    named = [f'{key} = {value}' for key, value in parse_qsl(query) if 'filter' in key.lower()]
    return '; '.join(named) or 'none in the request'


def _proposals(versions: list[dict]) -> dict[str, str]:
    proposed: dict[str, str] = {}
    for index, version in enumerate(versions):
        name = (f"protocol amendment {version['number'] - 1}" if index else
                'the original protocol' if version['original'] else 'the earliest retained protocol')
        for query in rows(version['plan'].get('queries')):
            if isinstance(query.get('id'), str):
                proposed.setdefault(query['id'], f"Proposed in {name}, recorded {version['recorded_at']}.")
    return proposed


def _moment(value: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return moment if moment is not None and moment.tzinfo is not None else None


def supplements(query_rows: list[dict], versions: list[dict]) -> list[dict]:
    """Mark the first round of each search an amendment added after earlier results were seen."""
    introduced: dict[str, tuple[int, datetime | None]] = {}
    for index, version in enumerate(versions):
        for query in rows(version['plan'].get('queries')):
            if isinstance(query.get('id'), str):
                introduced.setdefault(query['id'], (index, _moment(version.get('recorded_at'))))
    seen = [(moment, row['round']) for row in query_rows if type(row['round']) is int for request in row['requests']
            if request.get('status') == 200 and (moment := _moment(request.get('requested_at'))) is not None]
    for row in query_rows:
        index, recorded = introduced.get(row['query_id'], (0, None))
        first = min((r['round'] for r in query_rows if r['query_id'] == row['query_id'] and type(r['round']) is int),
                    default=None)
        earlier = [number for moment, number in seen if recorded is not None and moment < recorded]
        row['added_after'] = max(earlier) if index and earlier and row['round'] == first else None
    return query_rows


def search_entries(query_rows: list[dict], selection: dict, versions: list[dict] | None = None) -> list[Entry]:
    """Describe each search round as proposed and as run, with its recorded limits."""
    search = []
    proposed = _proposals(versions or [])
    for row in query_rows:
        source = row['source'] if row['attempted'] else 'Planned query'
        number = row['round']
        label = f"{row['query_id']} · {source} · " + (f"Round {number}" if number else 'Round unknown')
        details = [row['search']]
        if row['query_id'] in proposed:
            details.append(proposed[row['query_id']])
        if row['submitted']:
            details.extend([f"Submitted as: {row['submitted']}", f"Filters: {_filters(row['submitted'])}"])
        if row['page_limit'] is not None:
            details.append(f"Page limit for this round: {row['page_limit']}")
        for key, name in [('matched', 'Matches reported by the source'), ('retrieved', 'Records retrieved'),
                          ('first_search', 'First search'), ('last_search', 'Last search')]:
            value = row[key]
            if key == 'retrieved' and row['retrieved_partial'] and value is not None:
                value = f'at least {value}'
            details.append(f"{name}: {value if value is not None else 'not recorded'}")
        details.append(row['ended'] or 'No stopping reason was recorded.')
        if row['continues']:
            details.append(f"Continues this search from round {row['continues']}.")
        if row['repeats']:
            details.append(f"Repeats the terms of {row['repeats']}.")
        if row['added_after']:
            details.append(f"Added after the results of round {row['added_after']} were seen.")
        search.append(entry(label, '\n'.join(details)))
    for limit in strings(selection.get('selection_limitations')):
        search.append(entry('Recorded limitation', limit))
    return search


def citation_entry(leads: dict) -> Entry:
    """Describe a citation search among the retrieved records."""
    details = [f"Anchors: {', '.join(strings(leads.get('anchors'))) or 'not recorded'}",
               f"Ranked: {leads.get('ranked_at') or 'not recorded'}",
               f"OpenAlex records examined: {leads.get('openalex_works', 'not recorded')}",
               f"Records with reference lists: {leads.get('works_with_references', 'not recorded')}",
               f"Leads listed: {', '.join(str(lead.get('work_id')) for lead in rows(leads.get('leads'))) or 'none'}"]
    return entry('Citation search', '\n'.join(details))


def route_text(found: list[dict], sources: dict[str, str], leads: dict, work_id: object) -> list[str]:
    """Say which searches returned a record and whether a citation search listed it."""
    lines = []
    if found:
        lines.append('Found by: ' + '; '.join(
            ' · '.join([str(f.get('query_id')), sources.get(str(f.get('query_id')), 'Source unknown'),
                        f"round {f['round']}" if f.get('round') else 'round not recorded']) for f in found))
    lead = next((row for row in rows(leads.get('leads')) if row.get('work_id') == work_id), None)
    if lead is not None:
        lines.append(f"Citation lead: cites {', '.join(strings(lead.get('cites_anchors')))} "
                     f"(citation search ranked {leads.get('ranked_at') or 'on an unrecorded date'}).")
    if work_id in strings(leads.get('anchors')):
        lines.append('Anchor for the citation search.')
    return lines


def _when(record: dict | None) -> list[str]:
    if not record:
        return []
    lines = []
    screening = record.get('screening') or {}
    if screening.get('recorded_at'):
        lines.append(f"Decision first recorded: {screening['recorded_at']}")
    retrieval = record.get('retrieval')
    if retrieval:
        lines.append(f"Retrieval: {retrieval['status'] or 'status not recorded'}, last attempted "
                     f"{retrieval['attempted_at'] or 'on an unrecorded date'}"
                     + (f" after {retrieval['attempts']} attempts" if retrieval['attempts'] > 1 else ''))
    return lines


def screening_entries(view: dict, selection: dict, coverage: dict, workspace: Path | None = None,
                      sources: dict[str, str] | None = None, leads: dict | None = None,
                      accounted: Ledger | None = None) -> list[Entry]:
    """Summarise recorded decisions, how each record was found, and account for unscreened records."""
    screening = []
    ledgered = {record['id']: record for record in (accounted or {}).get('records', [])}
    decisions = rows(selection.get('decisions'))
    warnings: list[str] = []
    found = routes(workspace, [d['work_id'] for d in decisions if isinstance(d.get('work_id'), str)], warnings=warnings)
    screening.extend(entry('Incomplete search index', warning) for warning in warnings)
    for decision in decisions:
        quote = decision.get('supporting_abstract_text')
        disposition = decision.get('decision') or 'Decision unknown'
        reason = str(decision.get('reason') or '')
        if disposition == 'exclude' and decision.get('decided_by') == 'software_only':
            reason = (reason + ' Software made this decision alone.').strip()
        reason = '\n'.join([reason, *_when(ledgered.get(decision.get('work_id'))),
                             *route_text(found.get(decision.get('work_id'), []), sources or {}, leads or {},
                                         decision.get('work_id'))]).strip()
        screening.append(entry(f"{decision.get('work_id', 'Record')} · {disposition}", reason,
                               [dict(source='Abstract', text=quote)] if quote else []))
    for row in rows((view.get('access') or {}).get('excluded')):
        screening.append(entry(f"{row.get('work_id', 'Report')} · access", row.get('reason') or row.get('status', '')))
    ledger = view.get('paper_selection') or {}
    for row in rows(ledger.get('reviewed_papers')):
        eligibility = row.get('eligibility') or 'Eligibility unknown'
        details = [str(value) for value in (eligibility, row.get('reason'), row.get('substantive_review_note')) if value]
        screening.append(entry(f"{row.get('work_id', 'Report')} · full-paper review", '\n'.join(dict.fromkeys(details))))
    found, assessed = coverage.get('discovered_candidates'), coverage.get('assessed_candidates')
    if accounted and accounted['unique'] is not None:
        screening.append(entry('Records left unscreened', str(len(accounted['unscreened']))))
    elif type(found) is int and type(assessed) is int and found >= assessed >= 0:
        screening.append(entry('Records left unscreened', str(found - assessed)))
    screening.append(entry('Why screening ended', selection.get('stopping_reason') or
                           coverage.get('stopping_reason') or 'No reason was recorded.'))
    return screening


def outcome_entries(accounted: Ledger) -> list[Entry]:
    """List reports excluded after full-text review, reports not retrieved, and included studies by evidence role."""
    counts = accounted['studies']
    result = [entry('Studies included',
                    f"Core evidence: {_count(counts['core'], 'study', 'studies')} from {_count(counts['core_reports'], 'report', 'reports')}. "
                    f"Background: {_count(counts['background'], 'study', 'studies')} from {_count(counts['background_reports'], 'report', 'reports')}."),
              entry('Reports excluded after full-text review', str(len(accounted['excluded_after_reading']))),
              entry('Reports sought but not retrieved', str(len(accounted['not_retrieved'])))]
    result.extend(entry(f"{row['id']} · excluded after full-text review",
                        f"{row['citation']}\nReason: {row['reason'] or 'No reason was recorded.'}"
                        + (f"\nDecided by {row['decided_by']}." if row.get('decided_by') else ''))
                  for row in accounted['excluded_after_reading'])
    result.extend(entry(f"{row['id']} · not retrieved",
                        f"{row['citation']}\nRetrieval: {row['status'] or 'status not recorded'} after "
                        f"{_count(row['attempts'], 'attempt', 'attempts')}." + (f" {row['reason']}" if row['reason'] else ''))
                  for row in accounted['not_retrieved'])
    result.extend(entry(f"{row['id']} · no text held by Canary", unheld_text(row)) for row in accounted.get('unheld') or [])
    return result


UNHELD = 'No text held by Canary'


def unheld_text(row: dict) -> str:
    """Say why Canary holds no text of a report people assessed, where Canary looked and when, and who read it."""
    lines = [row['citation'], f"{UNHELD}: {row['reason'] or 'no reason was recorded'}."]
    looked = row.get('looked') or []
    lines.extend(f"Canary looked at {place.get('where') or 'an unrecorded source'}"
                 + (f" ({place['url']})" if place.get('url') else '')
                 + f" on {place.get('when') or 'an unrecorded date'}: {place.get('found') or 'no finding recorded'}."
                 for place in looked)
    if not looked:
        lines.append('Where Canary looked was not recorded'
                     + (f"; it last tried on {row['attempted_at']}." if row.get('attempted_at') else '.'))
    lines.append(f"Read and assessed by {row.get('decided_by') or 'people not named in the record'}, not by Canary. "
                 'Canary has no extraction or passages of its own from this report.')
    return '\n'.join(lines)


def mark_unheld(appendix: Appendix) -> None:
    """Show beside each study which of its reports Canary holds no text of."""
    unheld = {row['id']: row for row in (appendix.get('records') or {}).get('unheld') or []}
    if not unheld:
        return
    for section in appendix['sections']:
        if section['title'] != 'Reports and studies':
            continue
        for row in section['entries']:
            if not row['label'].endswith(' · study'):
                continue
            row['text'] = '\n'.join(
                line + (f" · {UNHELD} ({unheld[found]['reason'] or 'no reason recorded'}); read by "
                        f"{unheld[found].get('decided_by') or 'people not named in the record'}, not by Canary")
                if (found := line.split(' ', 2)[1] if line.startswith('Report ') else None) in unheld else line
                for line in row['text'].split('\n'))


METHODS = {'coverage-guided': 'coverage-guided selection', 'citation-guided': 'coverage-guided selection with citation leads',
           'screen-all': 'screen every retrieved record', 'coverage': 'coverage-guided selection',
           'citation_graph': 'citation-guided selection', 'screen_all': 'screen every retrieved record'}
ENDINGS = {'complete': 'Every record that could be screened was screened.',
           'access': 'Work ended when sources could not be obtained.',
           'time': 'Work ended at its time limit.',
           'budget': 'Work stopped when model usage ran out. The session can be resumed from its saved position.',
           'paper_target': 'Work ended when the paper target was reached.'}


def flow_entries(counts: Flow) -> list[Entry]:
    """Describe each stage of the record flow and each search's cut-off."""
    found, screened, sought = counts['identification'], counts['screening'], counts['retrieval']
    held = waiting(screened)
    result = [entry('Flow template', counts['template'])] if counts.get('template') else []
    if counts.get('differences'):
        result.append(entry('Not final', 'The stages disagree, so this flow is a draft:\n' + '\n'.join(counts['differences'])))
    for stage in dict.fromkeys(row['stage'] for row in counts.get('table') or []):
        result.append(entry(stage, '\n'.join(f"{row['label']}: {row['value']}" for row in counts['table'] if row['stage'] == stage)))
    chosen = counts['method']
    stop = chosen['interrupted'] or chosen['ended_by']
    result.append(entry('Selection method', '\n'.join(filter(None, [
        f"Requested: {METHODS.get(chosen['requested'], chosen['requested'] or 'not recorded')}",
        f"Recorded by the research session: {METHODS.get(chosen['recorded'], chosen['recorded'] or 'not recorded')}",
        f"Resumed after {_count(chosen['budget_stops'], 'stop', 'stops')} for model usage."
        if chosen['budget_stops'] and not chosen['interrupted'] else None]))))
    never = found['not_fetched']
    never = BOUNDS[found['not_fetched_bound']].format(f'{never:,}' if type(never) is int else never)
    result.append(entry('What ended the work', '\n'.join(filter(None, [
        ENDINGS.get(stop, f'Recorded as {stop}.' if stop else 'No ending was recorded.'),
        chosen['stopping_reason'],
        f"Remaining: {screened['awaiting']:,} retrieved records awaiting screening"
        + (f" ({held})" if held else '')
        + f", {sought['awaiting']:,} reports awaiting retrieval or full-text review"
        + f", {never} matches never fetched."]))))
    for cut in counts['cutoffs']:
        lines = [cut['search'], f"Last search: {cut['last_search'] or 'not recorded'}"]
        if cut['page_limit'] is not None:
            lines.append(f"Planned page limit: {cut['page_limit']}")
        lines.append(cut['ended'])
        result.append(entry(f"Search cut-off · {cut['source']}" + (f" round {cut['round']}" if cut['round'] is not None else ''),
                            '\n'.join(lines)))
    return result


KINDS = {'registration': 'registration', 'protocol': 'protocol', 'interim': 'interim report', 'primary': 'primary report',
         'follow_up': 'follow-up', 'secondary_analysis': 'secondary analysis', 'other': 'other report'}


def study_count(appendix: Appendix) -> StudyCount:
    """Count the distinct studies behind the included reports, from the current matches and full-text decisions."""
    from .study_table import distinct
    studies = appendix.get('studies') or {}
    memberships = {study['id']: [(m['reference_id'], m['match']) for m in study['reports']] for study in studies.values()}
    records = (appendix.get('records') or {}).get('records') or []
    included = {r['id'] for r in records if (r['full_text'] or {}).get('eligibility') in ('core', 'supporting')} if records \
        else {reference for pairs in memberships.values() for reference, _ in pairs}
    return distinct(memberships, included)


def count_entry(counted: StudyCount) -> Entry:
    """State the distinct-study count, or why it is not yet known."""
    if counted['count'] is None:
        return entry('Distinct studies', '\n'.join([f"Unknown for {_count(counted['included_reports'], 'included report', 'included reports')}.",
                                                    *counted['reasons']]))
    return entry('Distinct studies', '\n'.join([f"{_count(counted['count'], 'study', 'studies')} from "
                                                f"{_count(counted['included_reports'], 'included report', 'included reports')}.",
                                                *counted.get('uncertain', [])]))


def recount(appendix: Appendix) -> None:
    """Refresh the distinct-study count after decisions recorded since the appendix was saved."""
    if 'studies' not in appendix:
        return
    appendix['study_count'] = study_count(appendix)
    for section in appendix['sections']:
        if section['title'] == 'Reports and studies':
            section['entries'] = [count_entry(appendix['study_count']),
                                  *(e for e in section['entries'] if e['label'] != 'Distinct studies')]


def _quoted(quotes: list, linked: dict[str, Report] | None) -> list[Passage]:
    passages = []
    for quote in quotes:
        passage = Passage(source=quote['source'], text=quote['text'])
        read = (linked or {}).get(quote.get('reference_id'))
        if read is not None:
            passage['document'] = describe(read['copy'])
        passages.append(passage)
    return passages


def study_entries(studies: dict[str, Study], linked: dict[str, Report] | None = None) -> list[Entry]:
    """Give the evidence for each report matched to a study, apart from what studies share with each other."""
    result = []
    for study in studies.values():
        lines = [study['citation']] if study['citation'] else []
        lines.extend(f"Report {m['reference_id']} ({KINDS.get(m['kind'], 'kind not stated')}): match {m['match'] or 'not stated'}"
                     + (f". {m['basis']}" if m['basis'] else '') for m in study['reports'])
        lines.extend(study['resolutions'])
        result.append(entry(f"{study['id']} · study", '\n'.join(lines) or 'No report is linked to this study.',
                            [p for m in study['reports'] for p in _quoted(m['passages'], linked)]))
        result.extend(entry(f"{study['id']} · shares {link['shares'] or 'subjects'} with {link['study_id']}",
                            f"Status: {link['status'] or 'not stated'}" + (f". {link['basis']}" if link['basis'] else ''),
                            _quoted(link['passages'], linked))
                      for link in study['shared_with'])
    return result


def report_entries(linked: dict[str, Report], studies: dict[str, Study] | None = None) -> list[Entry]:
    """Name each report's database record, the copy read and the studies it was matched to, then each study's evidence."""
    result = []
    for identifier, report in linked.items():
        copy = report['copy']
        lines = [f"Database record: {copy['record'] or 'not recorded'}", f"Copy read: {describe(copy)}"]
        if copy['body_sha256']:
            lines.append(f"File SHA-256: {copy['body_sha256']}")
        if copy['text_sha256']:
            lines.append(f"Text SHA-256: {copy['text_sha256']}")
        lines.extend(f"Study {link['study_id']}: match {link['match'] or 'not stated'}" + (f". {link['basis']}" if link['basis'] else '')
                     for link in report['studies'])
        if not report['studies']:
            lines.append('No study was recorded for this report.')
        if report['registry_status']:
            lines.append(f"Registry status: {report['registry_status']}" + (', still under way' if report['ongoing'] else ''))
        result.append(entry(f'{identifier} · report read', '\n'.join(lines)))
    registered = [i for i, report in linked.items() if report['registry_status']]
    if registered:
        ongoing = [i for i in registered if linked[i]['ongoing']]
        result.insert(0, entry('Ongoing registry studies', ', '.join(ongoing) + '.' if ongoing else 'None of the registry records reported a study still under way.'))
    return result + study_entries(studies or {}, linked)


def claim_entries(graph: dict, linked: dict[str, Report] | None = None) -> list[Entry]:
    """Pair claims with the passages cited in the saved answer, and name the copy each passage came from."""
    evidence = {e['id']: e for e in rows(graph.get('evidence')) if e.get('id') and e.get('quote') and not e.get('navigation_id')}
    owners = {p['id']: p.get('source_id') for p in rows(graph.get('passages')) if isinstance(p.get('id'), str)}
    claims = []
    for claim in rows(graph.get('claims')):
        passages: list[Passage] = []
        for key in strings(claim.get('evidence_ids')):
            if key in evidence:
                record = evidence[key]
                passage = Passage(source=record.get('paragraph_id') or 'Source unknown', text=record['quote'])
                if record.get('anchored') is False:
                    passage['warning'] = 'Canary could not verify this quotation against the saved source text.'
                read = (linked or {}).get(owners.get(record.get('paragraph_id')))
                if read is not None:
                    passage['document'] = describe(read['copy'])
                passages.append(passage)
        missing = any(k not in evidence for k in strings(claim.get('evidence_ids')))
        text = claim.get('text') or 'Claim text was not recorded.'
        if missing:
            text += '\nThe record does not identify a unique passage for every citation.'
        claims.append(entry(claim.get('id') or 'Claim', text, passages))
    return claims


def _rate(value: dict | None) -> str:
    return f"{value['found']}/{value['total']}" if value else 'not scored'


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1]


UNEVALUATED = 'This configuration has not been evaluated.'
CHECKED = 'No separate check of this step was recorded.'
AUDITED = 'The audit session checked its claims. Reviewer roles lists any person who checked its decisions.'
PARTLY_AUDITED = 'The audit session checked some of its claims. Reviewer roles lists any person who checked its decisions.'
UNAUDITED = 'An audit session ran but no accepted check of its claims was recorded.'
EARLIER_AUDITED = 'An earlier audit round checked its claims. The last audit round recorded no accepted check.'
PARTS = {'research': 'Software made the screening, full-report and extraction decisions in this session.',
         'audit': "Software checked the research session's claims against their sources. It made no screening decisions.",
         'correction': 'Software revised the claims the audit disputed.'}
ATTEMPTS = {'research': 'Software was asked to make the screening, full-report and extraction decisions. No accepted result was recorded.',
            'audit': "Software was asked to check the research session's claims. No accepted check was recorded.",
            'correction': 'Software was asked to revise the claims the audit disputed. No accepted revision was recorded.'}
RETRIED = 'The receipt records a retry or capacity pause. The saved prompt covers only the initial instructions.'


def compile_report(workspace: Path | None) -> dict:
    """Read the run's compile report, which names the engine and prompt template it ran."""
    path = working_file(workspace, 'compile-report.json') if workspace is not None else None
    try:
        report = json.loads(path.read_bytes()) if path is not None else {}
    except (OSError, ValueError):
        report = {}
    return report if isinstance(report, dict) else {}


def evaluation_line(config: dict, workspace: Path | None) -> tuple[str, dict | None]:
    """State whether a reported evaluation tested this research session's configuration, and the newest result that did."""
    from . import evaluation_results
    return cite(evaluation_results.configuration_from(config, compile_report(workspace)))


def cite(configuration: dict) -> tuple[str, dict | None]:
    """State whether a reported evaluation tested a research configuration, and the newest result that did."""
    from . import evaluation_results
    try:
        found = evaluation_results.citation(configuration)
    except ValueError as error:
        return f'{UNEVALUATED} {error}.', None
    if found['status'] == 'tested':
        lines = []
        for result in found['results']:
            figures = [f"{s['review']} {s['mode']}, retrieval {_rate(s['retrieval'])}, screening {_rate(s['screening'])}" for s in result['screening']]
            if result['extraction']:
                figures.append(f"extraction matched {_rate(result['extraction']['matched'])} reference results")
            figures = '; '.join(figures)
            references = ', '.join(f"{r['id']} {r['version']}" for r in result['references'])
            line = f"Evaluated in {result['id']} on held-out reviews ({references}): {figures or 'no screening scored'}."
            single = evaluation_results.one_review(result['scope'])
            if single:
                line += ' ' + single
            changed = found['engine_differences'][result['id']]
            if changed:
                line += f" This run's {_listed(changed)} {'differs' if len(changed) == 1 and not changed[0].endswith('files') else 'differ'} from that evaluation."
            lines.append(line)
        return '\n'.join(lines), found['results'][0]
    if found['status'] == 'untested' and found['results']:
        named = [f"{r['id']} tested a different {_listed([k.replace('_sha256', '').replace('_', ' ') for k in found['differences'][r['id']]])}"
                 for r in found['results']]
        return f"{UNEVALUATED} " + '; '.join(named) + '.', None
    return UNEVALUATED, None


def translation_text(method: object) -> str:
    """A recorded translation method as prose, with each step it names on its own line."""
    if isinstance(method, dict):
        return '\n'.join(f"{str(step).replace('_', ' ').capitalize()}: {value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}"
                         for step, value in method.items())
    return method if isinstance(method, str) else json.dumps(method, ensure_ascii=False)


UNTRANSLATED = 'No published Canary evaluation tested translation.'


def translation_validation(evaluation: str | None) -> str:
    """Say that no evaluation tested translation, naming the one cited for the research session."""
    return UNTRANSLATED + (f' The evaluation cited for the research session, {evaluation}, did not test it.'
                           if evaluation else '')


def _delivered(revision: dict) -> bool:
    if revision.get('status') is not None:
        return False
    if revision['kind'] == 'audit':
        return any(isinstance(check, dict) and check.get('assessment') not in (None, 'not_checked')
                   for check in rows((revision.get('audit') or {}).get('claim_checks')))
    return bool(rows(revision.get('responses')))


def automation_entries(view: dict, selection: dict, workspace: Path | None) -> list[Entry]:
    """Describe the software, its prompt template and its part in each review step."""
    from .evaluation_results import configuration_from
    automation = []
    recorded = sessions(workspace) if workspace is not None else []
    template = configuration_from({}, compile_report(workspace))['prompt_template_sha256']
    attempted = any(session['configuration']['role'] == 'audit' for session in recorded)
    answer = view.get('answer') or {}
    audit = answer.get('audit') or {}
    accepted = audit.get('status') in ('complete', 'partial') and type(audit.get('checked_claims')) is int \
        and audit['checked_claims'] > 0
    outcomes = {(r['kind'], r['round']): _delivered(r) for r in rows(answer.get('claim_revisions'))
                if r.get('kind') in ('audit', 'correction') and type(r.get('round')) is int}
    last_audit = max((number for kind, number in outcomes if kind == 'audit'), default=None)
    earlier = any(done for (kind, number), done in outcomes.items() if kind == 'audit' and number != last_audit)
    audited = ((AUDITED if audit['status'] == 'complete' else PARTLY_AUDITED) if accepted
               else EARLIER_AUDITED if earlier else UNAUDITED if attempted else CHECKED)
    research_evaluation = None
    run = view.get('run') or {}
    for role in ('research', 'audit'):
        if run.get(role + '_model'):
            automation.append(entry(f'Configured {role} settings', run[role + '_model'] +
                                    ' · reasoning effort ' + (run.get(role + '_effort') or 'not recorded')))

    for session in recorded:
        config = session['configuration']
        name = ROLES[config['role']]
        if session['round'] is not None:
            name += f" · Round {int(session['round'])}"
        details = [f"{label}: {config[key] or 'not recorded'}" for key, label in
                   [('tool', 'Tool'), ('version', 'Version'), ('model', 'Model'), ('effort', 'Reasoning effort'),
                    ('prompt_sha256', 'Prompt SHA-256')]]
        details.append(f"Prompt template SHA-256: {template or 'not recorded'}")
        if session['exit_code'] is not None:
            details.append('Session completed.' if session['exit_code'] == 0 else 'Session stopped with an error.')
        number = int(session['round']) if session['round'] is not None else None
        finished = outcomes.get((config['role'], number))
        if finished is None:
            finished = session['exit_code'] in (0, None) and (config['role'] != 'audit' or accepted)
        details.append(PARTS[config['role']] if finished else ATTEMPTS[config['role']])
        details.append(audited if config['role'] == 'research' else CHECKED)
        if session['follow_up']:
            details.append(RETRIED)
        url, cited = session['evaluation'], None
        if url:
            details.append('Matching evaluation available.')
        elif config['role'] == 'research' and not session['follow_up']:
            line, cited = evaluation_line(config, workspace)
            details.append(line)
        else:
            details.append(UNEVALUATED)
        record = entry(name, '\n'.join(details))
        record['url'] = cited['url'] if cited else url
        record['evaluation'] = cited['id'] if cited else None
        if config['role'] == 'research' and session['round'] is None:
            research_evaluation = record['evaluation']
        automation.append(record)
    if audit:
        status = audit.get('status') or 'unknown'
        detail = f"Audit status: {status}."
        if status in ('complete', 'partial') and type(audit.get('checked_claims')) is int:
            detail += f" {audit.get('model') or 'Reviewer unknown'} checked {audit['checked_claims']} claims."
        automation.append(entry('Who checked the findings', detail))
    if not recorded:
        automation.append(entry('Software used', 'No session receipt was saved.'))
    translation = selection.get('translation_method')
    if translation:
        automation.append(entry('Translation', translation_text(translation) + '\n' + translation_validation(research_evaluation)))
    else:
        automation.append(entry('Translation', 'No translation method was recorded.'))
    return automation


STEPS = {'screening': 'Screening', 'full-report': 'Full-report check', 'extraction': 'Data extraction',
         'bias': 'Risk of bias', 'author-contact': 'Contact with study authors'}


def _count(number: int, one: str, many: str) -> str:
    return f'{number} {one if number == 1 else many}'


def role_entries(view: dict, selection: dict) -> list[Entry]:
    """Name who or what carried out each review step in the saved records."""
    run = view.get('run') or {}
    model = run.get('research_model')
    actor = 'the research session' + (f" ({model}, reasoning effort {run.get('research_effort') or 'not recorded'})"
                                      if model else '')
    graph = view.get('answer') or {}
    screened = len(rows(selection.get('decisions')))
    reviewed = len(rows((view.get('paper_selection') or {}).get('reviewed_papers')))
    results, studies = rows(graph.get('study_results')), rows(graph.get('studies'))
    audit = (graph.get('audit') or {}).get('status')
    sessions = '1: the research session.' if screened else 'No screening session was recorded.'
    if audit in ('complete', 'partial'):
        sessions += ' The claim audit checked findings and is not a screening session.'
    elif audit not in (None, 'not_run'):
        sessions += f' The claim audit ({audit}) is not a screening session.'

    return [entry(STEPS['screening'], f"Screened by {actor}: {_count(screened, 'record', 'records')}." if screened
                  else 'No screening decision was recorded.'),
            entry('Screening sessions', sessions),
            entry(STEPS['full-report'], f"Checked by {actor}: {_count(reviewed, 'report', 'reports')}." if reviewed
                  else 'No full-report check was recorded.'),
            entry(STEPS['extraction'], f"Extracted by {actor}: {_count(len(results), 'result', 'results')} from {_count(len(studies), 'study', 'studies')}."
                  if results else 'No data extraction was recorded.'),
            entry(STEPS['bias'], 'No risk-of-bias assessment was recorded.'),
            entry(STEPS['author-contact'], 'No attempt to confirm missing data with study authors was recorded.')]


def _actor(value: object) -> str | None:
    if not isinstance(value, dict):
        return None
    if value.get('kind') == 'software':
        return f"software {value.get('name')} ({value.get('model_version')}, prompt {value.get('prompt_reference')})"
    return f"{value.get('name')}, {value.get('role')} (self-declared)"


def _origin(decision: dict) -> str:
    proposer, decider, checker = (decision.get(key) or {} for key in ('proposed_by', 'decided_by', 'checked_by'))
    checked = {'person': ' A person checked it.', 'software': ' Software checked it.'}.get(checker.get('kind'), '')
    if decider.get('kind') == 'software':
        return 'Software made this decision.' + (checked or ' No one checked it.')
    if decider.get('kind') == 'person':
        return ('A person decided after a software suggestion.' if proposer.get('kind') == 'software'
                else 'A person made this decision.') + checked
    return ('Software suggested this decision.' if proposer.get('kind') == 'software'
            else 'A person proposed this decision.') + ' No one has decided it yet.'


def _superseded(identifier: str, replaced: dict[str, str], proposals: set[str]) -> bool:
    successor = replaced.get(identifier)
    while successor is not None:
        if successor not in proposals:
            return True
        successor = replaced.get(successor)
    return False


DRAFTED = {'bias': 'risk-of-bias assessment', 'missing': 'missing-results assessment', 'certainty': 'certainty rating'}
DRAFTS_UNTESTED = ('The software drafts listed below have not been tested: no published evaluation covers them yet. '
                   'Each counts only as the decision of the person named.')


def recorded_roles(entries: list[dict]) -> list[Entry]:
    """List the decision history for each review step, keeping replaced and competing decisions."""
    from .review_history import subject_id
    subjects: dict[str, str] = {}
    replaced: dict[str, str] = {}
    grouped: dict[str, list[dict]] = {}
    proposals = {row['id'] for row in entries if row['decision']['status'] == 'proposed'}
    for row in entries:
        subject = subjects[row['id']] = subject_id(row, subjects.get(row.get('replaces'), row['id']))
        if row.get('replaces'):
            replaced[row['replaces']] = row['id']
        if subject.partition(':')[0] in STEPS:
            grouped.setdefault(subject, []).append(row)
    result = []
    for subject, history in grouped.items():
        step, _, item = subject.partition(':')
        lines = []
        for row in history:
            decision = row['decision']
            status = 'proposed, not checked' if decision['status'] == 'proposed' else decision['status']
            parts = [f"Entry {row['id']}: {decision['judgement']} ({status}), recorded {row['recorded_at']}"]
            parts.extend(f'{label} {_actor(decision.get(key))}' for key, label in
                         [('proposed_by', 'proposed by'), ('decided_by', 'decided by'), ('checked_by', 'checked by')]
                         if _actor(decision.get(key)))
            line = '; '.join(parts) + '. ' + _origin(decision) + ' ' + decision['reason']
            if row.get('replaces'):
                line += f" Replaces entry {row['replaces']}."
            if row['id'] in replaced:
                successor = replaced[row['id']]
                line += (f" Entry {successor} proposes a replacement." if successor in proposals
                         else f" Replaced by entry {successor}.")
            lines.append(line)
        current = {row['decision']['judgement'] for row in history if row['decision']['status'] not in ('proposed', 'rejected')
                   and not _superseded(row['id'], replaced, proposals)}
        if len(current) > 1:
            lines.append('The current decisions disagree. No resolution was recorded.')
        separate = {_actor(row['decision']['decided_by']) for row in history
                    if not row.get('replaces') and row['decision'].get('decided_by')}
        if len(separate) > 1:
            lines.append('Independence unknown: the record does not say whether these reviewers saw each other\'s decisions.')
        result.append(entry(f'{STEPS[step]} · {item}', '\n'.join(lines)))
    screeners = list(dict.fromkeys(_actor(row['decision']['decided_by']) for subject, history in grouped.items()
                                   if subject.startswith('screening:') for row in history
                                   if row['decision'].get('decided_by')))
    if screeners:
        result.insert(0, entry('Recorded screening decision-makers',
                               f"{len(screeners)}: " + '; '.join(str(name) for name in screeners) + '.'))
    drafted = [(row, subjects[row['id']]) for row in entries if subjects[row['id']].partition(':')[0] in DRAFTED
               and row['decision']['status'] in ('accepted', 'modified') and not _superseded(row['id'], replaced, proposals)
               and (row['decision'].get('proposed_by') or {}).get('kind') == 'software']
    if drafted:
        result.append(entry('Drafted assessments', DRAFTS_UNTESTED + '\n' + '\n'.join(
            f"Entry {row['id']}, the {DRAFTED[subject.partition(':')[0]]} of {subject.partition(':')[2]}: drafted by "
            f"{_actor(row['decision']['proposed_by'])}; {'accepted' if row['decision']['status'] == 'accepted' else 'edited'} "
            f"and decided by {_actor(row['decision']['decided_by'])}." for row, subject in drafted)))
    return result


def _history(entries: list[dict]) -> tuple[dict[str, list[dict]], dict[str, str], set[str]]:
    from .review_history import subject_id
    subjects: dict[str, str] = {}
    replaced: dict[str, str] = {}
    by_subject: dict[str, list[dict]] = {}
    for row in entries:
        subjects[row['id']] = subject_id(row, subjects.get(row.get('replaces'), row['id']))
        by_subject.setdefault(subjects[row['id']], []).append(row)
        if row.get('replaces'):
            replaced[row['replaces']] = row['id']
    return by_subject, replaced, {row['id'] for row in entries if row['decision']['status'] == 'proposed'}


def _standing(rows: list[dict], replaced: dict[str, str], proposals: set[str]) -> list[dict]:
    return [row for row in rows if row['id'] not in proposals and row['decision']['status'] != 'rejected'
            and not _superseded(row['id'], replaced, proposals)]


def match(appendix: Appendix, entries: list[dict]) -> None:
    """Apply recorded decisions that join a report to a study or split it into its own, keeping the earlier match."""
    saved = appendix.get('studies')
    if not saved:
        return
    by_subject, replaced, proposals = _history(entries)
    original = {identifier: Study(study, reports=list(study['reports'])) for identifier, study in saved.items()}
    changed = False
    for subject, rows in by_subject.items():
        if not subject.startswith('study-match:'):
            continue
        reference = subject.partition(':')[2]
        standing = _standing(rows, replaced, proposals)
        if not standing:
            continue
        members = [(study, member) for study in saved.values() for member in study['reports'] if member['reference_id'] == reference]
        before = '; '.join(f"study {study['id']}, match {member['match'] or 'not stated'}"
                           + (f" ({member['basis'].rstrip('.')})" if member['basis'] else '') for study, member in members) or 'no study'
        if len({str(row['decision']['judgement']) for row in standing}) > 1:
            line = f"Recorded decisions on {reference} disagree: " + '; '.join(
                f"{row['decision']['judgement']} by {_actor(row['decision'].get('decided_by')) or 'Unknown'}"
                + (f" ({row['decision']['reason'].rstrip('.')})" if row['decision'].get('reason') else '') for row in standing) + '.'
            if not members:
                members = [(saved.setdefault(reference, Study(id=reference, citation=None, subject=None, reports=[], shared_with=[],
                                                              resolutions=[])),
                            Member(reference_id=reference, kind=None, match=None, basis=None, passages=[]))]
                members[0][0]['reports'].append(members[0][1])
            for study, member in members:
                member['match'] = 'disputed'
                study['resolutions'].append(line)
            changed = True
            continue
        row = standing[-1]
        target = str(row['decision']['judgement'])
        if target != 'separate' and target not in saved:
            line = (f"A recorded decision by {_actor(row['decision'].get('decided_by')) or 'Unknown'} joins {reference} to study "
                    f"{target}, which is not among the recorded studies, so the match stands as recorded. "
                    f"Reason given: {row['decision']['reason']}")
            for study, _ in members:
                study['resolutions'].append(line)
            changed = changed or bool(members)
            continue
        destination = reference if target == 'separate' else target
        template = members[0][1] if members else Member(reference_id=reference, kind=None, match=None, basis=None, passages=[])
        for study, _ in members:
            study['reports'] = [m for m in study['reports'] if m['reference_id'] != reference]
        study = saved.setdefault(destination, Study(id=destination, citation=None, subject=members[0][0]['subject'] if members else None,
                                                    reports=[], shared_with=[], resolutions=[]))
        study['reports'].append(Member(template, match='confirmed', basis=row['decision']['reason']))
        line = (('Split ' + reference + ' into its own study' if target == 'separate' else f'Joined {reference} to study {destination}')
                + f" by {_actor(row['decision'].get('decided_by')) or 'Unknown'}, recorded {row['recorded_at']}: {row['decision']['reason']} "
                + f"Before: {before}.")
        for affected in {id(s): s for s in [study, *(s for s, _ in members)]}.values():
            affected['resolutions'].append(line)
        changed = True
    if not changed:
        return
    homes = {member['reference_id']: study['id'] for study in saved.values() for member in study['reports']}
    gone = {identifier: {homes.get(m['reference_id']) for m in original[identifier]['reports']} - {None}
            for identifier, study in saved.items() if not study['reports'] and original.get(identifier, study)['reports']}
    for identifier, places in gone.items():
        leaving = saved.pop(identifier)
        heir = saved.get(next(iter(places))) if len(places) == 1 else None
        for link in leaving['shared_with']:
            if heir is None:
                continue
            if link['study_id'] == heir['id']:
                heir['resolutions'].append(f"The {link['shares'] or 'subjects'} {identifier} shared with {heir['id']} are no longer "
                                           f"a separate link: {identifier}'s reports were joined to {heir['id']}.")
            elif all(other['study_id'] != link['study_id'] for other in heir['shared_with']):
                heir['shared_with'].append(link)
                heir['resolutions'].append(f"The {link['shares'] or 'subjects'} {identifier} shared with {link['study_id']} now belong to "
                                           f"{heir['id']}, where its reports were joined.")
    for study in saved.values():
        kept = []
        for link in study['shared_with']:
            if link['study_id'] not in gone:
                kept.append(link)
                continue
            places = gone[link['study_id']]
            if places == {study['id']}:
                study['resolutions'].append(f"The {link['shares'] or 'subjects'} shared with {link['study_id']} are no longer a separate "
                                            f"link: {link['study_id']}'s reports were joined to {study['id']}.")
            elif len(places) == 1:
                kept.append(Shared(link, study_id=next(iter(places))))
                study['resolutions'].append(f"The {link['shares'] or 'subjects'} shared with {link['study_id']} now point to "
                                            f"{next(iter(places))}, where its reports were joined.")
            else:
                kept.append(link)
                study['resolutions'].append(f"Study {link['study_id']} no longer exists after the recorded resolutions; "
                                            'its reports went to more than one study.')
        study['shared_with'] = kept
    linked = appendix.get('reports') or {}
    for reference, report in linked.items():
        report['studies'] = [StudyLink(study_id=study['id'], match=member['match'], basis=member['basis'])
                             for study in saved.values() for member in study['reports'] if member['reference_id'] == reference]
    for section in appendix['sections']:
        if section['title'] == 'Reports and studies':
            section['entries'] = report_entries(linked, saved)


def settle(appendix: Appendix, entries: list[dict]) -> None:
    """Give each screened record its final decision, naming who made it and any software suggestion behind it."""
    accounted = appendix.get('records')
    if not accounted:
        return
    by_subject, replaced, _ = _history(entries)
    decided = {i for i in accounted['unscreened'] if 'screening:' + i in by_subject or 'full-report:' + i in by_subject}
    accounted['records'].extend(unscreened_record(i) for i in accounted['unscreened'] if i in decided)
    accounted['unscreened'] = [i for i in accounted['unscreened'] if i not in decided]
    for section in appendix['sections']:
        for row in section['entries']:
            if section['title'] == 'Screening and access' and row['label'] == 'Records left unscreened' and accounted['unique'] is not None:
                row['text'] = str(len(accounted['unscreened']))
    ledger_records = accounted['records']
    screening_section = next((section for section in appendix['sections'] if section['title'] == 'Screening and access'), None)
    if screening_section is None:
        screening_section = dict(title='Screening and access', entries=[])
        appendix['sections'].append(screening_section)
    proposals = {row['id'] for row in entries if row['decision']['status'] == 'proposed'}
    texts = {e['label'].partition(' · ')[0]: e for s in appendix['sections'] if s['title'] == 'Screening and access'
             for e in s['entries'] if ' · ' in e['label'] and not e['label'].endswith(('access', 'full-paper review'))}
    for record in ledger_records:
        history = by_subject.get('screening:' + record['id'], [])
        standing = [row for row in history if row['id'] not in proposals and not _superseded(row['id'], replaced, proposals)]
        current = [row for row in standing if row['decision']['status'] != 'rejected']
        rejections = [row for row in standing if row['decision']['status'] == 'rejected']
        overruled = bool(record['screening']) and any(
            row['decision']['judgement'] == record['screening']['decision'] for row in rejections)
        pending = next((row for row in reversed(history) if row['id'] in proposals
                        and not _superseded(row['id'], replaced, proposals)), None)
        suggestion = (pending['decision']['judgement'] if pending and (pending['decision'].get('proposed_by') or {}).get('kind') == 'software'
                      else None)
        judgements = {row['decision']['judgement'] for row in current}
        if len(judgements) > 1:
            final = Final(decision=None, decided_by=None, recorded_at=None, pending=suggestion, software_suggested=False, decider=None,
                          disagreeing=[f"{row['decision']['judgement']} by {_actor(row['decision'].get('decided_by')) or 'Unknown'}"
                                       for row in current])
        elif current:
            row = current[-1]
            decision = row['decision']
            final = Final(decision=decision['judgement'], decided_by=_actor(decision.get('decided_by')) or 'Unknown',
                          recorded_at=row['recorded_at'], pending=suggestion, disagreeing=[],
                          decider='person' if (decision.get('decided_by') or {}).get('kind') == 'person' else 'software',
                          software_suggested=(decision.get('proposed_by') or {}).get('kind') == 'software')
        elif (record['screening'] and not overruled) or not (suggestion or rejections):
            if not record['screening']:
                continue
            screening = record['screening']
            final = Final(decision=screening['decision'], recorded_at=screening['recorded_at'], pending=suggestion,
                          decided_by='software alone' if screening['decided_by'] == 'software_only' else 'the research session',
                          software_suggested=False, disagreeing=[],
                          decider='software' if screening['decided_by'] == 'software_only' else 'session')
        else:
            final = Final(decision=None, decided_by=None, recorded_at=None, pending=suggestion, software_suggested=False,
                          disagreeing=[], decider=None)
        record['final'] = final
        rejected = [f"{_actor(row['decision'].get('decided_by')) or 'Unknown'} rejected {row['decision']['judgement']}, "
                    f"recorded {row['recorded_at']}." for row in rejections]
        shown = texts.get(record['id'])
        if shown is None and record['id'] in decided:
            shown = entry(f"{record['id']} · {final['decision'] or 'awaiting screening'}",
                          'Recorded in the decision history after the appendix was saved.')
            screening_section['entries'].append(shown)
        if shown is None:
            continue
        if final['disagreeing']:
            shown['text'] += '\nNo final decision: the current decisions disagree (' + '; '.join(final['disagreeing']) + ').'
        elif final['decision'] is not None:
            shown['text'] += (f"\nFinal decision: {final['decision']} by {final['decided_by']}"
                              + (f", recorded {final['recorded_at']}" if final['recorded_at'] else '')
                              + (', after a software suggestion.' if final['software_suggested'] else '.'))
        for line in rejected:
            shown['text'] += '\n' + line
        if final['decision'] is None and not final['disagreeing'] and rejections and not suggestion:
            shown['text'] += '\nNo replacement decision was recorded.'
        if suggestion:
            shown['text'] += f"\nSoftware suggested {suggestion}. No one has decided it yet."
    _reread(appendix, accounted, by_subject, replaced, proposals)


FULL_REPORT = {'exclude': 'irrelevant', 'irrelevant': 'irrelevant', 'core': 'core', 'supporting': 'supporting',
               'preview': 'preview', 'uncertain': 'uncertain', 'include': None}


def _reread(appendix: Appendix, accounted: Ledger, by_subject: dict[str, list[dict]], replaced: dict[str, str],
            proposals: set[str]) -> None:
    read = set(appendix.get('read_by_canary') or [])
    changed = False
    for record in accounted['records']:
        standing = [row for row in by_subject.get('full-report:' + record['id'], []) if row['id'] not in proposals
                    and row['decision']['status'] != 'rejected' and not _superseded(row['id'], replaced, proposals)]
        if not standing:
            continue
        saved = record['full_text'] or {}
        kept = saved.get('eligibility') if saved.get('eligibility') in ('core', 'supporting') else 'supporting'
        roles = [FULL_REPORT.get(str(row['decision']['judgement']).lower(), 'uncertain') or kept for row in standing]
        actors = [_actor(row['decision'].get('decided_by')) or 'Unknown' for row in standing]
        if len(set(roles)) > 1:
            eligibility, decided_by = 'uncertain', None
            reason = 'The current full-report decisions disagree: ' + '; '.join(
                f"{row['decision']['judgement']} by {actor}" for row, actor in zip(standing, actors)) + '.'
        else:
            eligibility, reason, decided_by = roles[-1], standing[-1]['decision']['reason'], actors[-1]
        record['full_text'] = FullText(eligibility=eligibility, reason=reason, studies=saved.get('studies') or [],
                                       decided_by=decided_by, read_by=list(dict.fromkeys(actors)),
                                       **({} if saved or record['id'] in read else {'read_by_canary': False}))
        changed = True
    if changed:
        accounted.update(outcomes(accounted['records']))
        for section in appendix['sections']:
            if section['title'] == 'Full-text outcomes':
                section['entries'] = outcome_entries(accounted)


def with_history(appendix: Appendix, entries: list[dict]) -> Appendix:
    """Add protocol approvals and the review decision history, including decisions recorded after compaction."""
    from .review_protocol import approval_records
    versions = appendix.get('protocol_versions', [])
    if versions:
        decisions = approval_records(versions, entries)
        details = []
        for version in versions:
            records = [r for r in decisions if r['version'] == version['sha256']]
            label = f"Protocol version {version['number']}"
            if not any(r['decision']['status'] == 'accepted' for r in records):
                details.append(entry(label, 'No approval recorded.'))
            details.append(entry('Decision subject for ' + label.lower(), 'protocol:' + version['sha256']))
            for record in records:
                decision = record['decision']
                actor = decision.get('decided_by') or decision.get('proposed_by') or {}
                details.append(entry(label, f"{decision['status'].capitalize()} · "
                                            f"{actor.get('name', 'Unknown')} · {record['recorded_at']} · {decision['reason']}"))
        appendix['sections'].append(dict(title='Protocol approval', entries=details))
    settle(appendix, entries)
    match(appendix, entries)
    recount(appendix)
    mark_unheld(appendix)
    if appendix.get('records'):
        groups = {study['id']: {m['reference_id'] for m in study['reports']} for study in appendix['studies'].values()} \
            if 'studies' in appendix else None
        appendix['flow'] = flow(appendix.get('searches') or [], appendix['records'], groups,
                                (appendix.get('study_count') or {}).get('count'))
        appendix['sections'].append(dict(title='Record flow', entries=flow_entries(appendix['flow'])))
    appendix['disclosures'] = collect_disclosures(appendix.get('disclosed'), entries)
    appendix['sections'].append(dict(title='Disclosures', entries=disclosure_entries(
        appendix['disclosures'], appendix.get('declaration') or ('read' if appendix.get('disclosed') is not None else 'older'))))
    roles = recorded_roles(entries)
    if not roles:
        return appendix
    section = next((s for s in appendix['sections'] if s['title'] == 'Reviewer roles'), None)
    if section is None:
        section = dict(title='Reviewer roles', entries=[])
        appendix['sections'].append(section)
    for step, name in STEPS.items():
        items = sum(1 for role in roles if role['label'].startswith(name + ' · '))
        summary = next((e for e in section['entries'] if e['label'] == name), None)
        if not items or summary is None:
            continue
        recorded = f"The decision history records {_count(items, 'item', 'items')}, listed below."
        summary['text'] = recorded if summary['text'].startswith('No ') else summary['text'] + ' ' + recorded
    section['entries'].extend(roles)
    return appendix


def _protocol_text(value: object) -> str:
    if isinstance(value, dict):
        return ' · '.join(f"{key.replace('_', ' ')}: {_protocol_text(part)}" for key, part in value.items()) or 'None'
    if isinstance(value, list):
        return ', '.join(_protocol_text(part) for part in value) or 'None'
    return str(value) if value is not None else 'Unspecified'


def _protocol_changes(label: str, before: object, after: object) -> list[Entry]:
    if before == after:
        return []
    changes = []
    if isinstance(before, dict) and isinstance(after, dict):
        for key in dict.fromkeys([*before, *after]):
            field = (label + ' · ' if label else '') + key.replace('_', ' ').capitalize()
            if key not in before:
                changes.append(entry('Added · ' + field, _protocol_text(after[key])))
            elif key not in after:
                changes.append(entry('Removed · ' + field, _protocol_text(before[key])))
            else:
                changes.extend(_protocol_changes(field, before[key], after[key]))
    elif isinstance(before, list) and isinstance(after, list):
        remaining = list(after)
        for item in before:
            if item in remaining:
                remaining.remove(item)
            else:
                changes.append(entry('Removed · ' + label, _protocol_text(item)))
        changes.extend(entry('Added · ' + label, _protocol_text(item)) for item in remaining)
        if not changes:
            changes.append(entry('New order · ' + label, _protocol_text(after)))
    else:
        changes.extend([entry('Previously · ' + label, _protocol_text(before)),
                        entry('Now · ' + label, _protocol_text(after))])
    return changes


def _query_text(query: dict) -> str:
    details = [f"{k.replace('_', ' ').capitalize()}: {_protocol_text(v)}"
               for k, v in query.items() if k not in ('id', 'search') and v]
    return '\n'.join([query['search'], *details])


def _identified_queries(value: object) -> bool:
    return (isinstance(value, list) and all(isinstance(q, dict) and isinstance(q.get('id'), str)
            and isinstance(q.get('search'), str) for q in value) and len({q['id'] for q in value}) == len(value))


def _amendment(previous: dict, version: dict) -> Section:
    entries = []
    old, new = previous['plan'], version['plan']
    for key in dict.fromkeys([*old, *new]):
        if key == 'queries' and _identified_queries(old.get(key)) and _identified_queries(new.get(key)):
            before = {q['id']: q for q in old[key]}
            after = {q['id']: q for q in new[key]}
            for identifier in dict.fromkeys([*before, *after]):
                if identifier not in before:
                    entries.append(entry('Added search · ' + identifier, _query_text(after[identifier])))
                elif identifier not in after:
                    entries.append(entry('Removed search · ' + identifier, _query_text(before[identifier])))
                else:
                    entries.extend(_protocol_changes(identifier, before[identifier], after[identifier]))
            common = before.keys() & after.keys()
            if [i for i in before if i in common] != [i for i in after if i in common]:
                entries.append(entry('New search order', ', '.join(after)))
        else:
            entries.extend(_protocol_changes('', {key: old[key]} if key in old else {},
                                             {key: new[key]} if key in new else {}))
    entries.extend([entry('Reason', version['reason'] or 'Not recorded'),
                    entry('Timing', version['stage']), entry('Recorded by Canary', version['recorded_at'])])
    return dict(title=f"Protocol amendment {version['number'] - 1}", entries=entries)


def _run_spec(workspace: Path | None) -> tuple[dict | None, str]:
    """The saved research declaration and whether it was read, is missing or could not be read."""
    path = working_file(workspace, 'run-spec.json') if workspace is not None else None
    if path is None:
        return None, 'missing'
    try:
        spec = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None, 'unreadable'
    return (spec, 'read') if isinstance(spec, dict) else (None, 'unreadable')


def disclosure_entries(disclosed: list[Disclosure], declaration: str) -> list[Entry]:
    """State every disclosure field, what supplied it and whether a reader can open what it points to."""
    result = [entry('Recording a disclosure', 'Use the disclosure form in Review decisions, or record a decision with '
                                              f'subject ID {PREFIX}FIELD, where FIELD is the name given in the API guide.')]
    if declaration == 'unreadable':
        result.append(entry('Research declaration', 'Canary could not read the saved research declaration, so a declared '
                                                    'registration is not shown; the rationale and amendments come from the '
                                                    'saved protocol.'))
    elif declaration == 'older':
        result.append(entry('Research declaration', 'This appendix was saved before Canary read disclosures from the '
                                                    'research declaration. The rationale and amendments come from the saved '
                                                    'protocol where it was kept; a declared registration appears only under '
                                                    'Protocol registration.'))
    for item in disclosed:
        lines = []
        if item['status'] == 'disagreeing':
            lines.append('The recorded statements disagree. Each is listed below.')
        for statement in item['statements']:
            shown = statement_lines(statement)
            lines.extend(shown[:-1] if statement['warning'] else shown)
            lines.append('Source: research declaration' if statement['source'] == 'declaration' else
                         f"Recorded by: {statement['by'] or 'Unknown'}, {statement['recorded_at'] or 'time not recorded'}")
            if statement['warning']:
                lines.append(statement['warning'])
        if item['status'] == 'unanswered':
            lines.append('Not answered.')
        result.append(entry(item['label'], '\n'.join(lines)))
    return result


def planned_searches(plan: dict, progress: dict) -> dict:
    """Each planned search with whether it finished, and each additional source's search status, from the saved progress."""
    states = {key: value for key, value in (progress.get('queries') or {}).items() if isinstance(value, dict)}
    planned = {q['id']: q for q in rows(plan.get('queries')) if isinstance(q.get('id'), str)}
    identifiers = [*planned, *states]
    queries = []
    for identifier in dict.fromkeys(identifiers):
        state = states.get(identifier, {})
        failure = state.get('failure') or (f"HTTP {state['failure_status']}" if state.get('failure_status') else None)
        queries.append(dict(query_id=identifier, source=state.get('source') or planned.get(identifier, {}).get('source') or progress.get('adapter') or 'openalex',
                            pages=state.get('pages') if type(state.get('pages')) is int else 0,
                            matched=state.get('matched') if type(state.get('matched')) is int else None,
                            complete=state.get('complete') is True, failure=failure if isinstance(failure, str) else None))
    sources = [dict(source=row.get('source'), label=row.get('label'), status=row.get('status'))
               for row in rows(progress.get('additional_sources'))]
    return dict(recorded=bool(states), queries=queries, sources=sources)


def report(view: dict, workspace: Path | None, inventory: list[dict] | None = None, engine: dict | None = None) -> Appendix:
    """Assemble the appendix from the projection and available working records."""
    graph = view.get('answer') or {}
    plan = view.get('query_net') or {}
    coverage = view.get('coverage') or {}
    selection = (view.get('paper_selection') or {}).get('selection') or {}
    progress = coverage.get('search_progress') or {}
    missing = []
    for name, target in [('question-plan.json', plan), ('search-progress.json', progress), ('selection.json', selection)]:
        if not target:
            path = working_file(workspace, name)
            if path is not None:
                try:
                    saved = json.loads(path.read_bytes())
                except (ValueError, OSError):
                    saved = None
                if isinstance(saved, dict):
                    target.update(saved)
                else:
                    missing.append(entry(name, f'Canary could not read the saved {name} record.'))
    from .review_protocol import history_file, versions as read_versions, outcome_definitions
    history = history_file(workspace, inventory)
    versions = read_versions(history) if history else []
    protocol_sections = []
    for index, version in enumerate(versions):
        if index:
            protocol_sections.append(_amendment(versions[index - 1], version))
            continue
        protocol_entries = []
        saved_plan = version['plan']
        title = 'Original protocol' if version['original'] else 'Earliest retained protocol'
        protocol_entries.extend([entry('Question', saved_plan['question']),
                                 entry('Recorded by Canary', version['recorded_at']),
                                 entry('Timing', version['stage'])])
        if version['author'] != 'Not recorded':
            protocol_entries.append(entry('Protocol author', version['author']))
        for field, label in [('rationale', 'Rationale'), ('other_variables', 'Other variable'),
                             ('study_groups', 'Study group'), ('result_selection', 'Choosing results'),
                             ('missing_information', 'Missing information')]:
            texts = strings(saved_plan.get(field))
            if not texts and saved_plan.get(field) == []:
                texts = ['None recorded in the plan.']
            protocol_entries.extend(entry(label, text) for text in texts)
        if saved_plan.get('outcomes') == []:
            protocol_entries.append(entry('Outcome', 'None recorded in the plan.'))
        for outcome in version.get('outcomes') or outcome_definitions(saved_plan.get('outcomes', [])):
            details = [f"{label}: {outcome[field]}" for field, label in
                       [('unit', 'Unit'), ('time_point', 'Time point'), ('effect_measure', 'Effect measure')]
                       if outcome[field] is not None]
            protocol_entries.append(entry('Outcome', ' · '.join([outcome['name'], *details])))
        protocol_entries.extend(criteria_entries(saved_plan))
        protocol_sections.append(dict(title=title, entries=protocol_entries))
    spec, declaration = _run_spec(workspace)
    if versions:
        registration = (spec or {}).get('registration')
        registration = registration if isinstance(registration, dict) else {}
        status = registration.get('status')
        if declaration == 'unreadable':
            details = [entry('Registration', 'Canary could not read the saved research declaration, so the registration is not shown.')]
        elif status == 'registered':
            details = [entry('Registry', registration['registry']), entry('Identifier', registration['identifier'])]
            if registration.get('registered_on'):
                details.append(entry('Date reported in the registry', registration['registered_on']))
            if registration.get('record_url'):
                details.append(entry('Registry record supplied by the author', registration['record_url']))
        else:
            details = [entry('Registration', 'Declared unregistered.' if status == 'unregistered'
                             else 'Registration status was not recorded.')]
        protocol_sections.append(dict(title='Protocol registration', entries=details))
    warnings = []
    query_rows = supplements(searches(workspace, progress, plan.get('queries') or [], warnings=warnings), versions)
    search = search_entries(query_rows, selection, versions)
    leads = coverage.get('citation_leads')
    if not isinstance(leads, dict):
        path = working_file(workspace, 'citation-leads.json')
        try:
            leads = json.loads(path.read_bytes()) if path is not None else None
        except (OSError, ValueError):
            leads = None
    leads = leads if isinstance(leads, dict) else {}
    if leads:
        search.append(citation_entry(leads))
    sources = {row['query_id']: row['source'] for row in query_rows if row['attempted']}
    search.extend(entry('Incomplete request log', warning) for warning in warnings)
    attempted = [row for row in query_rows if row['attempted']]
    accounted = ledger(workspace, selection, rows((view.get('paper_selection') or {}).get('reviewed_papers')),
                       sum(row['retrieved'] for row in attempted if type(row['retrieved']) is int) if attempted else None,
                       any(row['retrieved_partial'] or type(row['retrieved']) is not int for row in attempted))
    linked, grouped = linked_reports(graph), linked_studies(graph)
    counted = study_count(dict(studies=grouped, records=accounted))
    return dict(question=graph.get('question') or plan.get('question') or view.get('seed') or '',
                protocol_versions=versions, searches=query_rows, planned=planned_searches(plan, progress),
                records=accounted, reports=linked, studies=grouped, study_count=counted,
                read_by_canary=sorted(read_references(graph)),
                disclosed=declared(spec, versions) if workspace is not None else None, declaration=declaration,
                sections=([dict(title='Limits of the saved record', entries=missing)] if missing else []) +
                         protocol_sections +
                         [dict(title='Current eligibility' if len(versions) > 1 else 'Eligibility',
                               entries=criteria_entries(plan)),
                          dict(title='Searches', entries=search),
                          dict(title='Screening and access', entries=screening_entries(view, selection, coverage, workspace, sources, leads, accounted)),
                          dict(title='Full-text outcomes', entries=outcome_entries(accounted)),
                          dict(title='Reviewer roles', entries=role_entries(view, selection)),
                          dict(title='Automation and checks', entries=automation_entries(view, selection, workspace)),
                          dict(title='Reports and studies', entries=[count_entry(counted), *report_entries(linked, grouped)]),
                          dict(title=SYNTHESES, entries=synthesis_entries(graph, engine if engine is not None else _engine(workspace))),
                          dict(title='Claims and supporting passages', entries=claim_entries(graph, linked))])


SYNTHESES = 'Syntheses'
CHECKED_MODELS = {'inverse_variance_fixed': 'inverse-variance fixed-effect', 'dersimonian_laird_random': 'DerSimonian–Laird random-effects',
                  'other': 'other-model'}
REPRODUCTION = {'reproduced': 'Canary recomputed the {} analysis, and its result matches the recorded one.',
                'differs': 'Canary recomputed the {} analysis, and its result differs from the recorded one.',
                'incomplete': 'Canary recomputed the {} analysis, and its result matches; the record leaves out some of its figures.',
                'not_recomputed': 'Canary did not recompute the {} analysis.'}


def synthesis_entries(graph: dict, engine: dict | None) -> list[Entry]:
    """Say who grouped the studies into each synthesis, and how each statistical synthesis was computed and checked."""
    syntheses = rows(graph.get('syntheses'))
    if not syntheses:
        return [entry('Syntheses', 'No synthesis was recorded.')]
    code = ((engine or {}).get('sources') or {}).get('meta_analysis.py')
    pooling = (f"Canary's own pooling code, meta_analysis.py SHA-256 {code}, as recorded when the run was compiled."
               if code else "The version of Canary's pooling code was not recorded for this run.")
    imported = {}
    for record in rows(graph.get('analysis_imports')):
        imported.setdefault(record.get('synthesis_id'), []).append(record)
    result = [entry('Grouping of studies', 'The research session grouped the studies into syntheses and recorded '
                                           'why each group was combined or kept apart.')]
    for synthesis in syntheses:
        method = synthesis.get('method') or {}
        grouping = synthesis.get('grouping') or {}
        lines = [f"Grouping: {grouping.get('decision') or 'not recorded'}, by the research session. "
                 f"Reason: {grouping.get('reason') or 'none recorded'}",
                 f"Method: {method.get('kind') or 'not recorded'}." + (f" {method['description']}" if method.get('description') else '')]
        statistics = synthesis.get('statistics')
        if isinstance(statistics, dict):
            lines.append(f"Computed by the research session with {statistics.get('software') or 'unrecorded software'} "
                         f"{statistics.get('software_version') or '(version not recorded)'}.")
            for check in rows(synthesis.get('reproduction')):
                name = CHECKED_MODELS.get(check.get('model'), str(check.get('model')))
                lines.append(REPRODUCTION.get(check.get('status'), 'Canary checked the {} analysis: ' + str(check.get('status')) + '.').format(name))
            if rows(synthesis.get('reproduction')):
                lines.append(pooling)
        for record in imported.get(synthesis.get('id'), []):
            lines.append(f"Imported analysis {record.get('id')}, {record.get('file_name') or 'file name not recorded'} "
                         f"(SHA-256 {record.get('file_sha256')}), kept as recorded: computed with "
                         f"{record.get('software') or 'unrecorded software'} {record.get('software_version') or ''}".rstrip() + '.')
        result.append(entry(f"{synthesis.get('id')} · {synthesis.get('outcome') or 'Outside the planned outcomes'}", '\n'.join(lines)))
    return result


def _engine(workspace: Path | None) -> dict | None:
    path = working_file(workspace, 'compile-report.json') if workspace is not None else None
    try:
        value = json.loads(path.read_bytes()) if path is not None else None
    except (OSError, ValueError):
        return None
    return value.get('engine') if isinstance(value, dict) else None


def recited(appendix: Appendix, kept: dict | None) -> Appendix:
    """A saved appendix without session prompts, whose research session states the evaluations published since,
    from the settings the run kept, and whose translation entry names the same evaluation."""
    labels = (ROLES['research'], *EARLIER_RESEARCH_LABELS)
    research = next((r for s in appendix['sections'] for r in s['entries'] if r['label'] in labels), None)
    for section in appendix['sections']:
        for record in section['entries']:
            record['passages'] = [p for p in record['passages'] if p.get('source') != 'Saved prompt']
            record.setdefault('evaluation', None)
            if record['label'] == 'Translation' and not isinstance(record['text'], str):
                record['text'] = translation_text(record['text'])
            if record['label'] not in labels or not isinstance(record['text'], str):
                continue
            lines = record['text'].split('\n')
            checked = next((i for i, line in enumerate(lines) if line in (CHECKED, AUDITED, PARTLY_AUDITED, UNAUDITED, EARLIER_AUDITED)), None)
            if checked is None or RETRIED in lines:
                continue
            line, cited = cite(kept['configuration'] if kept else {})
            record['text'] = '\n'.join([*lines[:checked + 1], line])
            record['url'] = cited['url'] if cited else None
            record['evaluation'] = cited['id'] if cited else None
    for section in appendix['sections']:
        for record in section['entries']:
            if record['label'] != 'Translation' or not isinstance(record['text'], str):
                continue
            lines = record['text'].split('\n')
            stated = next((i for i, line in enumerate(lines) if line.startswith(UNTRANSLATED)), None)
            if stated is not None:
                lines[stated] = translation_validation(research['evaluation'] if research else None)
                record['text'] = '\n'.join(lines)
    return appendix


def for_bundle(workspace: Path, manifest: dict, store: Path | None = None, view: dict | None = None, *,
               retained: Callable[[str], Appendix | None] | None = None) -> Appendix:
    """Read a finished bundle while the caller holds its read lock, reusing the review view the caller already read. A
    caller inside a decision transaction passes `retained`, which reads a retained bundle's saved appendix through that
    transaction."""
    from . import compact_bundle, dashboard, review_history
    if compact_bundle.exists(workspace):
        checksum = (workspace / compact_bundle.CHECKSUM).read_text().strip()
        saved = (retained(manifest['id']) if retained is not None
                 else review_history.retained_methods(workspace, manifest['id'], checksum, store))
        if saved is not None:
            result = recited(saved, compact_bundle.evaluation_input(workspace, 'research'))
            if 'disclosed' not in result:
                spec, declaration = _run_spec(workspace)
                result.update(disclosed=declared(spec, result.get('protocol_versions')),
                              declaration=declaration if declaration != 'missing' else 'older')
            if 'planned' not in result:
                shown = view if view is not None else compact_bundle.projection(workspace)
                result['planned'] = planned_searches(shown.get('query_net') or {}, (shown.get('coverage') or {}).get('search_progress') or {})
            if not any(section['title'] == SYNTHESES for section in result['sections']):
                shown = view if view is not None else compact_bundle.projection(workspace)
                result['sections'].append(dict(title=SYNTHESES, entries=synthesis_entries(
                    shown.get('answer') or {}, (manifest.get('specification') or {}).get('engine'))))
            return result
        result = report(compact_bundle.projection(workspace), None, engine=(manifest.get('specification') or {}).get('engine'))
        result['sections'].insert(0, dict(title='Limits of the saved record', entries=[
            entry('Older bundle', 'Detailed search receipts, access decisions and session prompts were not retained.')]))
        return result
    return report(view if view is not None else dashboard.research_bundle(workspace), workspace, manifest['artifacts'])
