"""Claim envelopes carried in the bytes of each contribution edition under Resolvent contribution protocol 1.6: built
when a run is sealed for edition 1, again for each correction edition, and by an explicit rebuild."""
import copy
import hashlib
import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .coverage_protocol import RELATIONS

Record = dict[str, Any]

NAME = 'claim-envelopes.json'
PROTOCOL = '1.6'
EDITION_PROTOCOLS = ('1.4', '1.5', '1.6')
RESOLVENT_REVISION = 'd7b5c1fa4a5678737fc4f4b1d130396cf84244eb'
REVISIONS = {'1.4': '2a43775b0f15a422c87ed86a6f32cdc79d2ed845', '1.5': 'b763776e717f3938f4479b2b6ec84f078cced045',
             '1.6': RESOLVENT_REVISION}
SEALED_REVISIONS = {'1.4': '2a43775b0f15a422c87ed86a6f32cdc79d2ed845', '1.5': 'a01f077a03b6e1a4d0a6e32c477fb2a68088fa25',
                    '1.6': RESOLVENT_REVISION}
NOT_BUILT = ('Canary could not build claim envelopes for this contribution edition, so the claims listed in '
             'method_metadata.claim_envelopes.not_sent go without them, each with the reason. Rebuilding the envelopes '
             'adds them as a later edition.')
NOT_MAPPED = ('Canary could not map the envelopes of the claims listed in method_metadata.claim_envelopes.not_sent '
              'and unmapped onto this contribution, so they go without them, each with the reason.')


def digest(value: Any) -> str:
    """Resolvent's digest of a record: the SHA-256 of its canonical JSON, with sorted keys, no whitespace and UTF-8."""
    text = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def protocol(document: Record) -> bool:
    """Whether a contribution edition is sent under a protocol that carries envelopes and editions, 1.4 or later."""
    return document.get('schema_version') in EDITION_PROTOCOLS


def build(workspace: Path, entries: list[Record] | None = None, last_entry: str | None = None, *,
          store: Path | None = None, editions: list[Record] | None = None,
          retained: Callable[[str], Record | None] | None = None) -> Record:
    """A run's envelope set built from its finished bundle, the decisions in `entries` and the edition rows in
    `editions`, or the failure that stopped it. A failure is returned, never raised: neither sealing nor recording a
    decision may depend on the envelope builder. Inside a decision transaction, `retained` reads a retained bundle's
    saved appendix through it."""
    from . import claim_envelopes, dashboard, methods
    from . import research_bundle as bundle_store
    entries = entries or []
    try:
        manifest = bundle_store.read(workspace)
        view = dashboard.research_bundle(workspace)
        appendix = methods.for_bundle(workspace, manifest, store, view, retained=retained)
        ledger = methods.with_history(appendix, entries).get('records') if appendix else None
        return claim_envelopes.read(view, workspace, entries, ledger, last_entry, store=store, editions=editions or [])
    except Exception as error:
        return {'protocol': PROTOCOL, 'failure': {'error': failure(error)}}


def failure(error: BaseException) -> str:
    """How a builder failure is sent: its type and message, or its type alone when the message names a local path or
    account, which a contribution must not carry. The whole message goes to the service log."""
    return sendable(f'{type(error).__name__}: {str(error)[:600]}', type(error).__name__)


def sendable(text: str, kind: str) -> str:
    """`text` as a contribution may carry it: unchanged, or `kind` alone when it names a local path or account, with
    the whole text in the service log."""
    from . import contribution_privacy
    try:
        contribution_privacy.check({'reason': text})
    except ValueError:
        logging.getLogger(__name__).warning('Claim envelope text kept out of the contribution: %s', text)
        return f'{kind} (its message names a local path or account and is kept in the service log)'
    return text


def attach(workspace: Path) -> None:
    """Write the envelope set beside a run sealed as finished and seal the run again, so the bundle's inventory pins
    the set's bytes and marks edition 1 as a protocol 1.6 contribution. The bundle lock is held throughout, so no
    decision can store edition 1 from the bytes sealed before the set."""
    from . import review_history
    workspace = Path(workspace).resolve()
    with review_history.locked(workspace):
        _attach(workspace)


def seal_finished(workspace: Path, *, envelopes: bool = True) -> None:
    """Seal a run as finished and, when `envelopes`, attach its envelope set under the same bundle lock, so no decision
    stores edition 1 between the two seals."""
    from . import research_bundle as bundle_store
    from . import review_history
    workspace = Path(workspace).resolve()
    with review_history.locked(workspace):
        bundle_store._seal(workspace, 'finished')
        if envelopes:
            _attach(workspace)


