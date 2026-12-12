"""Close an expired analysis after a proved pre-upload terminal stop."""

import json

from .analysis_continuation import _body, _lost_not_sent, _not_sent, _observation_semantics, active_grant
from .analysis_response_recovery import _snapshot, _top50_mini_review, digest, finite, sha, wire
from .analysis_technical_settlement import (
    OUTCOME, _assert, _commit_terminal_noexec, _journal, _no_intent, _pending_ordinal,
    _rank, _validate_terminal_rows,
)


PHASE = 'MINI_UNKNOWN_NOT_SENT_NOEXEC'
FORMAT = 'NATIVE_MINI_UNKNOWN_NOT_SENT_SETTLEMENT_V1'
REASON = 'DIALOGUE_OPERATION_UNKNOWN'
NO_PROGRESS = 'NEUROBRO_CLARIFICATION_NO_PROGRESS'
NO_PROGRESS_PHASE = 'CLARIFICATION_NO_PROGRESS_NOT_SENT_NOEXEC'
NO_PROGRESS_FORMAT = 'NATIVE_CLARIFICATION_NO_PROGRESS_NOT_SENT_SETTLEMENT_V1'
RECOVERY_SECONDS = 900
RECHECK_SECONDS = 45
FRESH_SECONDS = 35
FIRST_OBSERVATION = '''CREATE TABLE IF NOT EXISTS analysis_mini_unknown_observations(
    operation TEXT PRIMARY KEY, scope TEXT NOT NULL, first_capture TEXT NOT NULL,
    first_sha256 TEXT NOT NULL)'''


def _matching_return(result, reason=REASON):
    return (type(result) is dict and result.get('kind') == 'NATIVE_ANALYSIS_CONTINUATION_NOT_SENT_V1'
            and result.get('reason') == reason)


def _first_matching_return(db, row, grant, reason):
    # Grant ID already binds the reply, preceding prompt and next sequence.
    # Use the original capability window, even if stock retry renewed its clock.
    history = db.execute('''SELECT sequence,state,response,recorded_at
        FROM analysis_continuation_returns WHERE grant_id=? AND state='NOT_SENT'
        ORDER BY sequence''', (row['grant_id'],))
    for event in history:
        result = json.loads(event['response'])
        if not _matching_return(result, reason):
            continue
        _assert(finite(event['recorded_at']) and row['created'] <= event['recorded_at'] <= row['updated'])
        _not_sent(result, dict(grant, started_at=row['created']), event['recorded_at'])
        return dict(event)
    _assert(False)


def _state(provider, row, payload, audit):
    db = provider.db
    operation = row['operation']
    before = _snapshot(db, operation, operation.rsplit(':analysis-v9:', 1)[0])
    original = json.loads(row['preimage'])
    _assert(audit['state'] == 'NOT_SENT' and audit['response'] == row['result']
            and audit['recorded_at'] == row['updated'] and _journal(db, operation) is None
            and before['api_requests'] == dict(original['api_requests'], state='PENDING')
            and before['api_requests']['failure_code'] == 'NEUROBRO_BROWSER_OUTCOME_UNKNOWN'
            and before['api_requests']['output'] is None
            and before['robot_jobs'] == dict(original['robot_jobs'], state='PENDING')
            and before['robot_cycles'] == json.loads(row['admitted_cycle'])
            and before['research_browser_requests'] == original['research_browser_requests']
            and before['robot_candidates'] == original['robot_candidates']
            and before['robot_settings']['enabled'] == 1
            and before['research_browser_responses'] is None and _no_intent(db, operation))
    binding, anchor, _ = _rank(db, before['robot_cycles'], operation, pending=True)
    _assert(binding['symbol'] == payload['context']['symbol'])
    return before, binding, anchor


def _current_review(proof, grant):
    rows = proof['rows']
    def without_attachments(turns):
        return [{key: value for key, value in turn.items() if key != 'attachments'} for turn in turns]

    for entry in proof.get('review_receipts', ()):
        value = entry['value']
        if value.get('reply_sha256') != grant['reply_sha256']:
            continue
        request = value.get('request') or {}
        conversation = request.get('conversation_context') or {}
        turns = conversation.get('turns')
        if value.get('transcript_sha256') == digest(rows) or (
                type(turns) is list and without_attachments(turns) == without_attachments(rows)):
            return True
    return False


def _observation(provider, row, grant, sample, reason, *, live):
    envelope, checked = sample['envelope'], sample['checked_at']
    proof = envelope['observation']
    offset = proof.get('row_offset')
    _assert(finite(checked) and row['updated'] <= proof['observed_at'] <= proof['finished_at'] <= checked
            and checked - proof['finished_at'] <= FRESH_SECONDS
            and envelope['last_loaded_row_role'] == 'assistant'
            and envelope['last_loaded_reply_complete'] is True
            and envelope['last_loaded_reply_sha256'] == grant['reply_sha256']
            and type(offset) is int and offset >= 0 and offset + len(proof['rows']) == envelope['row_count']
            and proof['room_witness']['journal_url_matches'] is True
            and not any(proof.get(key) for key in ('manual_context_tail', 'analysis_posted_terminal',
                                                  'analysis_history_absence'))
            and (reason == NO_PROGRESS or not _current_review(proof, grant)))
    # A current Mini review may accompany an unparseable authored answer.
    # _lost_not_sent requires validate_observation(repair=True), so a valid
    # pair can never be retired here, even across the observation interval.
    actual = _lost_not_sent(provider, row, envelope, checked, live=live)
    _assert(_matching_return(actual, reason) and wire(actual) == row['result'])
    if reason == NO_PROGRESS:
        # UUID-only DOM rotation is checked by _lost_not_sent against the
        # admitted proof. Do not reset the clock for the same sealed answer.
        return digest([row['grant_id'], row['updated'], actual['disposition']['sha256'],
                       proof['continuation_not_sent']['source_semantics_sha256'],
                       proof.get('review_receipts', [])])
    return digest([row['grant_id'], row['updated'], actual['disposition']['sha256'],
                   _observation_semantics(proof)])


