"""PRISMA checklist answers taken from what Canary itself records: its searches, roles, study table and syntheses."""
from .source_adapters import LABELS, NAMES

SOURCES = {'openalex': 'OpenAlex', 'local_text': 'Local text library', **LABELS}

Answer = tuple[str, list[dict]]


def _rows(value: object) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _passage(text: str, *evidence: str) -> dict:
    return dict(text=text, evidence=list(evidence), supplier='run')


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 'es' if word.endswith('ch') else 's'}"


def label(source: object) -> str:
    """The name a reader knows a search source by."""
    return SOURCES.get(source, str(source)) if source else 'Source unknown'


def searches(view: dict, appendix: dict | None) -> dict[str, Answer]:
    """Item 6: the date each source was last searched, the registers searched, and any citation search."""
    if appendix is None or not isinstance(appendix.get('searches'), list):
        return {}
    attempted = [(index, row) for index, row in enumerate(appendix['searches']) if isinstance(row, dict) and row.get('attempted')]
    by_source: dict[str, list[tuple[int, dict]]] = {}
    for index, row in attempted:
        by_source.setdefault(row.get('source') or '', []).append((index, row))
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
            lines.append(f"{label(source)}: {_plural(len(by_source[source]), 'search')}{when}. No date restriction is recorded.")
        answers['6:3'] = ('partial', [_passage('\n'.join(lines), *(f'/methods/searches/{index}' for source in registers
                                                                       for index, _ in by_source[source]))])
    leads = (view.get('coverage') or {}).get('citation_leads')
    if isinstance(leads, dict) and isinstance(leads.get('anchors'), list):
        anchors = [str(a) for a in leads['anchors'] if a]
        cited = {str(r.get('id')): (r.get('paper') or {}) for r in _rows((view.get('answer') or {}).get('references'))}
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


def answers(view: dict, appendix: dict | None) -> dict[str, Answer]:
    """Every checklist answer Canary can give from its own records."""
    return {**searches(view, appendix)}