def _attach(workspace: Path) -> None:
    """Build, write and seal the envelope set of a finished run while its bundle lock is held."""
    from . import compact_bundle, contribution_editions
    from . import research_bundle as bundle_store
    if compact_bundle.exists(workspace) or bundle_store.read(workspace)['state'] != 'finished':
        return
    if _has_editions(workspace):
        return
    found = build(workspace)
    try:
        made_by = contribution_editions.builder()
    except Exception as error:
        made_by = {'kind': 'software', 'name': 'canary', 'version': None, 'builder_sha256': None,
                   'error': failure(error)}
    found = dict(found, edition={'number': 1}, builder=made_by,
                 destination_contract_revision=REVISIONS.get(found.get('protocol'), RESOLVENT_REVISION))
    temporary = workspace / (NAME + '.tmp')
    temporary.write_text(json.dumps(found, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(temporary, workspace / NAME)
    bundle_store._seal(workspace, 'finished')


def _has_editions(workspace: Path) -> bool:
    """Whether a decision already stored edition 1 in the run's own decision file, which then stays as stored. An
    unreadable file counts as stored, so edition 1 is never sealed twice."""
    import sqlite3

    from . import contribution_editions, review_history
    path = workspace / review_history.NAME
    if not path.is_file():
        return False
    try:
        db = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        try:
            return bool(contribution_editions.stored(db, [1]))
        finally:
            db.close()
    except (sqlite3.Error, ValueError) as error:
        logging.getLogger(__name__).warning('Claim envelopes not sealed: the decision file of %s cannot be read: %s',
                                            workspace.name, error)
        return True


def contribution(result: Record, sealed: Record) -> Record:
    """Edition 1: the 1.0 contribution `result` with every field it sends, numbered as edition 1, carrying the
    envelopes built at sealing, under the protocol they were sealed under, 1.6 or 1.5, or else 1.4, and to the receiver revision
    recorded at sealing, or for a set sealed before Canary recorded it the revision its protocol had then, so edition 1
    keeps its bytes when Canary later moves its pin."""
    protocol = sealed.get('protocol') if sealed.get('protocol') in ('1.5', '1.6') else '1.4'
    recorded = sealed.get('destination_contract_revision')
    revision = recorded if isinstance(recorded, str) and recorded else SEALED_REVISIONS[protocol]
    document = copy.deepcopy(result)
    document.update(schema_version=protocol, edition={'number': 1, 'replaces_sha256': None})
    made_by = sealed.get('builder') if isinstance(sealed.get('builder'), dict) else {}
    return embed(document, sealed, made_by, 'sealing', protocol=protocol, revision=revision)


def bare(document: Record) -> Record:
    """A 1.4 or later edition without its envelopes and studies, each claim at the uncertainty it had before worth grading."""
    document = copy.deepcopy(document)
    status = document['method_metadata'].pop('claim_envelopes', None)
    graded = status.get('graded') if isinstance(status, dict) and isinstance(status.get('graded'), dict) else {}
    for claim in document['claims']:
        claim.pop('envelope', None)
        if isinstance(graded.get(claim['id']), str):
            claim['uncertainty'] = graded[claim['id']]
    document.pop('studies', None)
    document['result']['limitations'] = [line for line in document['result']['limitations']
                                         if line not in (NOT_BUILT, NOT_MAPPED)]
    return document


def embed(document: Record, found: Record, made_by: Record, built_at: str, *,
          kept: Record | None = None, touched: set[str] | None = None, protocol: str = PROTOCOL,
          revision: str | None = None) -> Record:
    """`document`, a 1.4 or later edition, carrying the envelope set `found`, mapped onto the contribution's own IDs, and
    sent under `protocol` to `revision`, else the revision Canary pins for it: 1.6 for every edition after the first,
    since a rebuilt envelope may state what 1.4 and 1.5 lack, and for edition 1 the protocol and revision it was sealed
    under.
    When the set was not built or cannot be mapped, `kept`, the edition this one follows, gives its envelopes and
    studies to every claim outside `touched`; each claim left without one is listed with the reason."""
    previous = copy.deepcopy(document if kept is None else kept)
    document = bare(document)
    document['schema_version'] = protocol
    document['method_metadata'] = dict(document['method_metadata'],
                                       destination_contract_revision=revision or REVISIONS[protocol])
    ungraded = {claim['id']: claim['uncertainty'] for claim in document['claims']}
    reason = (found.get('failure') or {}).get('error')
    failed: dict[str, str] = {}
    left: dict[str, str] = {}
    issues: list[str] = []
    if reason is not None:
        reason = 'The envelope builder failed: ' + reason
    else:
        from . import contribution_envelopes
        try:
            document, _, failed, left, issues = contribution_envelopes.prepare_each(document, found)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            reason = 'The envelopes could not be mapped onto this contribution: ' + failure(error)
    graded = {}
    relations: dict[str, str] = {}
    if reason is None:
        graded = {claim['id']: ungraded[claim['id']] for claim in document['claims']
                  if claim['id'] in ungraded and claim['uncertainty'] != ungraded[claim['id']]}
    elif kept is not None:
        held = {claim['id']: claim for claim in previous['claims'] if 'envelope' in claim}
        before = previous['method_metadata'].get('claim_envelopes')
        before = before if isinstance(before, dict) else {}
        earlier = {key: value for key, value in before['graded'].items() if isinstance(value, str)} \
            if isinstance(before.get('graded'), dict) else {}
        recorded = {key: value for key, value in before['relations'].items() if value in RELATIONS and value != 'comparative'} \
            if isinstance(before.get('relations'), dict) else {}
        for claim in document['claims']:
            if claim['id'] in held and claim['id'] not in (touched or set()):
                claim['envelope'] = held[claim['id']]['envelope']
                claim['uncertainty'] = held[claim['id']]['uncertainty']
                if claim['id'] in earlier:
                    graded[claim['id']] = earlier[claim['id']]
                if claim['id'] in recorded and comparative(claim):
                    relations[claim['id']] = recorded[claim['id']]
        named = {key for claim in document['claims'] if 'envelope' in claim for key in _named(claim['envelope'])}
        studies = [s for s in previous.get('studies') or [] if isinstance(s, dict) and isinstance(s.get('id'), str)]
        records = {s['id']: s for s in studies}
        pending = list(named)
        while pending:
            for link in (records.get(pending.pop()) or {}).get('sharing') or []:
                if isinstance(link, dict) and isinstance(link.get('study_id'), str) and link['study_id'] not in named:
                    named.add(link['study_id'])
                    pending.append(link['study_id'])
        document['studies'] = [s for s in studies if s['id'] in named]
    if not document.get('studies'):
        document.pop('studies', None)
    claims = document['claims']
    status = {'protocol': protocol, 'built_at': built_at, 'built': reason is None,
              'builder': {k: made_by.get(k) for k in ('version', 'builder_sha256')},
              'claims': len(claims), 'with_envelope': sum('envelope' in claim for claim in claims)}
    if graded:
        status['graded'] = graded
    if reason is None:
        relations = recorded_relations(document, found)
    if relations:
        status['relations'] = relations
    if reason is None and failed:
        local = document['method_metadata']['id_map']['claims']
        texts = {key: 'The envelope could not be mapped onto this contribution: '
                 + sendable(text[:600], 'A mapping error') for key, text in failed.items()}
        status['not_sent'] = [{'claim_id': local[key], 'reason': text} for key, text in texts.items()
                              if local.get(key) in {claim['id'] for claim in claims}]
        status['unmapped'] = [{'canary_claim_id': key, 'reason': text} for key, text in texts.items()
                              if local.get(key) not in {claim['id'] for claim in claims}]
        if not status['unmapped']:
            status.pop('unmapped')
        if not status['not_sent']:
            status.pop('not_sent')
        document['result']['limitations'] = [*document['result']['limitations'], NOT_MAPPED]
    if reason is None and left:
        status['studies_left_out'] = [{'study_id': sendable(key[:200], 'A study'),
                                       'reason': sendable(text[:600], 'A mapping error')} for key, text in left.items()]
    if reason is None and issues:
        status['contribution_issues'] = [sendable(text[:600], 'A mapping error') for text in issues]
    if reason is not None:
        status['reason'] = reason
        status['not_sent'] = [{'claim_id': claim['id'], 'reason': reason} for claim in claims if 'envelope' not in claim]
        document['result']['limitations'] = [*document['result']['limitations'], NOT_BUILT]
    document['method_metadata'] = dict(document['method_metadata'], claim_envelopes=status)
    return document


def comparative(claim: Any) -> bool:
    """Whether a contribution claim carries an envelope that sends the relation `comparative`."""
    envelope = claim.get('envelope') if isinstance(claim, dict) else None
    assertion = envelope.get('assertion') if isinstance(envelope, dict) else None
    return isinstance(assertion, dict) and assertion.get('relation') == 'comparative'


def recorded_relations(document: Record, found: Record) -> dict[str, str]:
    """The relation the model recorded for each claim of `document` whose envelope sends `comparative` and whose row in
    the set `found` lists `relation_not_randomised`, by contribution claim ID."""
    local = document['method_metadata'].get('id_map', {}).get('claims') or {}
    sent = {claim['id'] for claim in document['claims'] if comparative(claim)}
    return {local[row['claim_id']]: issue['recorded'] for row in found.get('claims') or []
            if isinstance(row, dict) and isinstance(row.get('claim_id'), str) and local.get(row['claim_id']) in sent
            and isinstance(row.get('issues'), list)
            for issue in row['issues'] if isinstance(issue, dict) and issue.get('kind') == 'relation_not_randomised'
            and issue.get('recorded') in RELATIONS}


def relation_problems(document: Record, found: Record) -> list[str]:
    """What is wrong with the relations a 1.4 or later edition records in `claim_envelopes.relations`: each must name a
    claim whose envelope sends `comparative`, by a relation other than comparative, and an edition whose envelopes were
    built from the set `found` records exactly the relations that set lists and sends, for each claim, the relation the
    set's envelope for it asserts, and each relation_not_randomised the set lists says causal was sent as that envelope's
    comparative, with its studies and results."""
    held = (status(document) if isinstance(document.get('method_metadata'), dict) else None) or {}
    relations = held.get('relations', {})
    if not isinstance(relations, dict):
        return ['claim_envelopes.relations is not an object']
    if not relations and held.get('built') is not True:
        return []
    sending = {claim['id'] for claim in document.get('claims') or [] if comparative(claim)}
    problems = [f'{key} names no claim that sends comparative' for key in relations if key not in sending]
    problems += [f'{key} records {value!r}, which is not a relation other than comparative'
                 for key, value in relations.items() if value not in RELATIONS or value == 'comparative']
    if held.get('built') is True and relations != recorded_relations(document, found):
        problems.append('the relations differ from those the envelope set lists')
    if held.get('built') is True:
        local = document['method_metadata'].get('id_map', {}).get('claims') or {}
        sent = {claim['id']: _relation(claim) for claim in document.get('claims') or [] if isinstance(claim, dict)
                and 'envelope' in claim}
        for row in found.get('claims') or []:
            if not isinstance(row, dict) or not isinstance(row.get('envelope'), dict) or not isinstance(row.get('claim_id'), str) \
                    or local.get(row['claim_id']) not in sent:
                continue
            listed = _relation(row)
            for issue in row['issues'] if isinstance(row.get('issues'), list) else []:
                if isinstance(issue, dict) and issue.get('kind') == 'relation_not_randomised' and (
                        issue.get('recorded') != 'causal' or issue.get('sent') != 'comparative' or issue.get('sent') != listed
                        or not isinstance(issue.get('studies'), list) or not isinstance(issue.get('results'), list)):
                    problems.append(f"{local[row['claim_id']]} lists relation_not_randomised as {issue.get('recorded')!r} "
                                    f"sent as {issue.get('sent')!r} where its envelope sends {listed!r}")
            if listed != sent[local[row['claim_id']]]:
                problems.append(f"{local[row['claim_id']]} sends {sent[local[row['claim_id']]]!r} where the envelope set "
                                f"lists {listed!r}")
    return problems


def _relation(claim: Record) -> Any:
    """The relation a claim's or a set row's envelope asserts, or None when it has none."""
    envelope = claim.get('envelope')
    assertion = envelope.get('assertion') if isinstance(envelope, dict) else None
    return assertion.get('relation') if isinstance(assertion, dict) else None


def affected(prior: Record, research: Record) -> set[str] | None:
    """The Canary IDs of the claims whose envelope may read a record that differs between the research payloads `prior`
    and `research`: the claim itself, its study results, those of the syntheses that name it, their studies and every
    study linked to those by a shared overlap, followed in both payloads. None when a difference can reach every claim:
    the protocol outcomes, the shared outcome names and follow-up times read across all results, or any other part of
    the payload. Rows sharing an ID are compared together, so a change to any of them marks that ID."""
    from .claim_envelopes import _shared_outcomes
    followed = ('claims', 'study_results', 'studies', 'syntheses')

    def rows(graph: Record, name: str) -> list[Record]:
        """The dictionary rows of list `name` in `graph`."""
        found = graph.get(name)
        return [row for row in found if isinstance(row, dict)] if isinstance(found, list) else []

    def ids(values: Any) -> set[str]:
        """The string IDs in `values` when it is a list."""
        return {value for value in values if isinstance(value, str)} if isinstance(values, list) else set()

    def grouped(graph: Record, name: str) -> dict[Any, list[str]]:
        """The rows of list `name` by ID, each as canonical JSON, in order."""
        found: dict[Any, list[str]] = {}
        for row in rows(graph, name):
            found.setdefault(row.get('id'), []).append(json.dumps(row, sort_keys=True, default=str))
        return found
    try:
        if any(prior.get(key) != research.get(key) for key in prior.keys() | research.keys() if key not in followed):
            return None
        if (_shared_outcomes(rows(prior, 'protocol_outcomes'), rows(prior, 'study_results'))
                != _shared_outcomes(rows(research, 'protocol_outcomes'), rows(research, 'study_results'))):
            return None
        changed = {}
        for name in ('claims', 'study_results', 'studies', 'syntheses'):
            old, new = grouped(prior, name), grouped(research, name)
            changed[name] = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
        results = [row for graph in (prior, research) for row in rows(graph, 'study_results')]
        study_of: dict[str, set[str]] = {}
        for row in results:
            if isinstance(row.get('id'), str) and isinstance(row.get('study_id'), str):
                study_of.setdefault(row['id'], set()).add(row['study_id'])
        moved = changed['studies'] | {s for r in changed['study_results'] for s in study_of.get(r, set())}
        links: dict[str, set[str]] = {}
        for graph in (prior, research):
            for study in rows(graph, 'studies'):
                for link in study.get('shared_with') or []:
                    if isinstance(link, dict) and isinstance(study.get('id'), str) and isinstance(link.get('study_id'), str):
                        links.setdefault(study['id'], set()).add(link['study_id'])
                        links.setdefault(link['study_id'], set()).add(study['id'])
        syntheses = [row for graph in (prior, research) for row in rows(graph, 'syntheses')]
        touched = set()
        for claim in [*rows(prior, 'claims'), *rows(research, 'claims')]:
            identifier = claim.get('id')
            using = [s for s in syntheses if identifier in ids(s.get('claim_ids'))]
            mine = ids(claim.get('study_result_ids')) | {r for s in using for r in ids(s.get('study_result_ids'))}
            studies = {s for r in mine for s in study_of.get(r, set())} | {s for x in using for s in ids(x.get('study_ids'))}
            pending = list(studies)
            while pending:
                for other in links.get(pending.pop(), set()) - studies:
                    studies.add(other)
                    pending.append(other)
            if (identifier in changed['claims'] or mine & changed['study_results'] or studies & moved
                    or any(s.get('id') in changed['syntheses'] for s in using)):
                touched.add(identifier)
        return touched
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


def _named(envelope: Record) -> set[str]:
    """The study keys an envelope names: its design's and those of its assessments."""
    design = envelope.get('design') if isinstance(envelope.get('design'), dict) else {}
    keys = list(design['study_ids']) if isinstance(design.get('study_ids'), list) else []
    assessed = envelope.get('assessments') if isinstance(envelope.get('assessments'), list) else []
    keys += [a.get('study_id') for a in assessed if isinstance(a, dict)]
    return {key for key in keys if isinstance(key, str)}


def status(document: Record) -> Record | None:
    """What a 1.4 or later edition says about the envelopes it carries, or None for an edition sent under an older protocol."""
    if not protocol(document):
        return None
    return document['method_metadata'].get('claim_envelopes')


def sealed(workspace: Path) -> Record | None:
    """The envelope set built when the run was sealed, checked against the SHA-256 the sealed inventory records for
    it, or None for a run sealed before the switch to protocol 1.4."""
    from . import compact_bundle
    from . import research_bundle as bundle_store
    workspace = Path(workspace).resolve()
    if compact_bundle.exists(workspace):
        expanded = compact_bundle.read(workspace, expanded=True)
        kept = next((a['content'] for a in expanded['result']['artifacts'] if a['name'] == 'canary-bundle.json'), None)
        if kept is None:
            return None
        inventory = json.loads(kept)['artifacts']
    else:
        inventory = bundle_store.read(workspace)['artifacts']
    record = next((a for a in inventory if a['path'] == NAME), None)
    if record is None:
        return None
    return json.loads(bundle_store.verified_artifact(workspace, record).read_text(encoding='utf-8'))