def _pair_cutoff(first, latest, anchor, now):
    first_proof, latest_proof = (sample['envelope']['observation'] for sample in (first, latest))
    return (anchor['recorded_at'] + RECOVERY_SECONDS <= first_proof['observed_at']
            and first_proof['finished_at'] + RECHECK_SECONDS <= latest_proof['observed_at']
            and first['checked_at'] < latest['checked_at'] == now
            and first['envelope']['capture_sha256'] != latest['envelope']['capture_sha256'])


def observe_mini_unknown(provider, envelope, row, *, now, permitted):
    """Use the official passive browser envelope. True means pause further Send."""
    if row['state'] != 'NOT_SENT':
        return None
    result = json.loads(row['result'])
    reason = NO_PROGRESS if _matching_return(result, NO_PROGRESS) else REASON
    if not _matching_return(result, reason):
        return None
    operation = row['operation']
    payload, _ = _body(provider, operation)
    if not _top50_mini_review(payload):
        return None
    db = provider.db
    _assert(not db.in_transaction and permitted() is True and active_grant(db, operation) == row)
    grant = json.loads(row['grant'])
    if reason == REASON and _current_review(envelope['observation'], grant):
        # An actual current Mini review remains for the ordinary recovery path.
        return None
    audit = _pending_ordinal(db, row['grant_id'])
    before, binding, rank_anchor = _state(provider, row, payload, audit)
    current = {'envelope': envelope, 'checked_at': now}
    scope = _observation(provider, row, grant, current, reason, live=True)
    earliest = _first_matching_return(db, row, grant, reason)
    if envelope['observation']['observed_at'] < earliest['recorded_at'] + RECOVERY_SECONDS:
        return 'WAITING'

    db.execute(FIRST_OBSERVATION)
    stored = db.execute('''SELECT scope,first_capture,first_sha256 FROM analysis_mini_unknown_observations
        WHERE operation=?''', (operation,)).fetchone()
    if stored is None or stored['scope'] != scope:
        saved = wire(current)
        db.execute('''INSERT INTO analysis_mini_unknown_observations VALUES(?,?,?,?)
            ON CONFLICT(operation) DO UPDATE SET scope=excluded.scope, first_capture=excluded.first_capture,
                first_sha256=excluded.first_sha256''', (operation, scope, saved, sha(saved)))
        return 'WAITING'
    _assert(sha(stored['first_capture']) == stored['first_sha256'])
    first = json.loads(stored['first_capture'])
    if not _pair_cutoff(first, current, earliest, now):
        return 'WAITING'
    _assert(_observation(provider, row, grant, first, reason, live=True) == scope)
    phase = NO_PROGRESS_PHASE if reason == NO_PROGRESS else PHASE
    fields = (dict(format=NO_PROGRESS_FORMAT, continuation_reason=reason) if reason == NO_PROGRESS
              else dict(format=FORMAT, mini_outcome='UNKNOWN'))
    raw = wire(dict(binding=binding, grant_row=row, first_return=earliest, last_return=audit,
                    first=first, latest=current, scope=scope, browser_continuation='NOT_SENT', **fields))
    _commit_terminal_noexec(provider, operation, before, row, audit, binding, rank_anchor,
                            raw, phase=phase, now=now, permitted=permitted)
    return 'SETTLED'


def settled_outcome(provider, binding, journal):
    db = provider.db
    operation = binding['operation']
    now = journal['created']
    _assert(journal['phase'] in (PHASE, NO_PROGRESS_PHASE) and journal['updated'] == now and finite(now)
            and journal['proof_sha256'] == sha(journal['proof']))
    proof = json.loads(journal['proof'])
    row = proof['grant_row']
    grant = json.loads(row['grant'])
    payload, _ = _body(provider, operation)
    reason = NO_PROGRESS if journal['phase'] == NO_PROGRESS_PHASE else REASON
    if reason == NO_PROGRESS:
        _assert(proof['format'] == NO_PROGRESS_FORMAT and proof['continuation_reason'] == reason
                and 'mini_outcome' not in proof)
    else:
        _assert(proof['format'] == FORMAT and proof['mini_outcome'] == 'UNKNOWN')
    _assert(proof['binding'] == binding and row['operation'] == operation
            and row['request_sha256'] == journal['request_sha256'] == payload['request_sha256']
            and row['state'] == 'NOT_SENT' and _top50_mini_review(payload)
            and proof['browser_continuation'] == 'NOT_SENT')
    audit = _pending_ordinal(db, row['grant_id'])
    earliest = _first_matching_return(db, row, grant, reason)
    _assert(audit == proof['last_return'] and audit['state'] == 'NOT_SENT' and audit['response'] == row['result']
            and audit['recorded_at'] == row['updated'] and earliest == proof['first_return']
            and _pair_cutoff(proof['first'], proof['latest'], earliest, now)
            and all(_observation(provider, row, grant, proof[name], reason, live=False) == proof['scope']
                    for name in ('first', 'latest')))
    current = _validate_terminal_rows(db, operation, json.loads(journal['preimage']), row, now)
    checked, _, cursor = _rank(db, current['robot_cycles'], operation, pending=False)
    _assert(checked == binding)
    return OUTCOME if cursor == checked['rank'] - 1 else None
