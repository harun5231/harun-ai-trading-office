"""Complete a received screening receipt and resume its existing native job.

The caller authenticates private browser/Mini evidence and holds the existing
cycle lock. This function never asks a provider, ticks a coordinator, touches
an order, or rewrites the request clock. Native response/source validation
remains authoritative; only the blocked research job/cycle can be resumed.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta
import hashlib
import json
import math
import re
import time
from zoneinfo import ZoneInfo

from .core import Review
from .account_state import screening_contract
from .neuroapi import canonical_output, selections


def _need(value):
    if not value:
        raise Review('SCREENING_RESPONSE_RECOVERY_UNVERIFIED')


def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _row(db, table, key, value):
    row = db.execute('SELECT * FROM ' + table + ' WHERE ' + key + '=?', (value,)).fetchone()
    return dict(row) if row is not None else None


def _snapshot(db, operation, cycle):
    return {name: _row(db, name, key, value) for name, key, value in (
        ('api_requests', 'operation', operation), ('robot_jobs', 'operation', operation),
        ('research_browser_requests', 'operation', operation),
        ('research_browser_responses', 'operation', operation),
        ('robot_cycles', 'id', cycle), ('robot_settings', 'id', 1))}


def _proof(proof, payload):
    """Check the browser's private attestation without browser-only imports."""
    from agent.neurobro_reply import parse_reply_for_payload
    fields = {'schema_version', 'kind', 'payload_sha256', 'room', 'rows',
        'rendered_prompt', 'initial_reply_sha256', 'final_reply_sha256',
        'native_source_sha256', 'native_received_at', 'stable_reads', 'native_poll_reads', 'native_result',
        'history_restore_attempted', 'history_restored', 'identity_reconciliation'}
    encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    _need(type(proof) is dict and set(proof) == fields and type(proof['schema_version']) is int
        and proof['schema_version'] == 1 and proof['kind'] == 'NATIVE_SCREENING_COMPLETION_RECOVERY_V1'
        and proof['payload_sha256'] == _sha(encoded)
        and proof['native_source_sha256'] == '30ea13cd51706b1db65620cdfb5f8db6dec1c9b3b8a20c9b7ca1d6c9db07f72e'
        and type(proof['stable_reads']) is int and proof['stable_reads'] == 4
        and type(proof['native_poll_reads']) is int and proof['native_poll_reads'] >= 4
        and type(proof['history_restore_attempted']) is bool
        and proof['history_restored'] is proof['history_restore_attempted'])
    room, rows, rendered, result = (proof[key] for key in ('room', 'rows', 'rendered_prompt', 'native_result'))
    _need(type(room) is dict and set(room) == {'day', 'room_id', 'url', 'updated_at',
        'anchors', 'first_prompt_sha256', 'marker', 'history_titles', 'identifier_reconciliation'}
        and room['day'] == payload['operation'][:10]
        and type(room['room_id']) is str and re.fullmatch('[a-f0-9]{32}', room['room_id'])
        and type(room['url']) is str and room['url'].startswith('https://app.neurobro.ai/')
        and room['marker'] == payload['marker'] and type(rendered) is str
        and type(room['history_titles']) is list
        and all(type(title) is str and title for title in room['history_titles'])
        and rendered.count(payload['marker']) == 1 and payload['prompt'] in rendered
        and room['first_prompt_sha256'] == _sha(rendered.replace('\r\n', '\n').strip())
        and type(rows) is list and len(rows) == 4)
    for index, row in enumerate(rows):
        _need(type(row) is dict and row.get('role') == ('user' if index % 2 == 0 else 'assistant')
            and type(row.get('text')) is str and row['text'] and row.get('attachments', []) == [])
        if index % 2:
            _need(row.get('complete') is True and type(row.get('id')) is str
                and re.fullmatch('[A-Za-z0-9_.:-]{1,160}', row['id']))
    anchors = [_sha(json.dumps({key: value for key, value in row.items() if key != 'attachments'},
        sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)) for row in rows]
    count = int(payload['operation'][-1])
    clarification = ('Mohon ringkas ' + str(count) + ' coin pilihanmu sesuai kapasitas '
        'yang diminta dalam bentuk COIN: simbol USDT Perpetual. '
        'Jangan sertakan coin pembanding sebagai pilihan.')
    _need(rows[1]['id'] != rows[3]['id']
        and rows[0]['text'].replace('\r\n', '\n').strip() == rendered.replace('\r\n', '\n').strip()
        and rows[2]['text'].replace('\r\n', '\n').strip() == clarification
        and proof['initial_reply_sha256'] == _sha(rows[1]['text'])
        and proof['final_reply_sha256'] == _sha(rows[3]['text'])
        and type(room['updated_at']) in (int, float) and math.isfinite(room['updated_at'])
        and type(proof['native_received_at']) in (int, float) and math.isfinite(proof['native_received_at'])
        and 0 < room['updated_at'] <= proof['native_received_at'])
    output = parse_reply_for_payload(rows[1]['text'], payload)
    _need(parse_reply_for_payload(rows[3]['text'], payload) == output
        and type(result) is dict and set(result) == {'operation', 'marker', 'request_sha256',
            'output', 'assistant_text', 'response_id', 'chart_evidence'}
        and all(result[key] == payload[key] for key in ('operation', 'marker', 'request_sha256'))
        and result['output'] == output and result['assistant_text'] == rows[3]['text']
        and result['chart_evidence'] == []
        and result['response_id'] == 'dom-' + _sha(room['url'] + '\n' + payload['marker'] + '\n' + rows[3]['text']))
    reconciled = proof['identity_reconciliation']
    if reconciled is None:
        _need(room['identifier_reconciliation'] is None and room['anchors'] == anchors)
        return None
    from agent.native_screening_identity import validate_identity_receipt
    _need(type(reconciled) is dict and set(reconciled) == {'alias', 'receipt'})
    alias = validate_identity_receipt(reconciled['receipt'], payload, room, rows)
    _need(alias == reconciled['alias'] == room['identifier_reconciliation'])
    return alias


def _mini_selection(done, proof, payload, identity_alias=None):
    _need(type(done) is dict and set(done) == {'operation_id', 'kind', 'request_hash',
        'state', 'result', 'updated_at'} and done['kind'] == 'DELEGATED_MODEL_DIALOGUE'
        and done['state'] == 'DONE' and type(done['result']) is str
        and type(done['request_hash']) is str and re.fullmatch('[a-f0-9]{64}', done['request_hash']))
    turns = proof['rows'][:2]
    # Exactly the identity authored by native_browser_hook.review(), including
    # the original native message IDs and UTF-8 text through its ASCII digest.
    transcript = _sha(json.dumps(turns, sort_keys=True, separators=(',', ':'),
        ensure_ascii=True, allow_nan=False))
    request_id = _sha(json.dumps(dict(operation=payload['operation'],
        request_sha256=payload['request_sha256'], reply_sha256=proof['initial_reply_sha256'],
        phase='SCREENING', transcript_sha256=transcript), sort_keys=True, separators=(',', ':')))
    if identity_alias is not None:
        # Reloaded UI IDs are accepted only through the authenticated, durable
        # old-to-current identity receipt. The original DONE request identity
        # and full Mini row stay intact, including its original request hash.
        _need(identity_alias['current_request_id'] == request_id
            and identity_alias['mini_done_sha256'] == _sha(json.dumps(done,
                sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)))
        request_id = identity_alias['original_request_id']
    request = dict(request_id=request_id, conversation_id='neurobro:' + proof['room']['day']
        + ':' + proof['room']['room_id'], phase='SCREENING', reply=turns[1]['text'],
        reply_sha256=proof['initial_reply_sha256'], market_context=None)
    result = json.loads(done['result'])
    _need(type(result) is dict and type(result.get('schema_version')) is int
        and result.get('ok') is True and result.get('trading_authority') is False
        and result.get('needs_followup') is False
        and done['operation_id'] in ('delegated-model:' + request_id,
            'delegated-model-screening-recovery:' + request_id) and result == {
        'schema_version': 1, 'ok': True, 'request_id': request_id,
        'conversation_id': request['conversation_id'], 'phase': 'SCREENING',
        'reply_sha256': proof['initial_reply_sha256'], 'authority': 'DIALOGUE_CONTROL_ONLY',
        'trading_authority': False, 'decision': {'action': 'SCREENING',
            'symbols': proof['native_result']['output']['symbols'], 'question': ''},
        'needs_followup': False, 'reason': 'DIALOGUE_DECISION'}
        and type(done['updated_at']) in (int, float) and math.isfinite(done['updated_at'])
        and 0 < done['updated_at'] <= proof['room']['updated_at'])


def recover_screening_response(provider, proof, mini_done, *, catalog, max_age, now=None, before_write=None):
    """Validate immutable no-send evidence, then resume only its blocked job.

    ``before_write`` may durably retain the returned preimages before any write;
    an exception from it leaves the database untouched. A crash after native
    COMPLETE but before the job CAS is resumable only with the same receipt.
    """
    from .research_provider import (BROWSER_SOURCE, BROWSER_PROVIDER, BROWSER_CONTRACT,
        request_body, source_evidence, validate_chart_evidence)
    _need(type(proof) is dict and type(proof.get('native_result')) is dict)
    operation = proof['native_result'].get('operation')
    _need(type(operation) is str)
    match = re.fullmatch(r'(\d{4}-\d{2}-\d{2}):robot-v9:(0|[1-9]\d{0,11}):screening:0:([12])', operation)
    _need(match is not None)
    observed = time.time() if now is None else now
    _need(type(observed) in (int, float) and math.isfinite(observed) and observed > 0
        and datetime.fromtimestamp(observed, ZoneInfo('Asia/Jakarta')).date().isoformat() == match[1]
        and type(max_age) is int and 30 <= max_age <= 300
        and (before_write is None or callable(before_write)))
    count = int(match[3]); cycle_id = operation.rsplit(':screening:', 1)[0]
    db = provider.db
    _need(not db.in_transaction)
    before = _snapshot(db, operation, cycle_id)
    api, job, request, receipt, cycle, settings = (before[name] for name in (
        'api_requests', 'robot_jobs', 'research_browser_requests',
        'research_browser_responses', 'robot_cycles', 'robot_settings'))
    _need(all(value is not None for value in (api, job, request, cycle, settings)))
    prompt, schema = screening_contract(count)
    body, serialized, wire = request_body(operation, prompt, schema, None)
    payload = {**body, 'request_sha256': wire}
    identity_alias = _proof(proof, payload)
    _mini_selection(mini_done, proof, payload, identity_alias)
    output = proof['native_result']['output']
    selections(output, catalog, count=count)
    cached = canonical_output(output, schema, catalog)
    created, received = api['created'], proof['native_received_at']
    _need(type(created) in (int, float) and math.isfinite(created)
        and 0 < created <= mini_done['updated_at'] <= received <= observed
        and request == dict(operation=operation, provider=BROWSER_PROVIDER,
            contract_version=BROWSER_CONTRACT, request_sha256=wire,
            marker=body['marker'], request_body=serialized)
        and api['body_hash'] == wire and api['attempts'] == 1 and type(api['attempts']) is int
        and api['idempotency'] is None
        and job['cycle'] == cycle_id and job['kind'] == 'SCREENING'
        and job['symbol'] is None and job['risk_target'] is None
        and cycle['day'] == match[1] and cycle['entry_epoch'] == int(match[2])
        and settings['enabled'] == 1)
    data = json.loads(cycle['data'])
    stale = observed - created > max_age
    _need(type(data) is dict and data.get('queue') == [] and type(data.get('screen')) is int
        and (data['screen'] == -1 or stale and data['screen'] == 0
            and job['state'] == 'COMPLETE' and cycle['state'] == 'ACTIVE'
            and data.get('round_symbols') == [] and data.get('replacement_due') == count))
    _need(job['state'] != 'COMPLETE' or stale and data['screen'] == 0
        and data.get('round_symbols') == [] and data.get('replacement_due') == count)
    unsettled = api['state'] == 'NEEDS_REVIEW'
    if unsettled:
        _need(api['failure_code'] == 'NEUROBRO_BROWSER_OUTCOME_UNKNOWN'
            and api['output'] is None and receipt is None
            and job['state'] == cycle['state'] == 'NEEDS_REVIEW')
    else:
        _need(api['state'] == 'COMPLETE' and api['failure_code'] is None
            and api['output'] == cached and receipt is not None
            and (job['state'], cycle['state']) in {
                ('NEEDS_REVIEW', 'NEEDS_REVIEW'), ('PENDING', 'ACTIVE'),
                ('COMPLETE', 'ACTIVE')})
    pending_api = {row[0] for row in db.execute("SELECT operation FROM api_requests WHERE state IN ('PENDING','NEEDS_REVIEW') AND operation NOT LIKE 'post-trade-evaluation:%'")}
    pending_jobs = {row[0] for row in db.execute("SELECT operation FROM robot_jobs WHERE state IN ('PENDING','NEEDS_REVIEW')")}
    _need(pending_api == ({operation} if unsettled else set())
        and pending_jobs == ({operation} if job['state'] in ('PENDING', 'NEEDS_REVIEW') else set()))
    validate_chart_evidence([], schema, None, created, received, provider.chart_max_age)
    forensic = dict(operation=operation, request_sha256=wire, preimages=copy.deepcopy(before),
        native_proof=copy.deepcopy(proof), mini_done=copy.deepcopy(mini_done))
    if before_write is not None:
        before_write(copy.deepcopy(forensic))
    _need(_snapshot(db, operation, cycle_id) == before)
    if unsettled:
        provider._record_browser_response(operation, body, wire, proof['native_result'], schema,
            lambda value: selections(value, catalog, count=count), None, catalog=catalog,
            received_at=received, recovery=True)
    evidence = source_evidence(db, operation)
    actual_receipt = _row(db, 'research_browser_responses', 'operation', operation)
    _need(evidence.get('source_type') == BROWSER_SOURCE and actual_receipt is not None
        and actual_receipt['response_id'] == proof['native_result']['response_id']
        and actual_receipt['assistant_text'] == proof['native_result']['assistant_text']
        and actual_receipt['assistant_sha256'] == proof['final_reply_sha256']
        and actual_receipt['received_at'] == received and actual_receipt['output_sha256'] == _sha(cached))
    db.execute('BEGIN IMMEDIATE')
    try:
        after = _snapshot(db, operation, cycle_id)
        _need(all(after[name] == before[name] for name in (
            'research_browser_requests', 'robot_jobs', 'robot_cycles', 'robot_settings'))
            and after['research_browser_responses'] == actual_receipt
            and after['api_requests'] == {**api, 'state': 'COMPLETE', 'output': cached, 'failure_code': None})
        if stale and job['state'] != 'COMPLETE':
            # Retire this genuinely received old screening without pretending
            # it is fresh. The existing replacement mechanism owns the next
            # operation; neither the old Send nor its clock is replayed.
            replacement = copy.deepcopy(data)
            replacement.update(screen=0, queue=[], round_symbols=[], replacement_due=count)
            _need(db.execute("UPDATE robot_jobs SET state='COMPLETE' WHERE operation=? AND state=?",
                (operation, job['state'])).rowcount == 1)
            _need(db.execute("UPDATE robot_cycles SET state='ACTIVE',data=? WHERE id=? AND state=? AND data=?",
                (json.dumps(replacement), cycle_id, cycle['state'], cycle['data'])).rowcount == 1)
        elif job['state'] == 'NEEDS_REVIEW':
            _need(db.execute("UPDATE robot_jobs SET state='PENDING' WHERE operation=? AND state='NEEDS_REVIEW'",
                (operation,)).rowcount == 1)
            _need(db.execute("UPDATE robot_cycles SET state='ACTIVE' WHERE id=? AND state='NEEDS_REVIEW' AND data=?",
                (cycle_id, cycle['data'])).rowcount == 1)
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK')
        raise
    return dict(state='SCREENING_RESPONSE_RECOVERED', operation=operation,
        symbols=list(output['symbols']), source_evidence=evidence, forensic=forensic,
        original_created_at=created, screening_stale=stale, max_age=max_age,
        continuation='CURRENT_REPLACEMENT_PENDING' if stale else 'RECEIVED_SCREENING_PENDING',
        provider_requests_sent=0, orders_sent=0)


# The receipt above is an immutable legacy round-zero contract. The generic
# observer has its own versioned contract and never broadens that old proof.
RECEIVED_KIND = 'NATIVE_RECEIVED_SCREENING_OBSERVATION_V1'
RECEIVED_TERMINAL = 'RECEIVED_STALE_NOT_EXECUTED'
RECEIVED_REASON = 'SCREENING_RESPONSE_RECEIVED_STALE'
RECEIVED_HOLD_TERMINAL = 'RECEIVED_HOLD_NOT_EXECUTED'
RECEIVED_HOLD_REASON = 'SCREENING_RESPONSE_RECEIVED_HOLD'
ENDED_NOEXEC = 'SCREENING_ENDED_STALE_NOEXEC_V1'
DUPLICATE_NOEXEC = 'SCREENING_REVIEWED_DUPLICATE_STALE_NOEXEC_V1'
INELIGIBLE_NOEXEC = 'SCREENING_INELIGIBLE_SELECTION_NOEXEC_V1'
EXCLUDED_NOEXEC = 'SCREENING_EXCLUDED_SELECTION_STALE_NOEXEC_V1'
EXCLUDED_RETRY = 'SCREENING_EXCLUDED_REPLACEMENT_COOLDOWN'
ARCHIVED_APPROVAL_NOEXEC = 'SCREENING_ARCHIVED_APPROVAL_STALE_NOEXEC_V1'
ARCHIVED_APPROVAL_REASON = 'SCREENING_ARCHIVED_APPROVAL_EXPIRED'
ARCHIVED_APPROVAL_RETRY = 'SCREENING_ARCHIVED_APPROVAL_COOLDOWN'
MALFORMED_NOEXEC = 'SCREENING_MALFORMED_REPLACEMENT_NOEXEC_V1'
REJECTED_MINI_NOEXEC = 'SCREENING_REJECTED_MINI_MALFORMED_NOEXEC_V1'
REJECTED_MINI_REASON = 'DIALOGUE_MODEL_RESULT_INVALID'
REJECTED_MINI_RETRY = 'SCREENING_INVALID_MINI_REPLACEMENT_COOLDOWN'
MALFORMED_REASON = 'NEUROBRO_JSON_SUMMARY_INVALID'
MALFORMED_RETRY = 'SCREENING_MALFORMED_REPLACEMENT_COOLDOWN'
UNREADABLE_CLARIFICATION_NOEXEC = 'SCREENING_UNREADABLE_CLARIFICATION_NOEXEC_V1'
UNREADABLE_CLARIFICATION_REASON = 'NEUROBRO_INPUT_UNREADABLE'
AMBIGUOUS_NOEXEC = 'SCREENING_AMBIGUOUS_CLARIFICATION_STALE_NOEXEC_V1'
AMBIGUOUS_REASON = 'NEUROBRO_SCREENING_AMBIGUOUS'
AMBIGUOUS_RETRY = 'SCREENING_AMBIGUOUS_REPLACEMENT_COOLDOWN'
COMPLETED_STALE_NOEXEC = 'SCREENING_COMPLETED_STALE_NOEXEC_V1'
PROVIDER_ERROR_NOEXEC = 'SCREENING_TERMINAL_PROVIDER_ERROR_NOEXEC_V1'
PROVIDER_ERROR_KIND = 'NATIVE_SCREENING_TERMINAL_PROVIDER_ERROR_V1'
PROVIDER_ERROR_TERMINAL = 'REJECTED_PROVIDER_ERROR'
PROVIDER_ERROR_REASON = 'NEUROBRO_WEB_PROCESSING_FAILED'
PROVIDER_ERROR_BACKOFF = (60, 120, 240, 480, 900)
SCREENING_DATA_REFUSAL = 'DIALOGUE_PRICE_PROPOSAL_REFUSED'
SCREENING_DATA_RETRY = 'NEUROBRO_SCREENING_DATA_UNAVAILABLE_RETRY_PENDING'
SCREENING_HISTORY_SEARCH = 'NATIVE_SCREENING_HISTORY_SEARCH_V1'
UNKNOWN_NOEXEC = 'SCREENING_UNKNOWN_NOEXEC_V1'
UNKNOWN_TERMINAL = 'SCREENING_OUTCOME_UNKNOWN_NOEXEC'
UNKNOWN_REASON = 'NEUROBRO_BROWSER_OUTCOME_UNKNOWN'
TERMINAL_ANCESTOR_ABSENT = 'TARGET_ABSENT_AFTER_TERMINAL_ANCESTOR'
UNKNOWN_HISTORY_OUTCOMES = ('TARGET_ABSENT', 'UNBOUND_INITIAL_EXHAUSTED', TERMINAL_ANCESTOR_ABSENT)
# The dispatch admission allows 900 seconds. Keep the existing 45-second
# observation window as additional grace before closing an ended operation.
UNKNOWN_DISPATCH_GRACE_SECONDS = 45
# Keep the worker's exact suffix checks aligned with the browser proof producer.
PROVIDER_ERROR_SUFFIX = (r'\n(?:\n?Tampilkan lebih banyak\n)?(?:[01]?\d|2[0-3])\.[0-5]\d\n'
    r'Neurobro tidak dapat menjawab pertanyaan ini\n'
    r'(?:(?:(?:\n?Coba lagi\n)?Tanyakan apa saja\n(?:\n?Ringan\nPrompt\n)?\n'
    r'|\n?Coba lagi\n\n?Ringan\nPrompt\n\n?)'
    r'Neurobro bisa keliru\. Bukan nasihat keuangan\.\n?'
    r'|Coba lagi\nRingan\nPrompt\nNeurobro bisa keliru\. Bukan nasihat keuangan\.\n\$[0-9]+\.[0-9]{2}\n?)')
COMPLETED_STALE_AUDIT_SUFFIX = ':completed-stale-v1'
RECEIVED_INELIGIBLE_TERMINAL = 'RECEIVED_INELIGIBLE_NOT_EXECUTED'
RECEIVED_INELIGIBLE_REASON = 'INVALID_SCREENING_SYMBOL'
ENDED_RETURN_KIND = 'NATIVE_SCREENING_ENDED_RETURN_V1'
ENDED_RETURN_PRODUCER = '879e885b0a800b3a41a2de8523a706a4147e2214415e9f2a1e6022c5b7e932d5'
ENDED_RETURN_HOOK = 'ca2bccfea0c9f389c066dd15f63b136c60e609a638b80e36ccb1b8bee903784b'
PREVIOUS_ENDED_RETURN_HOOK = '8498214906365ec2081af01a1049f466308cb36498c1dda1f765083afc3d1d49'
CONTEXT_ENDED_RETURN_HOOK = '235fb14a9932269beebf55dc669298cbeeef90d35d22e1b6e413e29129b5a007'
CURRENT_ENDED_RETURN_HOOK = 'f4b5a212c6d5547dc97abe5f230353b1f744dfcc76704f2ee6b9fb578750b768'
PHASE_JSON_ENDED_RETURN_HOOK = '5f73c0629157ee1a44346cc0e31287997a44a4dafd3f4f00e17ba69316617b47'
TERMINAL_PROVIDER_ERROR_HOOK = '1d516829b20a27229be3a991953b60fb2b78bfe97fa53c4f4c27b4301c7c31ae'
SCREENING_ATTEMPT_HOOK = 'e99f8b1aa3668bc9798f899dee29e7143d57d844f9a69849e4d9a91ad204487d'
ANALYSIS_COMPOSE_ENDED_RETURN_HOOK = '917e3a71f8df653c27a2f414c1f2a1a9b2aa672f242a8b58af26f010a4deb1b8'
ANALYSIS_HOLD_ENDED_RETURN_HOOK = 'e460ec40ff4a5e0e0fd1d9de14116c1f2ba294a5f1f691c7a275677675656e49'
HUMAN_GATE_READ_TIMEOUT = 'HUMAN_GATE_UI_READ_TIMEOUT'
SCREENING_SCOPE_ENDED_RETURN_HOOK = 'a0753ea7d05824a802a2705c2d9ffe3b6ee39cc119f8019ebb42d0746e331d2b'
SCREENING_FOLLOWUP_ENDED_RETURN_HOOK = '32b8460ca29746fe4655b3056f9b5d437d7928fa6fb4436f85d568e353b0ed64'
ANALYSIS_ENDED_RETURN_HOOKS = frozenset((ANALYSIS_COMPOSE_ENDED_RETURN_HOOK, ANALYSIS_HOLD_ENDED_RETURN_HOOK,
    SCREENING_SCOPE_ENDED_RETURN_HOOK, SCREENING_FOLLOWUP_ENDED_RETURN_HOOK))
ENDED_RETURN_SOURCES = frozenset(((ENDED_RETURN_PRODUCER, ENDED_RETURN_HOOK),
    (ENDED_RETURN_PRODUCER, PREVIOUS_ENDED_RETURN_HOOK),
    (ENDED_RETURN_PRODUCER, CONTEXT_ENDED_RETURN_HOOK),
    (ENDED_RETURN_PRODUCER, CURRENT_ENDED_RETURN_HOOK),
    (ENDED_RETURN_PRODUCER, PHASE_JSON_ENDED_RETURN_HOOK),
    (ENDED_RETURN_PRODUCER, TERMINAL_PROVIDER_ERROR_HOOK),
    (ENDED_RETURN_PRODUCER, SCREENING_ATTEMPT_HOOK),
    (ENDED_RETURN_PRODUCER, ANALYSIS_COMPOSE_ENDED_RETURN_HOOK),
    (ENDED_RETURN_PRODUCER, ANALYSIS_HOLD_ENDED_RETURN_HOOK),
    (ENDED_RETURN_PRODUCER, SCREENING_SCOPE_ENDED_RETURN_HOOK),
    (ENDED_RETURN_PRODUCER, SCREENING_FOLLOWUP_ENDED_RETURN_HOOK)))
RECEIVED_NATIVE_SOURCE = '30ea13cd51706b1db65620cdfb5f8db6dec1c9b3b8a20c9b7ca1d6c9db07f72e'
RECEIVED_SCHEMA = '''CREATE TABLE IF NOT EXISTS screening_response_recoveries(
 operation TEXT PRIMARY KEY,request_sha256 TEXT NOT NULL,proof_sha256 TEXT NOT NULL,
 proof TEXT NOT NULL,preimage TEXT NOT NULL,phase TEXT NOT NULL,created REAL NOT NULL,
 updated REAL NOT NULL);'''
REVIEW_RETURN_KIND = 'NATIVE_RECEIVED_SCREENING_REVIEW_INCOMPLETE_V1'
REVIEW_RETURN_SCHEMA = '''CREATE TABLE IF NOT EXISTS screening_review_returns(
 operation TEXT NOT NULL,request_sha256 TEXT NOT NULL,source_sha256 TEXT NOT NULL,
 source TEXT NOT NULL,returned_sha256 TEXT NOT NULL,returned TEXT NOT NULL,
 recorded REAL NOT NULL,PRIMARY KEY(operation,returned_sha256));'''


def _wire(value, *, ascii=False):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=ascii, allow_nan=False)


def _digest(value):
    return _sha(_wire(value, ascii=True))


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _require(value, code='SCREENING_RESPONSE_RECOVERY_UNVERIFIED'):
    if not value:
        raise Review(code)


def _exposure_only_screening(context):
    from .account_state import SCREENING_LIVE_EXPOSURE_INSTRUCTION
    return (type(context) is dict and context.get('replacement_instruction')==SCREENING_LIVE_EXPOSURE_INSTRUCTION
        and 'public_excluded_symbols' in context)


def stored_screening_request(db, operation):
    """Validate the actual original request, including replacement metadata.

    The prompt is deliberately read from custody. Rebuilding today's initial
    template would change the identity of historical replacement screenings.
    """
    from .research_provider import request_body, BROWSER_PROVIDER, BROWSER_CONTRACT
    from .neuroapi import screening_count, SYMBOL_PATTERN
    from .http_client import unique
    from agent.neurobro_reply import screening_public_exclusions_valid, screening_research_pool_valid
    _require(type(operation) is str)
    match = re.fullmatch(r'(\d{4}-\d{2}-\d{2}):robot-v9:(0|[1-9]\d{0,11}):screening:(0|[1-9]\d{0,11}):([12])', operation)
    _require(match is not None)
    request = _row(db, 'research_browser_requests', 'operation', operation)
    api = _row(db, 'api_requests', 'operation', operation)
    _require(request is not None and api is not None)
    try:
        body = json.loads(request['request_body'], object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        rebuilt, serialized, request_hash = request_body(operation, body['prompt'], body['output_schema'], body['context'])
    except (KeyError, ValueError, TypeError, OverflowError):
        raise Review('SCREENING_RESPONSE_RECOVERY_UNVERIFIED') from None
    count = int(match[4]); index = int(match[3]); context = body.get('context')
    _require(body == rebuilt and request['request_body'] == serialized
        and request['provider'] == BROWSER_PROVIDER and request['contract_version'] == BROWSER_CONTRACT
        and request['marker'] == body['marker'] and request['request_sha256'] == api['body_hash'] == request_hash
        and screening_count(body['output_schema']) == count)
    if index == 0:
        _require(context is None)
    else:
        _require(type(context) is dict and set(context) - {'public_excluded_symbols', 'research_pool'} == {
            'requested_count', 'excluded_symbols', 'replacement_instruction'}
            and type(context['requested_count']) is int and context['requested_count'] == count
            and type(context['excluded_symbols']) is list
            and all(type(symbol) is str and re.fullmatch(SYMBOL_PATTERN, symbol) for symbol in context['excluded_symbols'])
            and context['excluded_symbols'] == sorted(set(context['excluded_symbols']))
            and type(context['replacement_instruction']) is str and bool(context['replacement_instruction'].strip())
            and screening_public_exclusions_valid(context) and screening_research_pool_valid(context))
    return body, request_hash, match


def _review_entry(entry):
    _require(type(entry) is dict and type(entry.get('value')) is dict)
    value = entry['value']; raw = _wire(value, ascii=True)
    _require(entry.get('sha256') == _sha(raw) and type(entry.get('bytes')) is int
        and entry['bytes'] == len(raw.encode()))
    return value


def _received_screening_source_rows(proof, payload, rows, value, *, prior=False):
    """Reuse a sealed author's exact turns after a native assistant UUID rerender.

    This projection grants no new model/native identity.  It is available only
    inside a complete current NO-SEND observation of the same owned room and
    operation.  Minimal interpretation artifacts cannot authorize ID drift.
    Every source field other than completed assistant DOM IDs remains exact.
    """
    observed_rows = proof.get('rows')
    users = list(range(0, len(observed_rows), 2)) if type(observed_rows) is list else []
    room = proof.get('room', {}); witness = proof.get('room_witness', {})
    scope = proof.get('operation_scope', {}); cache = proof.get('rendered_prompt_receipt', {})
    response = value.get('response', {}); decision = response.get('decision', {})
    if not (type(room) is dict and type(witness) is dict and type(scope) is dict and type(cache) is dict
            and type(response) is dict and type(decision) is dict
            and (prior or decision.get('action') == 'SCREENING' and decision.get('question') == ''
                and response.get('needs_followup') is False)):
        return None
    if not (len(rows) >= 2 and len(rows) % 2 == 0 and type(observed_rows) is list
            and (len(rows) < len(observed_rows) and observed_rows[:len(rows)] == rows
                if prior else observed_rows == rows)
            and proof.get('kind') == RECEIVED_KIND and type(proof.get('schema_version')) is int
            and proof['schema_version'] == 2
            and proof.get('native_source_sha256') == RECEIVED_NATIVE_SOURCE
            and proof.get('operation') == payload['operation']
            and proof.get('request_sha256') == payload['request_sha256']
            and proof.get('payload_sha256') == _digest(payload)
            and proof.get('status') == 'CONNECTED' and proof.get('stage') == 'OBSERVED_WITHOUT_COMPLETION'
            and proof.get('errors') == [] and type(proof.get('stable_snapshot_reads')) is int
            and proof['stable_snapshot_reads'] == 4
            and proof.get('room_initial_state') == 'BOUND'
            and _finite(proof.get('observed_at')) and _finite(proof.get('finished_at'))
            and 0 < proof['observed_at'] <= proof['finished_at']
            and proof.get('operation_completed') is False
            and all(type(proof.get(key)) is int and proof[key] == 0
                for key in ('orders_sent', 'model_calls', 'provider_messages', 'uploads'))
            and proof.get('file_tiles') == [] and proof.get('receipt_files') == {}
            and proof.get('prepared_materials', []) == []
            and room.get('day') == payload['operation'][:10]
            and type(room.get('room_id')) is str and re.fullmatch('[a-f0-9]{32}', room['room_id'])
            and room.get('url') == proof.get('page_url')
            and type(room['url']) is str and room['url'].startswith('https://app.neurobro.ai/')
            and witness.get('native_room_matches') is True and witness.get('same_loaded_room_verified') is True
            and witness.get('journal_url_matches') is True
            and witness.get('initial_screening_user_rows') == [0] and witness.get('followup_user_rows') == users[1:]
            and scope.get('verified') is True and scope.get('initial_user') == 0
            and scope.get('latest_user') == len(observed_rows) - 2 and scope.get('reply_row') == len(observed_rows) - 1
            and scope.get('user_rows') == users and scope.get('reply_complete') is True
            and scope.get('unmatched_intents') == []
            and cache.get('operation') == payload['operation'] and cache.get('payload_sha256') == _digest(payload)
            and type(cache.get('rendered_prompt')) is str and cache.get('rendered_sha256') == _sha(cache['rendered_prompt'])
            and cache['rendered_prompt'] == rows[0].get('text') and cache['rendered_prompt'].count(payload['marker']) == 1):
        return None
    request = value.get('request', {}); context = request.get('conversation_context')
    if not (type(context) is dict and set(context) == {'native_operation', 'native_request_sha256', 'turns'}
            and context['native_operation'] == payload['operation']
            and context['native_request_sha256'] == payload['request_sha256']
            and type(context['turns']) is list and len(context['turns']) == len(rows)):
        return None
    original = context['turns']; original_ids = []; current_ids = []; changed = False
    for index, (source, current) in enumerate(zip(original, rows)):
        if not (type(source) is dict and type(current) is dict
                and set(source) <= {'role', 'text', 'id', 'complete', 'attachments'}
                and set(current) <= {'role', 'text', 'id', 'complete', 'attachments'}
                and source.get('role') == current.get('role') == ('user' if index % 2 == 0 else 'assistant')
                and type(source.get('text')) is str and bool(source['text'])
                and source.get('attachments', []) == current.get('attachments', []) == []):
            return None
        if index % 2 == 0:
            if source != current:
                return None
        else:
            if not (source.get('complete') is current.get('complete') is True
                    and all(type(row.get('id')) is str and re.fullmatch('[A-Za-z0-9_.:-]{1,160}', row['id'])
                        for row in (source, current))
                    and {key: item for key, item in source.items() if key != 'id'}
                        == {key: item for key, item in current.items() if key != 'id'}):
                return None
            original_ids.append(source['id']); current_ids.append(current['id'])
            changed = changed or source['id'] != current['id']
    if not (changed and len(set(original_ids)) == len(original_ids)
            and len(set(current_ids)) == len(current_ids)):
        return None
    return original


def _screening_review(proof, payload, rows, *, with_request=False, prior=False):
    """Return only an actual DONE Mini review of this exact native transcript."""
    reply = rows[-1]['text']; reply_sha = _sha(reply); transcript = _digest(rows)
    request_id = _digest(dict(operation=payload['operation'], request_sha256=payload['request_sha256'],
        reply_sha256=reply_sha, phase='SCREENING', transcript_sha256=transcript))
    conversation = 'neurobro:' + proof['room']['day'] + ':' + proof['room']['room_id']
    identity = dict(operation=payload['operation'], request_sha256=payload['request_sha256'],
        payload_sha256=_digest(payload), context_sha256=_digest(payload['context']), phase='SCREENING',
        conversation_id=conversation, transcript_sha256=transcript, request_id=request_id, reply_sha256=reply_sha)
    matched = None
    for entry in proof.get('review_receipts', []):
        value = _review_entry(entry)
        source_rows = rows
        if any(value.get(key) != expected for key, expected in identity.items()):
            if entry.get('name') != ('screening-review-' + _digest({key: payload[key]
                    for key in ('operation', 'request_sha256')}) + '-' + str(value.get('request_id')) + '.json'):
                continue
            source_rows = _received_screening_source_rows(proof, payload, rows, value, prior=prior)
            if source_rows is None:
                continue
            source_transcript = _digest(source_rows)
            source_request_id = _digest(dict(operation=payload['operation'], request_sha256=payload['request_sha256'],
                reply_sha256=reply_sha, phase='SCREENING', transcript_sha256=source_transcript))
            source_identity = {**identity, 'transcript_sha256': source_transcript, 'request_id': source_request_id}
            if any(value.get(key) != expected for key, expected in source_identity.items()):
                continue
        else:
            source_identity = identity
        request_id = source_identity['request_id']
        request = value.get('request'); response = value.get('response'); done = value.get('model_operation')
        _require(value.get('schema_version') == 1 and type(value.get('schema_version')) is int
            and value.get('kind') == 'NATIVE_SCREENING_MINI_REVIEW_V1'
            and _finite(value.get('observed_at')) and value['observed_at'] <= proof['finished_at']
            and type(request) is dict and set(request) in (
                {'schema_version', 'request_id', 'conversation_id', 'phase', 'reply',
                    'reply_sha256', 'market_context', 'gate', 'deadline_epoch'},
                {'schema_version', 'request_id', 'conversation_id', 'phase', 'reply',
                    'reply_sha256', 'market_context', 'gate', 'deadline_epoch', 'conversation_context'})
            and type(request['schema_version']) is int and request['schema_version'] == 1
            and all(request[key] == source_identity[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256'))
            and request['reply'] == reply and request['market_context'] is None
            and request['gate'] == {'robot_on': True, 'native_dispatch_verified': True}
            and all(type(flag) is bool for flag in request['gate'].values())
            and _finite(request['deadline_epoch'])
            and type(response) is dict and set(response) == {'schema_version', 'ok', 'request_id', 'conversation_id',
                'phase', 'reply_sha256', 'authority', 'trading_authority', 'decision', 'needs_followup', 'reason'}
            and type(response['schema_version']) is int and response['schema_version'] == 1 and response['ok'] is True
            and all(response[key] == source_identity[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256'))
            and response['authority'] == 'DIALOGUE_CONTROL_ONLY' and response['trading_authority'] is False
            and response['reason'] == 'DIALOGUE_DECISION' and type(response['needs_followup']) is bool)
        if 'conversation_context' in request:
            context = request['conversation_context']
            _require(type(context) is dict
                and set(context) == {'native_operation', 'native_request_sha256', 'turns'}
                and context['native_operation'] == payload['operation']
                and context['native_request_sha256'] == payload['request_sha256']
                and context['turns'] == source_rows)
        decision = response['decision']
        _require(type(decision) is dict and set(decision) == {'action', 'symbols', 'question'}
            and decision['action'] in ('SCREENING', 'HOLD', 'CLARIFY') and type(decision['symbols']) is list
            and type(decision['question']) is str and len(decision['question']) <= 1600
            and response['needs_followup'] is (decision['action'] == 'CLARIFY')
            and (bool(decision['question'].strip()) if response['needs_followup'] else decision['question'] == '')
            and type(done) is dict and set(done) == {'operation_id', 'kind', 'request_hash', 'state', 'result', 'updated_at'}
            and done['operation_id'] in ('delegated-model:' + request_id,
                'delegated-model-screening-recovery:' + request_id) and done['kind'] == 'DELEGATED_MODEL_DIALOGUE'
            # The authenticated DONE lookup preserves the historical request
            # hash. Its original technical deadline is not stored in the
            # operations row and can differ from today's read-only query.
            and done['state'] == 'DONE' and type(done['request_hash']) is str
            and re.fullmatch('[a-f0-9]{64}', done['request_hash'])
            and type(done['result']) is str and _finite(done['updated_at'])
            and 0 < done['updated_at'] <= value['observed_at'])
        try:
            actual = json.loads(done['result'])
        except (ValueError, TypeError):
            raise Review('SCREENING_RESPONSE_RECOVERY_UNVERIFIED') from None
        _require(actual == response)
        result = (request, response) if with_request else response
        if not prior:
            return result
        _require(matched is None)
        matched = result
    return matched


def _reviewed_screening_output(proof, payload, rows, *, require_approval=False):
    """Project an actual sealed Mini SCREENING; preserve strict legacy reads."""
    from agent.neurobro_reply import parse_reply_for_payload, screening_interpretation
    receipt = _screening_review(proof, payload, rows, with_request=True)
    request, review = receipt if receipt is not None else (None, None)
    if require_approval:
        # Request an actual read-only Mini review before imposing a local text
        # layout. No symbols or native completion are admitted by this branch.
        _require(review is not None, 'SCREENING_MINI_APPROVAL_NOT_RETAINED')
    if (review is not None and review['decision']['action'] == 'SCREENING'
            and review['needs_followup'] is False):
        try:
            source_rows = request.get('conversation_context', {}).get('turns', rows)
            output = screening_interpretation(rows[-1]['text'], payload, request, review, source_rows)
        except ValueError:
            raise Review('SCREENING_RESPONSE_RECOVERY_UNVERIFIED') from None
    else:
        # Historical observations with no actual matching Mini request and
        # HOLD/CLARIFY decisions cannot acquire semantic selection authority.
        output = parse_reply_for_payload(rows[-1]['text'], payload)
    return output, review


def screening_interpretation_proof_output(proof, payload, text, *, created, received, retained):
    """Validate durable native/Mini provenance without a model or browser call."""
    _require(type(proof) is dict and set(proof) == {'kind', 'operation', 'request_sha256',
        'payload_sha256', 'assistant_sha256', 'room', 'turns', 'observed_at', 'review_receipt'}
        and proof['kind'] == 'NATIVE_SCREENING_INTERPRETATION_V1'
        and proof['operation'] == payload['operation']
        and proof['request_sha256'] == payload['request_sha256']
        and proof['payload_sha256'] == _digest(payload) and proof['assistant_sha256'] == _sha(text)
        and _finite(created) and _finite(received) and _finite(retained) and _finite(proof['observed_at'])
        and 0 < created <= received <= retained and created <= proof['observed_at'] <= retained)
    room, rows, entry = proof['room'], proof['turns'], proof['review_receipt']
    _require(type(room) is dict and set(room) == {'day', 'room_id', 'url'}
        and room['day'] == payload['operation'][:10] and type(room['room_id']) is str
        and re.fullmatch('[a-f0-9]{32}', room['room_id']) and type(room['url']) is str
        and room['url'].startswith('https://app.neurobro.ai/')
        and type(rows) is list and len(rows) >= 2 and len(rows) % 2 == 0
        and type(entry) is dict and set(entry) == {'name', 'sha256', 'bytes', 'value'})
    ids = []
    for index, row in enumerate(rows):
        _require(type(row) is dict and row.get('role') == ('user' if index % 2 == 0 else 'assistant')
            and type(row.get('text')) is str and bool(row['text']) and row.get('attachments', []) == [])
        if index % 2:
            _require(row.get('complete') is True and type(row.get('id')) is str
                and re.fullmatch('[A-Za-z0-9_.:-]{1,160}', row['id']))
            ids.append(row['id'])
    _require(len(ids) == len(set(ids)) and rows[-1]['text'] == text
        and rows[0]['text'].count(payload['marker']) == 1
        and all(payload['marker'] not in row['text'] for row in rows[2::2]))
    native = dict(room=room, rows=rows, finished_at=proof['observed_at'], review_receipts=[entry])
    request, review = _screening_review(native, payload, rows, with_request=True) or (None, None)
    _require(review is not None and review['decision']['action'] == 'SCREENING'
        and review['needs_followup'] is False and entry['value']['observed_at'] == proof['observed_at']
        and entry['name'] == 'screening-review-' + _digest({key: payload[key]
            for key in ('operation', 'request_sha256')}) + '-' + request['request_id'] + '.json')
    from agent.neurobro_reply import screening_interpretation, screening_input_unreadable
    _require(not screening_input_unreadable(text), 'NEUROBRO_INPUT_UNREADABLE')
    try:
        return screening_interpretation(text, payload, request, review, rows)
    except ValueError:
        raise Review('SCREENING_RESPONSE_RECOVERY_UNVERIFIED') from None


def _received_interpretation_proof(proof, payload):
    """Copy an existing final DONE review; never manufacture Mini approval."""
    matched = _screening_review(proof, payload, proof['rows'], with_request=True)
    request, review = matched if matched is not None else (None, None)
    if review is None or review['decision']['action'] != 'SCREENING' or review['needs_followup']:
        return None
    entries = [entry for entry in proof['review_receipts']
        if entry['value'].get('request_id') == review['request_id']]
    _require(len(entries) == 1)
    return dict(kind='NATIVE_SCREENING_INTERPRETATION_V1', operation=payload['operation'],
        request_sha256=payload['request_sha256'], payload_sha256=_digest(payload),
        assistant_sha256=_sha(proof['rows'][-1]['text']),
        room={key: proof['room'][key] for key in ('day', 'room_id', 'url')},
        turns=copy.deepcopy(request.get('conversation_context', {}).get('turns', proof['rows'])),
        observed_at=entries[0]['value']['observed_at'],
        review_receipt=copy.deepcopy(entries[0]))


def _received_coin_summary(count):
    _require(type(count)is int and count in(1,2))
    return ('Mohon ringkas '+str(count)+' coin pilihanmu sesuai kapasitas '
        'yang diminta dalam bentuk COIN: simbol USDT Perpetual. '
        'Jangan sertakan coin pembanding sebagai pilihan.')


def _review_source_identity(proof):
    """Bind an owned turn; read clocks and unrelated history offsets may change."""
    return dict(operation=proof['operation'], request_sha256=proof['request_sha256'],
        payload_sha256=proof['payload_sha256'], native_source_sha256=proof['native_source_sha256'],
        page_url=proof['page_url'], room={key: proof['room'][key] for key in ('day', 'room_id', 'url')},
        rows=proof['rows'], operation_scope=proof['operation_scope'],
        rendered_prompt_receipt=proof['rendered_prompt_receipt'])


def _review_return(returned, source, payload, recorded):
    """Only the authenticated review-only RPC can author this positive closure."""
    _require(type(returned) is dict and set(returned) == {
        'kind', 'operation', 'request_sha256', 'operation_completed', 'review_receipts'}
        and returned['kind'] == REVIEW_RETURN_KIND and returned['operation_completed'] is False
        and all(returned[key] == payload[key] for key in ('operation', 'request_sha256'))
        and type(returned['review_receipts']) is list and _finite(recorded)
        and source['finished_at'] <= recorded)
    # The actual review can finish after its source observation. Use the real
    # receipt-return time only to check review chronology, never rewrite capture.
    review = _screening_review({**source, 'review_receipts': returned['review_receipts'],
        'finished_at': recorded}, payload, source['rows'])
    _require(review is not None and review['needs_followup'] is True
        and review['decision']['action'] == 'CLARIFY')
    entries = [entry for entry in returned['review_receipts']
        if entry['value'].get('request_id') == review['request_id']]
    previous = [entry for entry in source['review_receipts']
        if entry['value'].get('request_id') == review['request_id']]
    _require(len(entries) == 1 and (not previous or previous == entries))
    return entries[0]


def retain_screening_review_return(provider, envelope, returned, *, catalog, max_age,
        now=None, permitted=lambda: True):
    """Append the real NO-SEND review return without changing its original job."""
    db = provider.db; current = time.time() if now is None else now
    _require(not db.in_transaction and _finite(current) and permitted() is True)
    operation = envelope.get('operation'); body, request_hash, match = stored_screening_request(db, operation)
    payload = {**body, 'request_sha256': request_hash}; cycle = operation.rsplit(':screening:', 1)[0]
    before = _snapshot(db, operation, cycle)
    api, job, cycle_row, settings = (before[key] for key in ('api_requests', 'robot_jobs', 'robot_cycles', 'robot_settings'))
    _require(all(value is not None for value in (api, job, cycle_row, settings))
        and type(api['attempts']) is int and api['attempts'] == 1 and api['output'] is None
        and api['idempotency'] is None and api['state'] in ('PENDING', 'NEEDS_REVIEW')
        and job['operation'] == operation and job['cycle'] == cycle and job['kind'] == 'SCREENING'
        and job['symbol'] is None and job['risk_target'] is None and job['state'] in ('PENDING', 'NEEDS_REVIEW')
        and cycle_row['id'] == cycle and cycle_row['day'] == match[1] and cycle_row['entry_epoch'] == int(match[2])
        and cycle_row['state'] in ('ACTIVE', 'NEEDS_REVIEW') and settings['enabled'] == 1
        and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
    data = json.loads(cycle_row['data'])
    _require(type(data) is dict and data.get('queue') == [] and type(data.get('screen')) is int
        and data['screen'] == int(match[3]) - 1)
    validate_received_screening(provider, envelope, payload, api['created'], catalog=catalog,
        max_age=max_age, now=current, require_approval=False)
    _review_return(returned, envelope['observation'], payload, current)
    source = _wire(envelope); result = _wire(returned); digest = _sha(result)
    db.execute(REVIEW_RETURN_SCHEMA)
    db.execute('BEGIN IMMEDIATE')
    try:
        _require(permitted() is True and _snapshot(db, operation, cycle) == before, 'RESEARCH_PAUSED')
        existing = db.execute('SELECT * FROM screening_review_returns WHERE operation=? AND returned_sha256=?',
            (operation, digest)).fetchone()
        if existing is None:
            db.execute('INSERT INTO screening_review_returns VALUES(?,?,?,?,?,?,?)',
                (operation, request_hash, _sha(source), source, digest, result, current))
        else:
            _require(existing['request_sha256'] == request_hash and existing['returned'] == result
                and existing['source_sha256'] == _sha(existing['source'])
                and _review_source_identity(json.loads(existing['source'])['observation'])
                    == _review_source_identity(envelope['observation']))
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK'); raise


def _retained_review_return(provider, envelope, payload, review, *, catalog, max_age):
    """A normal CLARIFY receipt alone never proves that a followup was not sent."""
    db = getattr(provider, 'db', None)
    if db is None:
        return False
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='screening_review_returns'").fetchone():
        return False
    for row in db.execute('SELECT * FROM screening_review_returns WHERE operation=?', (payload['operation'],)):
        _require(row['request_sha256'] == payload['request_sha256']
            and row['source_sha256'] == _sha(row['source']) and row['returned_sha256'] == _sha(row['returned'])
            and _finite(row['recorded']))
        source = json.loads(row['source']); returned = json.loads(row['returned'])
        if _review_source_identity(source['observation']) != _review_source_identity(envelope['observation']):
            continue
        _require(row['recorded'] <= envelope['observation']['finished_at'])
        api = _row(db, 'api_requests', 'operation', payload['operation'])
        validate_received_screening(provider, source, payload, api['created'], catalog=catalog,
            max_age=max_age, now=row['recorded'], retained=True, require_approval=False)
        entry = _review_return(returned, source['observation'], payload, row['recorded'])
        _require(entry['value']['response'] == review and entry in envelope['observation']['review_receipts'])
        return True
    return False


def _received_screening_shape(envelope, payload, created, *, max_age, now, retained=False,
        allow_checkpointed_malformed=False):
    """Shared positive custody, independent of whether text is actionable."""
    _require(type(envelope) is dict and envelope.get('kind') == RECEIVED_KIND
        and envelope.get('operation_completed') is False and envelope.get('operation') == payload['operation']
        and envelope.get('request_sha256') == payload['request_sha256'])
    proof = envelope.get('observation'); raw = _wire(proof)
    _require(envelope.get('observation_sha256') == _sha(raw)
        and type(envelope.get('observation_bytes')) is int and envelope['observation_bytes'] == len(raw.encode())
        and type(envelope.get('capture_name')) is str and type(envelope.get('capture_sha256')) is str
        and re.fullmatch('[a-f0-9]{64}', envelope['capture_sha256'])
        and re.fullmatch(r'received-analysis-observation-[a-f0-9]{16}-' + envelope['capture_sha256'] + r'\.json', envelope['capture_name'])
        and type(envelope.get('capture_bytes')) is int and 0 < envelope['capture_bytes'] <= 8 * 1024 * 1024)
    _require(type(proof) is dict and type(proof.get('schema_version')) is int and proof['schema_version'] == 2
        and proof.get('kind') == RECEIVED_KIND and proof.get('operation') == payload['operation']
        and proof.get('request_sha256') == payload['request_sha256'] and proof.get('payload_sha256') == _digest(payload)
        and proof.get('native_source_sha256') == RECEIVED_NATIVE_SOURCE and proof.get('operation_completed') is False
        and all(type(proof.get(key)) is int and proof[key] == 0 for key in ('orders_sent', 'model_calls', 'provider_messages', 'uploads')))
    _require(proof.get('status') == 'CONNECTED', 'NEUROBRO_' + str(proof.get('status', 'UNAVAILABLE')))
    _require(proof.get('stage') == 'OBSERVED_WITHOUT_COMPLETION' and proof.get('errors') == []
        and _finite(created) and _finite(now) and _finite(proof.get('observed_at')) and _finite(proof.get('finished_at'))
        and 0 < created <= proof['observed_at'] <= proof['finished_at'] <= now
        and (retained or now - proof['finished_at'] <= 120)
        and type(max_age) is int and 30 <= max_age <= 300)
    rows = proof.get('rows'); room = proof.get('room'); witness = proof.get('room_witness'); scope = proof.get('operation_scope')
    _require(type(rows) is list and len(rows) >= 2 and len(rows) % 2 == 0
        and type(room) is dict and type(witness) is dict and type(scope) is dict
        and type(proof.get('row_offset')) is int and proof['row_offset'] >= 0
        and proof.get('file_tiles') == [] and proof.get('receipt_files') == {}
        and proof.get('prepared_materials', []) == [] and type(proof.get('review_receipts')) is list)
    users = list(range(0, len(rows), 2))
    checkpointed = allow_checkpointed_malformed and scope.get('verified') is False
    if checkpointed:
        # A bounded exception for NOEXEC only: the private room journal had
        # already checkpointed the exact final pair before a reloaded DOM
        # prepended other turns. This is not positive reply or Send authority.
        anchors = room.get('anchors')
        extension = envelope.get('retained_screening_mini_rejection')
        originals = rows
        if extension is not None:
            _require(type(extension) is dict and set(extension) == {'anchor_pair'})
            originals = extension['anchor_pair']
            _require(type(originals) is list and len(originals) == len(rows) == 2
                and all(type(row) is dict for row in originals + rows)
                and originals[0] == {k:v for k,v in rows[0].items() if k != 'attachments'}
                and {k:v for k,v in originals[1].items() if k != 'id'}
                    == {k:v for k,v in rows[1].items() if k not in ('id','attachments')}
                and originals[1].get('role') == 'assistant' and originals[1].get('complete') is True
                and all(type(row.get('id')) is str and re.fullmatch('[A-Za-z0-9_.:-]{1,160}', row['id'])
                    for row in (originals[1],rows[1])))
        _require(len(rows) == 2 and type(anchors) is list and len(anchors) >= 2
            and all(type(a) is str and re.fullmatch('[a-f0-9]{64}', a) for a in anchors)
            and all(type(r) is dict for r in rows)
            and [_digest({key: item for key, item in row.items() if key != 'attachments'})
                 for row in originals] == anchors[-2:]
            and scope.get('reason') == 'SCREENING_TRANSCRIPT_UNVERIFIED'
            and proof.get('room_initial_state') == 'BOUND'
            and witness.get('journal_url_matches') is True
            and witness.get('same_loaded_room_verified') is False)
    _require((scope.get('verified') is True or checkpointed) and scope.get('unmatched_intents') == []
        and scope.get('initial_user') == 0 and scope.get('latest_user') == len(rows) - 2
        and scope.get('user_rows') == users and scope.get('reply_row') == len(rows) - 1
        and scope.get('reply_complete') is True and type(proof.get('stable_snapshot_reads')) is int
        and proof['stable_snapshot_reads'] == 4, 'SCREENING_REPLY_NOT_COMPLETE')
    _require(room.get('day') == payload['operation'][:10] and type(room.get('room_id')) is str
        and re.fullmatch('[a-f0-9]{32}', room['room_id']) and room.get('url') == proof.get('page_url')
        and type(room['url']) is str and room['url'].startswith('https://app.neurobro.ai/')
        and (checkpointed or witness.get('native_room_matches') is True
            and witness.get('same_loaded_room_verified') is True)
        and witness.get('initial_screening_user_rows') == [0] and witness.get('followup_user_rows') == users[1:])
    cache = proof.get('rendered_prompt_receipt')
    _require(type(cache) is dict and cache.get('operation') == payload['operation']
        and cache.get('payload_sha256') == proof['payload_sha256'] and type(cache.get('rendered_prompt')) is str
        and cache.get('rendered_sha256') == _sha(cache['rendered_prompt'])
        and cache['rendered_prompt'] == rows[0].get('text') and cache['rendered_prompt'].count(payload['marker']) == 1)
    ids = []
    for index, row in enumerate(rows):
        _require(type(row) is dict and row.get('role') == ('user' if index % 2 == 0 else 'assistant')
            and type(row.get('text')) is str and bool(row['text']) and row.get('attachments', []) == [])
        if index % 2:
            _require(row.get('complete') is True and type(row.get('id')) is str
                and re.fullmatch('[A-Za-z0-9_.:-]{1,160}', row['id']), 'SCREENING_REPLY_NOT_COMPLETE')
            ids.append(row['id'])
    _require(len(ids) == len(set(ids)) and all(payload['marker'] not in row['text'] for row in rows[2::2]))
    return proof


def _terminal_provider_error_shape(envelope, payload, created, *, max_age, now, retained=False):
    """Prove a posted request has a terminal site error, never an author reply.

    This independent negative contract cannot authorize a selection, HOLD,
    response ID, model retry or order. The positive reply contract above stays
    unchanged, including its complete-assistant and source approval guards.
    """
    _require(type(envelope) is dict and envelope.get('kind') == RECEIVED_KIND
        and envelope.get('operation_completed') is False
        and envelope.get('operation') == payload['operation']
        and envelope.get('request_sha256') == payload['request_sha256'])
    proof = envelope.get('observation'); raw = _wire(proof)
    _require(type(proof) is dict and envelope.get('observation_sha256') == _sha(raw)
        and type(envelope.get('observation_bytes')) is int
        and envelope['observation_bytes'] == len(raw.encode()) <= 8 * 1024 * 1024
        and type(envelope.get('capture_sha256')) is str
        and re.fullmatch('[a-f0-9]{64}', envelope['capture_sha256'])
        and type(envelope.get('capture_name')) is str
        and re.fullmatch(r'received-analysis-observation-[a-f0-9]{16}-'
            + envelope['capture_sha256'] + r'\.json', envelope['capture_name'])
        and type(envelope.get('capture_bytes')) is int
        and 0 < envelope['capture_bytes'] <= 8 * 1024 * 1024)
    _require(type(proof.get('schema_version')) is int and proof['schema_version'] == 2
        and proof.get('kind') == RECEIVED_KIND and proof.get('operation') == payload['operation']
        and proof.get('request_sha256') == payload['request_sha256']
        and proof.get('payload_sha256') == _digest(payload)
        and proof.get('native_source_sha256') == RECEIVED_NATIVE_SOURCE
        and proof.get('operation_completed') is False
        and all(type(proof.get(key)) is int and proof[key] == 0
            for key in ('orders_sent', 'model_calls', 'provider_messages', 'uploads')))
    _require(proof.get('status') == 'CONNECTED', 'NEUROBRO_' + str(proof.get('status', 'UNAVAILABLE')))
    _require(proof.get('stage') == 'OBSERVED_WITHOUT_COMPLETION' and proof.get('errors') == []
        and proof.get('room_initial_state') in ('SENT', 'BOUND')
        and _finite(created) and _finite(now) and _finite(proof.get('observed_at'))
        and _finite(proof.get('finished_at')) and 0 < created <= proof['observed_at'] <= proof['finished_at'] <= now
        and (retained or now - proof['finished_at'] <= 120)
        and type(max_age) is int and 30 <= max_age <= 300
        and type(proof.get('stable_snapshot_reads')) is int and proof['stable_snapshot_reads'] == 4)
    rows, room, witness, scope, cache = (proof.get(key) for key in (
        'rows', 'room', 'room_witness', 'operation_scope', 'rendered_prompt_receipt'))
    _require(type(rows) is list and len(rows) == 1 and type(rows[0]) is dict
        and rows[0].get('role') == 'user' and type(rows[0].get('text')) is str and bool(rows[0]['text'])
        and rows[0].get('attachments', []) == []
        and type(room) is dict and type(witness) is dict and type(scope) is dict
        and proof.get('file_tiles') == [] and proof.get('receipt_files') == {}
        and proof.get('prepared_materials', []) == [] and proof.get('review_receipts') == [])
    _require(scope.get('verified') is False and scope.get('initial_user') == 0
        and scope.get('latest_user') == 0 and scope.get('user_rows') == [0]
        and scope.get('reply_row') is None and scope.get('reply_complete') is False
        and scope.get('unmatched_intents') == [] and scope.get('reason') in (
            'SCREENING_TRANSCRIPT_UNVERIFIED', 'SCREENING_REPLY_NOT_COMPLETE')
        and type(proof.get('row_offset')) is int and proof['row_offset'] >= 0)
    _require(room.get('day') == payload['operation'][:10] and type(room.get('room_id')) is str
        and re.fullmatch('[a-f0-9]{32}', room['room_id'])
        and room.get('url') == proof.get('page_url') and type(room['url']) is str
        and room['url'].startswith('https://app.neurobro.ai/')
        and witness.get('native_room_matches') is True and witness.get('same_loaded_room_verified') is True
        and witness.get('journal_url_matches') is True
        and witness.get('initial_screening_user_rows') == [0] and witness.get('followup_user_rows') == [])
    _require(type(cache) is dict and cache.get('operation') == payload['operation']
        and cache.get('payload_sha256') == proof['payload_sha256']
        and type(cache.get('rendered_prompt')) is str and cache['rendered_prompt'] == rows[0]['text']
        and cache.get('rendered_sha256') == _sha(cache['rendered_prompt'])
        and cache['rendered_prompt'].count(payload['marker']) == 1)
    error = proof.get('screening_terminal_error')
    fields = {'schema_version', 'kind', 'operation', 'request_sha256', 'payload_sha256', 'marker',
        'native_source_sha256', 'room', 'rendered_prompt_sha256', 'user_row', 'row_count',
        'user_identity_sha256', 'rows_identity_sha256', 'prefix_identity_sha256', 'row_identities',
        'terminal_ui', 'observed_at', 'stable_snapshot_reads'}
    _require(type(error) is dict and set(error) == fields
        and type(error['schema_version']) is int and error['schema_version'] == 1
        and error['kind'] == PROVIDER_ERROR_KIND
        and all(error[key] == payload[key] for key in ('operation', 'request_sha256', 'marker'))
        and error['payload_sha256'] == proof['payload_sha256']
        and error['native_source_sha256'] == RECEIVED_NATIVE_SOURCE
        and error['room'] == {key: room[key] for key in ('day', 'room_id', 'url')}
        and error['rendered_prompt_sha256'] == cache['rendered_sha256']
        and _finite(error['observed_at'])
        and error['observed_at'] == proof['observed_at']
        and type(error['stable_snapshot_reads']) is int and error['stable_snapshot_reads'] == 4)
    identifiers = error['row_identities']
    identity = _digest({key: value for key, value in rows[0].items() if key != 'attachments'})
    _require(type(identifiers) is list and identifiers
        and all(type(value) is str and re.fullmatch('[a-f0-9]{64}', value) for value in identifiers)
        and type(error['row_count']) is int and error['row_count'] == len(identifiers)
        and type(error['user_row']) is int and error['user_row'] == len(identifiers) - 1 == proof['row_offset']
        and error['user_identity_sha256'] == identifiers[-1] == identity
        and error['rows_identity_sha256'] == _digest(identifiers)
        and error['prefix_identity_sha256'] == _digest(identifiers[:-1]))
    ui = error['terminal_ui']
    _require(type(ui) is dict and set(ui) == {'contract', 'body_text', 'body_sha256', 'body_bytes',
        'rendered_prompt_occurrences', 'marker_occurrences', 'suffix'}
        and ui['contract'] == 'RENDERED_BODY_TERMINAL_SUFFIX_ID_V1'
        and type(ui['body_text']) is str and '\r' not in ui['body_text']
        and type(ui['body_bytes']) is int and 0 < ui['body_bytes'] == len(ui['body_text'].encode()) <= 8 * 1024 * 1024
        and ui['body_sha256'] == _sha(ui['body_text'])
        and type(ui['rendered_prompt_occurrences']) is int and ui['rendered_prompt_occurrences'] == 1
        and type(ui['marker_occurrences']) is int and ui['marker_occurrences'] == 1
        and ui['body_text'].count(cache['rendered_prompt']) == ui['body_text'].count(payload['marker']) == 1
        and type(ui['suffix']) is str and ui['suffix'] == ui['body_text'].split(cache['rendered_prompt'], 1)[1]
        and re.fullmatch(PROVIDER_ERROR_SUFFIX, ui['suffix']))
    return proof


def _provider_error_cycle_data(before, *, index, count):
    data = json.loads(before['robot_cycles']['data'])
    data.update(screen=index, replacement_due=count, queue=[], round_symbols=[])
    if index:
        data['replacements'] += 1
    return data


def _terminal_ancestor_seal(db, payload, room, ancestor, created):
    """A late assistant row can only belong to the immediately preceding sealed job."""
    _require(db is not None and type(ancestor) is dict and set(ancestor) == {
        'operation', 'request_sha256', 'rendered_prompt_sha256', 'rows_identity_sha256',
        'user_identity_sha256', 'assistant_sha256'})
    _require(all(type(ancestor[key]) is str and re.fullmatch('[a-f0-9]{64}', ancestor[key])
        for key in ancestor if key != 'operation'))
    current = payload['operation'].rsplit(':', 2)
    prior = ancestor['operation']
    _require(type(prior) is str and int(current[1]) > 0
        and prior in (current[0] + ':' + str(int(current[1]) - 1) + ':1',
                      current[0] + ':' + str(int(current[1]) - 1) + ':2'))
    before_body, request_hash, _ = stored_screening_request(db, prior)
    journal = _row(db, 'screening_response_recoveries', 'operation', prior)
    _require(journal is not None and request_hash == ancestor['request_sha256']
        and journal['created'] < created)
    _, envelope = _sealed_provider_error(db, journal, before_body, request_hash)
    terminal = envelope['observation']['screening_terminal_error']
    _require(terminal['room'] == {key: room[key] for key in ('day', 'room_id', 'url')}
        and terminal['row_identities'] == room['anchors']
        and all(terminal[key] == ancestor[key] for key in (
            'rendered_prompt_sha256', 'rows_identity_sha256', 'user_identity_sha256')))


def _absent_screening_history(envelope, payload, created, *, now, retained=False, db=None):
    """Accept a bounded search of the owned room, never infer non-delivery."""
    from .owner_source_protocol import NEW_OPERATION_SECONDS

    _require(type(envelope) is dict and envelope.get('kind') == RECEIVED_KIND
        and envelope.get('operation_completed') is False
        and envelope.get('operation') == payload['operation']
        and envelope.get('request_sha256') == payload['request_sha256'])
    proof = envelope.get('observation')
    _require(type(proof) is dict)
    search = proof.get('screening_history_search')
    _require(type(search) is dict and search.get('outcome') in UNKNOWN_HISTORY_OUTCOMES)
    unbound = search['outcome'] == 'UNBOUND_INITIAL_EXHAUSTED'
    late_ancestor = search['outcome'] == TERMINAL_ANCESTOR_ABSENT
    raw = _wire(proof)
    capture_hash = envelope.get('capture_sha256')
    capture_key = _digest({key: payload[key] for key in ('operation', 'request_sha256')})[:16]
    _require(envelope.get('observation_sha256') == _sha(raw)
        and type(envelope.get('observation_bytes')) is int and envelope['observation_bytes'] == len(raw.encode())
        and type(capture_hash) is str and re.fullmatch('[a-f0-9]{64}', capture_hash)
        and type(envelope.get('capture_name')) is str
        and envelope['capture_name'] == 'received-analysis-observation-' + capture_key + '-' + capture_hash + '.json'
        and type(envelope.get('capture_bytes')) is int and 0 < envelope['capture_bytes'] <= 8 * 1024 * 1024)
    _require(type(proof.get('schema_version')) is int and proof['schema_version'] == 2
        and proof.get('kind') == RECEIVED_KIND and proof.get('operation') == payload['operation']
        and proof.get('request_sha256') == payload['request_sha256']
        and proof.get('payload_sha256') == _digest(payload)
        and proof.get('native_source_sha256') == RECEIVED_NATIVE_SOURCE
        and proof.get('operation_completed') is False
        and proof.get('stage') == 'OBSERVED_WITHOUT_COMPLETION' and proof.get('errors') == []
        and proof.get('status') == 'CONNECTED'
        and proof.get('room_initial_state') in ('SENT', 'BOUND')
        and proof.get('session_observation', {}).get('reason') == 'CONNECTED'
        and all(type(proof.get(key)) is int and proof[key] == 0
            for key in ('orders_sent', 'model_calls', 'provider_messages', 'uploads'))
        and proof.get('history_restore_attempted') is True and proof.get('history_restored') is (not unbound)
        and type(proof.get('stable_snapshot_reads')) is int and proof['stable_snapshot_reads'] == 4
        and proof.get('rows') == [] and proof.get('row_offset') is None
        and proof.get('review_receipts') == [] and proof.get('receipt_files') == {}
        and proof.get('prepared_materials') == [] and proof.get('file_tiles') == []
        and not any(key in proof for key in ('screening_terminal_error', 'duplicate_screening_rows',
            'screening_review_identity', 'screening_ended_return_error')))
    scope = proof.get('operation_scope'); witness = proof.get('room_witness')
    _require(type(scope) is dict and scope.get('reason') == 'INITIAL_PROMPT_NOT_FOUND'
        and scope.get('verified') is False and scope.get('reply_complete') is False
        and scope.get('initial_user') is None and scope.get('latest_user') is None and scope.get('reply_row') is None
        and scope.get('user_rows') == [] and scope.get('unmatched_intents') == []
        and type(witness) is dict and witness.get('native_room_matches') is (not unbound)
        # The positive witness additionally requires the exact posted target.
        # The independently bound negative history search has no such row.
        and witness.get('same_loaded_room_verified') is False
        and witness.get('initial_screening_user_rows') == [] and witness.get('followup_user_rows') == [])
    room = proof.get('room'); cache = proof.get('rendered_prompt_receipt')
    _require(type(room) is dict and room.get('day') == payload['operation'][:10]
        and type(room.get('room_id')) is str and re.fullmatch('[a-f0-9]{32}', room['room_id'])
        and type(room.get('url')) is str and room['url'].startswith('https://app.neurobro.ai/')
        and type(proof.get('page_url')) is str and proof['page_url'].startswith('https://app.neurobro.ai/')
        and type(room.get('anchors')) is list
        and all(type(anchor) is str and re.fullmatch('[a-f0-9]{64}', anchor) for anchor in room['anchors'])
        and type(cache) is dict and cache.get('operation') == payload['operation']
        and cache.get('payload_sha256') == proof['payload_sha256']
        and type(cache.get('rendered_prompt')) is str and cache['rendered_prompt'].count(payload['marker']) == 1
        and cache.get('rendered_sha256') == _sha(cache['rendered_prompt']))
    search_fields = {'kind', 'operation', 'request_sha256', 'day', 'room_id',
            'rendered_prompt_sha256', 'started_at', 'finished_at', 'outcome', 'history_reselected',
            'strict_prefix_verified', 'journal_url_matches', 'target_matches', 'marker_mentions',
            'rows_count', 'anchors_count', 'rows_sha256', 'anchors_sha256', 'actor_owned', 'stage'}
    _require(set(search) == (search_fields | {'terminal_ancestor'} if late_ancestor else search_fields)
        and search['kind'] == SCREENING_HISTORY_SEARCH and search['stage'] == 'SCREENING'
        and search['operation'] == payload['operation'] and search['request_sha256'] == payload['request_sha256']
        and search['day'] == room['day'] and search['room_id'] == room['room_id']
        and search['rendered_prompt_sha256'] == cache['rendered_sha256']
        and search['actor_owned'] is True
        and search['history_reselected'] is (not unbound) and search['strict_prefix_verified'] is (not unbound)
        and search['journal_url_matches'] is (room['url'] == proof['page_url'])
        and all(type(search[key]) is int for key in ('target_matches', 'marker_mentions', 'rows_count', 'anchors_count'))
        and search['target_matches'] == search['marker_mentions'] == 0
        and search['rows_count'] >= 0 and search['anchors_count'] == len(room['anchors'])
        and search['anchors_sha256'] == _digest(room['anchors'])
        and type(search['rows_sha256']) is str and re.fullmatch('[a-f0-9]{64}', search['rows_sha256']))
    if unbound:
        # A first Send can have no rooted prefix or committed chat URL. A
        # complete search binds no result here. Retire the local execution
        # right, and wait for the ordinary next-day fresh room admission.
        _require(proof.get('room_initial_state') == 'SENT' and room['anchors'] == []
            and re.search(r':screening:0:[12]$', payload['operation'])
            and room.get('marker') == payload['marker']
            and room.get('first_prompt_sha256') == _sha(cache['rendered_prompt'].replace('\r\n', '\n').strip()))
    else:
        _require(search['journal_url_matches'] is True
            and search['anchors_count'] > 0
            and search['rows_count'] == search['anchors_count'] + int(late_ancestor))
        if late_ancestor:
            _terminal_ancestor_seal(db, payload, room, search['terminal_ancestor'], created)
    observed = proof.get('observed_at'); finished = proof.get('finished_at')
    _require(all(_finite(value) for value in (created, observed, finished, now, search['started_at'], search['finished_at']))
        and 0 < created <= observed <= search['started_at'] <= search['finished_at'] <= finished <= now
        and finished - observed <= 45 and (retained or now - finished <= 120)
        and datetime.fromtimestamp(created, ZoneInfo('Asia/Jakarta')).date().isoformat() == room['day'])
    ended = proof.get('screening_ended_return')
    if ended is not None:
        # Preserve the native return as additional custody. A crash may leave
        # no return file, and even an ended host call proves no site outcome.
        _require(type(ended) is dict and ended.get('kind') == ENDED_RETURN_KIND
            and ended.get('name') == 'native-return-failure-' + payload['request_sha256'] + '.json'
            and (ended.get('producer_source_sha256'), ended.get('hook_source_sha256')) in ENDED_RETURN_SOURCES
            and type(ended.get('value')) is dict)
        failure = ended['value']; failure_raw = _wire(failure, ascii=True)
        _require(ended.get('sha256') == _sha(failure_raw)
            and type(ended.get('bytes')) is int and 0 < ended['bytes'] == len(failure_raw.encode()) <= 65536
            and type(failure.get('schema_version')) is int and failure['schema_version'] == 1
            and failure.get('operation') == payload['operation']
            and failure.get('request_sha256') == payload['request_sha256']
            and failure.get('accepted_reply_sha256') is None and failure.get('followup_intent_sha256') == []
            and failure.get('phase') == 'INITIAL'
            and all(_finite(failure.get(key)) for key in ('clock', 'deadline', 'at'))
            and min(failure['clock'], failure['deadline']) > 0
            and created <= failure['at'] <= observed)
    _require(search['started_at'] > created + NEW_OPERATION_SECONDS + UNKNOWN_DISPATCH_GRACE_SECONDS,
        'SCREENING_UNKNOWN_DISPATCH_WINDOW')
    return proof


def _unknown_screening_preimage(before, operation, request_hash, match):
    api, job, cycle, settings = (before[key] for key in ('api_requests', 'robot_jobs', 'robot_cycles', 'robot_settings'))
    _require(all(value is not None for value in (api, job, cycle, settings))
        and before['research_browser_responses'] is None and before['research_browser_requests'] is not None
        and before['research_browser_requests']['request_sha256'] == request_hash
        and api['operation'] == operation and api['body_hash'] == request_hash
        and type(api['attempts']) is int and api['attempts'] == 1
        and api['idempotency'] is None and api['output'] is None
        and (api['state'], api['failure_code']) in (('PENDING', None), ('NEEDS_REVIEW', UNKNOWN_REASON))
        and job['operation'] == operation and job['cycle'] == cycle['id']
        and job['kind'] == 'SCREENING' and job['symbol'] is None and job['risk_target'] is None
        and job['state'] in ('PENDING', 'NEEDS_REVIEW') and cycle['state'] in ('ACTIVE', 'NEEDS_REVIEW')
        and cycle['id'] == operation.rsplit(':screening:', 1)[0]
        and cycle['day'] == match[1] and cycle['entry_epoch'] == int(match[2])
        and settings['enabled'] == 1)
    data = json.loads(cycle['data'])
    _require(type(data) is dict and data.get('queue') == [] and type(data.get('screen')) is int
        and data['screen'] == int(match[3]) - 1 and type(data.get('target')) is int
        and int(match[4]) <= data['target'] <= 2 and type(data.get('replacements')) is int
        and data['replacements'] >= 0 and type(data.get('seen')) is list and type(data.get('round_symbols')) is list
        and all(type(symbol) is str and re.fullmatch('[A-Z0-9]{2,18}USDT', symbol)
            for symbol in data['seen'] + data['round_symbols']))
    return data


def _earlier_accepted_screening_intent(db, intent_id, operation, cycle_id, accepted_before):
    """Distinguish an existing accepted entry from descendants of this screening."""
    from .order_gateway import build_intent
    from .research_provider import BROWSER_SOURCE, source_evidence
    from .robot_store import RobotStore

    order = _row(db, 'order_intents', 'id', intent_id)
    candidate = _row(db, 'robot_candidates', 'id', intent_id)
    _require(order is not None and candidate is not None and intent_id != operation
        and order['candidate_id'] == intent_id and order['state'] == 'ENTRY_PENDING'
        and candidate['cycle'] == cycle_id and candidate['status'] == 'ENTRY_PENDING'
        and order['symbol'] == candidate['symbol']
        and intent_id == cycle_id + ':analysis-v9:' + order['symbol'])
    analysis = db.execute('''SELECT a.created FROM robot_jobs j JOIN api_requests a ON a.operation=j.operation
        WHERE j.operation=? AND j.cycle=? AND j.kind='ANALYSIS' AND j.state='COMPLETE'
        AND j.symbol=? AND j.rowid < (SELECT rowid FROM robot_jobs WHERE operation=?)
        AND a.state='COMPLETE' AND a.output IS NOT NULL''',
        (intent_id, cycle_id, order['symbol'], operation)).fetchone()
    _require(analysis is not None and _finite(analysis['created']) and _finite(accepted_before))
    try:
        intent = json.loads(order['payload'])
        result = json.loads(order['result'])
        created, accepted, observed = (datetime.fromisoformat(value) for value in
            (order['created'], result['accepted_at'], result['observed_at']))
        _require(all(stamp.tzinfo is not None for stamp in (created, accepted, observed))
            and analysis['created'] <= created.timestamp() <= accepted.timestamp() < accepted_before
            and accepted <= observed
            and result['source'] == 'BINANCE_FUTURES' and result['state'] == 'ENTRY_PENDING'
            and result['symbol'] == intent['symbol'] == order['symbol']
            and result['client_order_id'] == intent['client_order_id']
            and type(result['order_id']) is str and re.fullmatch(r'[1-9][0-9]{0,29}', result['order_id'])
            and type(result['filled_quantity']) is str and re.fullmatch(r'0(?:\.0+)?', result['filled_quantity'])
            and source_evidence(db, intent_id).get('source_type') == BROWSER_SOURCE)
        expected = build_intent(RobotStore(db, initialize=False).verified_plan(candidate), intent_id)
        _require(intent == expected)
    except (AttributeError, KeyError, OverflowError, OSError, TypeError, ValueError):
        _require(False)


def _screening_no_descendants(db, operation, cycle_id, seen, *, earlier_accepted_before=None):
    # The request has no output and its cycle has not advanced. Any later
    # job, unaccounted candidate, or unresolved linked intent defeats that
    # proof. Older completed records and every order row stay untouched.
    _require(not db.execute('SELECT 1 FROM robot_jobs WHERE cycle=? AND rowid > '
        '(SELECT rowid FROM robot_jobs WHERE operation=?) LIMIT 1', (cycle_id, operation)).fetchone())
    candidates = db.execute('SELECT id,symbol FROM robot_candidates WHERE cycle=? OR id=?', (cycle_id, operation))
    _require(all(row['id'] == cycle_id + ':analysis-v9:' + row['symbol'] and row['symbol'] in seen
        for row in candidates))
    blocked = db.execute('''SELECT i.id FROM order_intents i
        LEFT JOIN robot_candidates c ON c.id=i.candidate_id
        WHERE i.id=? OR i.candidate_id=? OR ((c.cycle=? OR instr(i.candidate_id,? || ':')=1)
            AND (c.id IS NULL OR i.state NOT IN ('CLOSED','REJECTED','POSITION_PROTECTED')))''',
        (operation, operation, cycle_id, cycle_id))
    for row in blocked:
        _require(earlier_accepted_before is not None)
        _earlier_accepted_screening_intent(db, row['id'], operation, cycle_id, earlier_accepted_before)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='screening_interpretations'").fetchone():
        _require(not db.execute('SELECT 1 FROM screening_interpretations WHERE operation=? LIMIT 1',
            (operation,)).fetchone())


def _no_progress_screening_backoff(db, operation, *, kind, terminal):
    """Consecutive no-progress screenings share a bounded cooldown across WIB days."""
    previous = db.execute('''SELECT r.* FROM robot_jobs j
        LEFT JOIN screening_response_recoveries r ON r.operation=j.operation
        WHERE j.kind='SCREENING' AND j.rowid < (SELECT rowid FROM robot_jobs WHERE operation=?)
        ORDER BY j.rowid DESC LIMIT ?''', (operation, len(PROVIDER_ERROR_BACKOFF) - 1))
    streak = 1
    for journal in previous:
        if (journal['phase'] != 'NOEXEC' or journal['proof_sha256'] != _sha(journal['proof'])
                or json.loads(journal['proof']).get('retirement', {}).get('kind') != kind):
            break
        previous_api = _row(db, 'api_requests', 'operation', journal['operation'])
        _require(previous_api is not None and previous_api['state'] == terminal
            and previous_api['body_hash'] == journal['request_sha256'] and previous_api['output'] is None)
        streak += 1
    return PROVIDER_ERROR_BACKOFF[streak - 1]


def _noexec_cycle_disposition(before, index, count, current_day, *, unbound=False):
    data = _provider_error_cycle_data(before, index=index, count=count)
    if before['robot_cycles']['day'] == current_day and not unbound:
        return 'ACTIVE', data
    data.pop('replacement_due', None)
    return 'COMPLETE', data


def _unknown_retry_not_before(db, operation, current, created_day, *, unbound):
    retry = current + _no_progress_screening_backoff(db, operation, kind=UNKNOWN_NOEXEC, terminal=UNKNOWN_TERMINAL)
    wib = datetime.fromtimestamp(current, ZoneInfo('Asia/Jakarta'))
    if unbound and wib.date().isoformat() == created_day:
        rollover = wib.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        retry = max(retry, rollover.timestamp())
    return retry


def _sealed_unknown_screening(db, journal, body, request_hash, match):
    before = json.loads(journal['preimage']); envelope = json.loads(journal['proof'])
    operation = journal['operation']; retirement = envelope['retirement']
    unbound = envelope['observation']['screening_history_search']['outcome'] == 'UNBOUND_INITIAL_EXHAUSTED'
    _require(journal['phase'] == 'NOEXEC' and journal['request_sha256'] == request_hash
        and journal['proof_sha256'] == _sha(journal['proof']) and journal['created'] == journal['updated']
        and set(retirement) == {'kind', 'delivery_outcome', 'canonical_result', 'preimage_sha256', 'retry_not_before'}
        and retirement['kind'] == UNKNOWN_NOEXEC and retirement['delivery_outcome'] == 'UNKNOWN'
        and retirement['canonical_result'] is False and retirement['preimage_sha256'] == _sha(journal['preimage'])
        and retirement['retry_not_before'] == _unknown_retry_not_before(db, operation, journal['created'], match[1], unbound=unbound))
    _unknown_screening_preimage(before, operation, request_hash, match)
    api = before['api_requests']; job = before['robot_jobs']; cycle = before['robot_cycles']
    _absent_screening_history(envelope, {**body, 'request_sha256': request_hash}, api['created'],
        now=journal['created'], retained=True, db=db)
    current_cycle = _row(db, 'robot_cycles', 'id', cycle['id'])
    _require(current_cycle is not None and all(current_cycle[key] == cycle[key] for key in ('id', 'day', 'entry_epoch'))
        and _row(db, 'api_requests', 'operation', operation) == {**api, 'state': UNKNOWN_TERMINAL, 'failure_code': UNKNOWN_REASON}
        and _row(db, 'robot_jobs', 'operation', operation) == {**job, 'state': 'REQUEST_REJECTED'}
        and _row(db, 'research_browser_requests', 'operation', operation) == before['research_browser_requests']
        and _row(db, 'research_browser_responses', 'operation', operation) is None)
    return before, retirement


def _retire_unknown_screening(provider, envelope, payload, before, match, *, current, permitted):
    db = provider.db; operation = payload['operation']; request_hash = payload['request_sha256']
    cycle = before['robot_cycles']; api = before['api_requests']; job = before['robot_jobs']
    data = _unknown_screening_preimage(before, operation, request_hash, match)
    proof = _absent_screening_history(envelope, payload, api['created'], now=current, db=db)
    outcome = proof['screening_history_search']['outcome']
    unbound = outcome == 'UNBOUND_INITIAL_EXHAUSTED'
    current_day = datetime.fromtimestamp(current, ZoneInfo('Asia/Jakarta')).date().isoformat()
    _require(cycle['day'] <= current_day)
    cycle_state, replacement = _noexec_cycle_disposition(before, int(match[3]), int(match[4]), current_day, unbound=unbound)
    db.execute('BEGIN IMMEDIATE')
    try:
        _require(permitted() is True and _snapshot(db, operation, cycle['id']) == before, 'RESEARCH_PAUSED')
        _completed_stale_recovery_schema(db)
        _require(_row(db, 'screening_response_recoveries', 'operation', operation) is None)
        _screening_no_descendants(db, operation, cycle['id'], data['seen'],
            earlier_accepted_before=api['created'] if outcome == TERMINAL_ANCESTOR_ABSENT else None)
        preimage = _wire(before)
        sealed = {**envelope, 'retirement': dict(kind=UNKNOWN_NOEXEC, delivery_outcome='UNKNOWN',
            canonical_result=False, preimage_sha256=_sha(preimage),
            retry_not_before=_unknown_retry_not_before(db, operation, current, cycle['day'], unbound=unbound))}
        raw = _wire(sealed)
        db.execute('INSERT INTO screening_response_recoveries VALUES(?,?,?,?,?,?,?,?)',
            (operation, request_hash, _sha(raw), raw, preimage, 'NOEXEC', current, current))
        _require(db.execute('UPDATE api_requests SET state=?,failure_code=? '
            'WHERE operation=? AND state=? AND body_hash=? AND attempts=1 AND output IS NULL',
            (UNKNOWN_TERMINAL, UNKNOWN_REASON, operation, api['state'], request_hash)).rowcount == 1)
        _require(db.execute("UPDATE robot_jobs SET state='REQUEST_REJECTED' WHERE operation=? AND state=?",
            (operation, job['state'])).rowcount == 1)
        _require(db.execute('UPDATE robot_cycles SET state=?,data=? WHERE id=? AND state=? AND data=?',
            (cycle_state, json.dumps(replacement), cycle['id'], cycle['state'], cycle['data'])).rowcount == 1)
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK')
        raise
    return 'NOEXEC'


def _preclassified_provider_error(api, job, cycle):
    """Read compatibility for an operator-classified, still unsealed failure."""
    return (type(api) is dict and type(job) is dict and type(cycle) is dict
        and api.get('state') == PROVIDER_ERROR_TERMINAL and api.get('failure_code') == PROVIDER_ERROR_REASON
        and job.get('state') == 'REQUEST_REJECTED' and cycle.get('state') == 'NEEDS_REVIEW')


def _sealed_provider_error_core(db, journal, body, request_hash):
    """Read a terminal error seal without replaying any provider or DB writes."""
    before = json.loads(journal['preimage']); envelope = json.loads(journal['proof'])
    api, job, cycle = (before[key] for key in ('api_requests', 'robot_jobs', 'robot_cycles'))
    operation = journal['operation']; payload = {**body, 'request_sha256': request_hash}
    retirement = envelope.get('retirement', {})
    _require(journal['phase'] == 'NOEXEC' and journal['request_sha256'] == request_hash
        and journal['proof_sha256'] == _sha(journal['proof'])
        and journal['created'] == journal['updated']
        and type(retirement) is dict and set(retirement) == {'kind', 'canonical_result', 'disposition',
            'preimage_sha256', 'max_age', 'failure_streak', 'retry_delay_seconds', 'retry_not_before'}
        and retirement['kind'] == PROVIDER_ERROR_NOEXEC and retirement['canonical_result'] is False
        and retirement['disposition'] == 'TERMINAL_PROVIDER_UI_ERROR'
        and retirement['preimage_sha256'] == _sha(journal['preimage'])
        and type(retirement['failure_streak']) is int
        and 1 <= retirement['failure_streak'] <= len(PROVIDER_ERROR_BACKOFF)
        and type(retirement['retry_delay_seconds']) is int
        and retirement['retry_delay_seconds'] == PROVIDER_ERROR_BACKOFF[retirement['failure_streak'] - 1]
        and _finite(journal['created']) and journal['created'] > 0
        and _finite(retirement['retry_not_before'])
        and retirement['retry_not_before'] == journal['created'] + retirement['retry_delay_seconds'])
    _terminal_provider_error_shape(envelope, payload, api['created'], max_age=retirement['max_age'],
        now=journal['created'], retained=True)
    classified = _preclassified_provider_error(api, job, cycle)
    _require((classified or api['state'] in ('PENDING', 'NEEDS_REVIEW')) and api['attempts'] == 1
        and api['idempotency'] is None and api['output'] is None
        and api['body_hash'] == request_hash and before['research_browser_responses'] is None
        and (classified or api['failure_code'] in (None, 'NEUROBRO_BROWSER_OUTCOME_UNKNOWN', 'LOCAL_PROCESSING_FAILED'))
        and job['operation'] == operation and job['cycle'] == cycle['id']
        and job['kind'] == 'SCREENING' and job['symbol'] is None and job['risk_target'] is None
        and (classified or job['state'] in ('PENDING', 'NEEDS_REVIEW'))
        and cycle['state'] in ('ACTIVE', 'NEEDS_REVIEW')
        and before['research_browser_requests']['request_sha256'] == request_hash
        and _row(db, 'api_requests', 'operation', operation) == {**api,
            'state': PROVIDER_ERROR_TERMINAL, 'failure_code': PROVIDER_ERROR_REASON}
        and _row(db, 'robot_jobs', 'operation', operation) == {**job, 'state': 'REQUEST_REJECTED'}
        and _row(db, 'research_browser_requests', 'operation', operation) == before['research_browser_requests']
        and _row(db, 'research_browser_responses', 'operation', operation) is None
        and _row(db, 'robot_candidates', 'id', operation) is None
        and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
    current_cycle = _row(db, 'robot_cycles', 'id', cycle['id'])
    _require(current_cycle is not None
        and all(current_cycle[key] == cycle[key] for key in ('id', 'day', 'entry_epoch')))
    match = re.fullmatch(r'(\d{4}-\d{2}-\d{2}):robot-v9:(0|[1-9]\d*):screening:(0|[1-9]\d*):([12])', operation)
    data = json.loads(cycle['data'])
    _require(match is not None and cycle['id'] == operation.rsplit(':screening:', 1)[0]
        and cycle['day'] == match[1] and cycle['entry_epoch'] == int(match[2])
        and type(data) is dict and data.get('queue') == []
        and type(data.get('screen')) is int and data['screen'] == int(match[3]) - 1
        and type(data.get('replacements')) is int and data['replacements'] >= 0
        and type(data.get('seen')) is list and type(data.get('round_symbols')) is list
        and (not int(match[3]) or _exposure_only_screening(body['context'])
             or set(data['seen']) <= set(body['context']['excluded_symbols'])))
    return before, envelope


def _provider_error_backoff(db, operation, cycle_id):
    """Bound retry rate after consecutive, source-sealed site failures only.

    Row order is the native claim order, independent of wall-clock adjustments.
    An intervening successful/other research job ends the outage streak. The
    bounded lookback never caps productive discussions or coin replacements.
    """
    previous = list(db.execute('''SELECT j.operation FROM robot_jobs j
        WHERE j.cycle=? AND j.rowid < (SELECT rowid FROM robot_jobs WHERE operation=?)
        ORDER BY j.rowid DESC LIMIT ?''', (cycle_id, operation, len(PROVIDER_ERROR_BACKOFF) - 1)))
    streak = 1
    for row in previous:
        journal = _row(db, 'screening_response_recoveries', 'operation', row['operation'])
        if journal is None or journal['phase'] != 'NOEXEC':
            break
        envelope = json.loads(journal['proof'])
        if envelope.get('retirement', {}).get('kind') != PROVIDER_ERROR_NOEXEC:
            break
        body, request_hash, _ = stored_screening_request(db, row['operation'])
        _sealed_provider_error_core(db, journal, body, request_hash)
        streak += 1
    return streak, PROVIDER_ERROR_BACKOFF[streak - 1]


def _sealed_provider_error(db, journal, body, request_hash):
    before, envelope = _sealed_provider_error_core(db, journal, body, request_hash)
    streak, delay = _provider_error_backoff(db, journal['operation'], before['robot_cycles']['id'])
    _require(envelope['retirement']['failure_streak'] == streak
        and envelope['retirement']['retry_delay_seconds'] == delay)
    return before, envelope


def _retire_provider_error(provider, envelope, payload, before, *, index, count, current,
        max_age, permitted):
    """Close only non-executable research; preserve the actual posted request."""
    db = provider.db; operation = payload['operation']
    api, job, cycle = (before[key] for key in ('api_requests', 'robot_jobs', 'robot_cycles'))
    _terminal_provider_error_shape(envelope, payload, api['created'], max_age=max_age, now=current)
    _require(before['research_browser_responses'] is None and api['output'] is None
        and _row(db, 'robot_candidates', 'id', operation) is None
        and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
    streak, delay = _provider_error_backoff(db, operation, cycle['id'])
    sealed = copy.deepcopy(envelope)
    sealed['retirement'] = dict(kind=PROVIDER_ERROR_NOEXEC, canonical_result=False,
        disposition='TERMINAL_PROVIDER_UI_ERROR', preimage_sha256=_sha(_wire(before)), max_age=max_age,
        failure_streak=streak, retry_delay_seconds=delay, retry_not_before=current + delay)
    raw = _wire(sealed); data = _provider_error_cycle_data(before, index=index, count=count)
    db.execute('BEGIN IMMEDIATE')
    try:
        _require(permitted() is True and _snapshot(db, operation, cycle['id']) == before, 'RESEARCH_PAUSED')
        _require(_row(db, 'robot_candidates', 'id', operation) is None
            and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone()
            and _row(db, 'screening_response_recoveries', 'operation', operation) is None)
        db.execute('INSERT INTO screening_response_recoveries VALUES(?,?,?,?,?,?,?,?)',
            (operation, payload['request_sha256'], _sha(raw), raw, _wire(before), 'NOEXEC', current, current))
        _require(db.execute('UPDATE api_requests SET state=?,failure_code=? '
            'WHERE operation=? AND state=? AND body_hash=? AND attempts=1 AND output IS NULL',
            (PROVIDER_ERROR_TERMINAL, PROVIDER_ERROR_REASON, operation, api['state'],
                payload['request_sha256'])).rowcount == 1)
        _require(db.execute("UPDATE robot_jobs SET state='REQUEST_REJECTED' WHERE operation=? AND state=?",
            (operation, job['state'])).rowcount == 1)
        _require(db.execute("UPDATE robot_cycles SET state='ACTIVE',data=? WHERE id=? AND state=? AND data=?",
            (json.dumps(data), cycle['id'], cycle['state'], cycle['data'])).rowcount == 1)
        db.execute('COMMIT')
    except BaseException:
        if db.in_transaction:
            db.execute('ROLLBACK')
        raise
    return 'NOEXEC'


def _screening_end_custody(proof, payload, created):
    """Verify the native failure receipt before assigning a disposition."""
    entry = proof.get('screening_ended_return')
    _require(type(entry) is dict and set(entry) == {'kind', 'name', 'sha256', 'bytes',
        'producer_source_sha256', 'hook_source_sha256', 'value'}
        and entry['kind'] == ENDED_RETURN_KIND
        and entry['name'] == 'native-return-failure-' + payload['request_sha256'] + '.json'
        and type(entry['producer_source_sha256']) is str and type(entry['hook_source_sha256']) is str
        and (entry['producer_source_sha256'], entry['hook_source_sha256']) in ENDED_RETURN_SOURCES)
    value = entry['value']; raw = _wire(value, ascii=True)
    _require(entry['sha256'] == _sha(raw) and type(entry['bytes']) is int
        and entry['bytes'] == len(raw.encode()) and 0 < entry['bytes'] <= 65536
        and type(value) is dict and set(value) in (
            {'schema_version', 'operation', 'request_sha256', 'phase', 'accepted_reply_sha256',
                'followup_intent_sha256', 'clock', 'deadline', 'at', 'chain'},
            {'schema_version', 'operation', 'request_sha256', 'phase', 'accepted_reply_sha256',
                'followup_intent_sha256', 'clock', 'deadline', 'at', 'chain', 'gate_failure'})
        and type(value['schema_version']) is int and value['schema_version'] == 1
        and value['operation'] == payload['operation'] and value['request_sha256'] == payload['request_sha256']
        and value['accepted_reply_sha256'] is None and value['followup_intent_sha256'] == []
        and value['phase'] in ('INITIAL', 'FOLLOWUP_SENT')
        and all(_finite(value[key]) for key in ('clock', 'deadline', 'at'))
        and 0 < value['clock'] < value['deadline']
        and created <= value['at'] <= proof['observed_at'])
    return entry


def _ended_screening_return(proof, payload, created, *, max_age, archived_price_refusal=False, excluded_symbols=None):
    """Prove an actual native interpretation ended before another WEB Send.

    This never resolves a model RPC. In particular its original UNKNOWN row is
    left untouched. The pinned native hook changes phase before a followup
    click, so these retained failures prove the current received turn cannot
    have caused another uncertain Send. A CLARIFY alone is not this evidence.
    """
    entry = _screening_end_custody(proof, payload, created)
    value = entry['value']
    rows = proof['rows']
    _require((value['phase'] == 'INITIAL') is (len(rows) == 2))
    chain = value['chain']
    _require(type(chain) is list)
    if len(chain) == 4 and excluded_symbols is None:
        _validate_ended_human_gate_timeout(proof, entry)
        return value
    _require(len(chain) == 2)
    def frames(error):
        _require(type(error) is dict and set(error) == {'class', 'reason', 'frames',
            'message_sha256', 'message_characters'} and type(error['frames']) is list
            and 1 <= len(error['frames']) <= 24
            and type(error['message_sha256']) is str and re.fullmatch('[a-f0-9]{64}', error['message_sha256'])
            and type(error['message_characters']) is int and 0 <= error['message_characters'] <= 65536)
        result = []
        for frame in error['frames']:
            _require(type(frame) is dict and set(frame) == {'file', 'function', 'line'}
                and type(frame['file']) is str and frame['file'].startswith('/app/')
                and type(frame['function']) is str and re.fullmatch('[A-Za-z_][A-Za-z0-9_]*', frame['function'])
                and type(frame['line']) is int and frame['line'] > 0)
            expected = {'native_browser_hook.py': '/app/agent/native_browser_hook.py',
                'dialogue_client.py': '/app/agent/dialogue_client.py', 'dom.py': '/app/browser_runtime/dom.py',
                'neurobro_reply.py': '/app/agent/neurobro_reply.py'}
            basename = frame['file'].rsplit('/', 1)[-1]
            _require(basename in expected and frame['file'] == expected[basename])
            result.append((frame['file'].rsplit('/', 1)[-1], frame['function']))
        return result
    outer, inner = frames(chain[0]), frames(chain[1])
    _require(chain[0]['class'] == 'OutcomeUnknown' and chain[0]['reason'] is None
        and outer == [('native_browser_hook.py', '_ask'), ('dom.py', 'ask')])
    prefix = [('dom.py', 'ask'), ('native_browser_hook.py', 'delegated_answer'),
        ('native_browser_hook.py', 'review')]
    if excluded_symbols is not None:
        # The native repeat-question guard fires before another WEB Send. The
        # authored final and all exact Mini reviews remain in the NOEXEC seal.
        reason = 'NEUROBRO_CLARIFICATION_NO_PROGRESS'
        _require(entry['hook_source_sha256'] == SCREENING_FOLLOWUP_ENDED_RETURN_HOOK
            and value['phase'] == 'FOLLOWUP_SENT' and 'gate_failure' not in value
            and chain[1]['class'] == 'ReplyIncomplete' and chain[1]['reason'] == reason
            and chain[1]['message_sha256'] == _sha(reason) and chain[1]['message_characters'] == len(reason)
            and inner == prefix and len(proof['review_receipts']) == len(rows) // 2)
        count = payload['context']['requested_count']
        previous_review_at = created
        for end in range(2, len(rows) + 1, 2):
            final = end == len(rows)
            matched = _screening_review(proof, payload, rows[:end], with_request=True, prior=not final)
            _require(matched is not None)
            request, review = matched
            receipts = [item['value'] for item in proof['review_receipts']
                if item['value'].get('request_id') == request['request_id']]
            _require(len(receipts) == 1)
            receipt = receipts[0]
            _require(receipt['model_operation']['operation_id'] == 'delegated-model:' + request['request_id']
                and previous_review_at <= receipt['model_operation']['updated_at'] <= receipt['observed_at'] <= value['at'])
            previous_review_at = receipt['observed_at']
            if final:
                decision = review['decision']
                _require(decision['action'] == 'SCREENING' and set(decision['symbols']) == set(excluded_symbols)
                    and len(decision['symbols']) == count and any(_matches_rendered_screening_followup(
                        payload, rows, row['text'], count, matched) for row in rows[2::2]))
            else:
                _require(_matches_rendered_screening_followup(payload, rows[:end], rows[end]['text'], count, matched))
        return value
    technical = chain[1]['class'] == 'ReplyIncomplete'
    if technical:
        reason = 'NEUROBRO_INPUT_UNREADABLE'
        _require(entry['hook_source_sha256'] in (SCREENING_ATTEMPT_HOOK, *ANALYSIS_ENDED_RETURN_HOOKS)
            and value['phase'] == 'INITIAL'
            and chain[1]['reason'] == reason and chain[1]['message_sha256'] == _sha(reason)
            and chain[1]['message_characters'] == len(reason) and 'gate_failure' not in value
            and inner == prefix + [('neurobro_reply.py', name)
                for name in ('screening_interpretation', '_screening_json_choices', '_public_json_tail', '_explanation_scope')])
    elif chain[1]['class'] == 'DialogueError':
        _require(chain[1]['reason'] in ('DIALOGUE_MODEL_UNAVAILABLE', SCREENING_DATA_REFUSAL)
            and 'gate_failure' not in value
            and inner == prefix + [('dialogue_client.py', 'request'), ('dialogue_client.py', '_request')])
        if chain[1]['reason'] == SCREENING_DATA_REFUSAL:
            _require(value['phase'] == 'INITIAL'
                and proof.get('room_initial_state') == 'BOUND'
                and proof['room_witness'].get('journal_url_matches') is True
                and not proof['review_receipts']
                and chain[1]['message_sha256'] == _sha(SCREENING_DATA_REFUSAL)
                and chain[1]['message_characters'] == len(SCREENING_DATA_REFUSAL))
            if archived_price_refusal:
                _require(entry['hook_source_sha256'] in ANALYSIS_ENDED_RETURN_HOOKS
                    and len(rows) == 2)
            else:
                from agent.neurobro_reply import ReplyIncomplete, _json_tail, _TECHNICAL
                try:
                    summary = _json_tail(rows[-1]['text'], preserve_keys=True)
                except ReplyIncomplete:
                    raise Review('SCREENING_RESPONSE_RECOVERY_UNVERIFIED') from None
                _require(summary is not None and summary[0] == {'SYMBOLS': []}
                    and _TECHNICAL.search(summary[1]) is not None)
    else:
        gate = value.get('gate_failure')
        _require(chain[1]['class'] == 'OutcomeUnknown' and chain[1]['reason'] is None
            and type(gate) is dict and set(gate) == {'reason', 'clock', 'deadline', 'phase',
                'check_material', 'site_status', 'dispatch', 'initial_url_sha256', 'current_url_sha256'}
            and gate['phase'] == value['phase']
            and gate['check_material'] is False and gate['deadline'] == value['deadline']
            and _finite(gate['clock']) and 0 < gate['clock'] <= value['clock']
            and gate['current_url_sha256'] is None)
        gate_frames = [('native_browser_hook.py', name) for name in ('gate', 'failed', 'unknown')]
        if gate['reason'] == 'SITE_STATUS':
            # This native gate precedes review. The later passive capture proves
            # receipt of the original reply, but it grants no selection authority.
            _require(entry['hook_source_sha256'] in ANALYSIS_ENDED_RETURN_HOOKS
                and value['phase'] == 'INITIAL' and gate['site_status'] == 'UNAVAILABLE'
                and gate['dispatch'] is None and gate['initial_url_sha256'] is None
                and inner == prefix[:2] + gate_frames
                and proof.get('room_initial_state') == 'BOUND'
                and proof['room_witness'].get('journal_url_matches') is True)
        else:
            _require(gate['reason'] == 'DISPATCH_NOT_PERMITTED'
                and gate['site_status'] == 'CONNECTED' and gate['dispatch'] is False
                and gate['initial_url_sha256'] == _sha(proof['page_url'])
                and inner == prefix + gate_frames)
    # Every native clarification is durably recorded before its Send. The
    # passive producer reads the complete matching review inventory (or fails),
    # so an additional authorizing review would make another Send uncertain.
    _require(len(proof['review_receipts']) == len(rows) // 2 - 1 + int(technical))
    review_proof = _ended_screening_review_identity(proof, payload, created, max_age=max_age)
    review_rows = review_proof['rows']
    if technical:
        _require(proof.get('room_initial_state') == 'BOUND'
            and proof['room_witness'].get('journal_url_matches') is True)
        final = _screening_review(review_proof, payload, review_rows, with_request=True)
        _require(final is not None)
        request, result = final
        receipt = proof['review_receipts'][0]; review = receipt['value']; done = review['model_operation']
        _require(receipt['name'] == 'screening-review-' + _digest({key: payload[key]
            for key in ('operation', 'request_sha256')}) + '-' + request['request_id'] + '.json'
            and done['operation_id'] == 'delegated-model:' + request['request_id']
            and created <= done['updated_at'] <= review['observed_at'] <= value['at']
            and result['decision']['action'] == 'SCREENING' and result['needs_followup'] is False
            and type(request.get('conversation_context')) is dict)
        # Replay only the local verifier with the retained source, never Mini.
        # This exact exception precedes native acceptance and any followup Send.
        from agent.neurobro_reply import screening_interpretation, ReplyIncomplete
        try:
            screening_interpretation(rows[-1]['text'], payload, request, result,
                request['conversation_context']['turns'])
        except ReplyIncomplete as error:
            _require(str(error) == reason)
        else:
            _require(False)
        return value
    for index in range(2, len(rows), 2):
        prefix = review_rows[:index]
        matched = _screening_review(review_proof, payload, prefix, with_request=True)
        _require(matched is not None)
        _, review = matched
        prior = [entry['value'] for entry in proof['review_receipts']
            if entry['value'].get('request_id') == review['request_id']]
        question = rows[index]['text']
        _require(review['needs_followup'] is True and review['decision']['action'] == 'CLARIFY'
            and (question.strip() == review['decision']['question'].strip()
                or _matches_rendered_screening_followup(payload, prefix, question, int(payload['operation'][-1]), matched))
            and len(prior) == 1 and created <= prior[0]['observed_at'] <= value['at'])
    return value


def _validate_ended_human_gate_timeout(proof, entry):
    """Recognize the native post-Send status read that ended before review."""
    ended = entry['value']
    _require(entry['hook_source_sha256'] in (ANALYSIS_HOLD_ENDED_RETURN_HOOK, SCREENING_SCOPE_ENDED_RETURN_HOOK,
        SCREENING_FOLLOWUP_ENDED_RETURN_HOOK)
        and ended['phase'] == 'INITIAL' and 'gate_failure' not in ended
        and proof.get('room_initial_state') == 'BOUND'
        and proof['room_witness'].get('journal_url_matches') is True
        and proof.get('screening_review_identity') is None and proof['review_receipts'] == [])
    chain = ended['chain']
    fields = {'class', 'reason', 'frames', 'message_sha256', 'message_characters'}
    for item, kind, reason in zip(chain,
            ('OutcomeUnknown', 'HumanGateObservationUnavailable', 'TimeoutError', 'TimeoutError'),
            (None, HUMAN_GATE_READ_TIMEOUT, None, None)):
        expected_fields = fields | {'ui_observation'} if reason == HUMAN_GATE_READ_TIMEOUT else fields
        _require(type(item) is dict and set(item) == expected_fields and item['class'] == kind and item['reason'] == reason
            and type(item['message_sha256']) is str and re.fullmatch('[a-f0-9]{64}', item['message_sha256'])
            and type(item['message_characters']) is int and 0 <= item['message_characters'] <= 65536
            and type(item['frames']) is list and 1 <= len(item['frames']) <= 24
            and all(type(frame) is dict and set(frame) == {'file', 'function', 'line'}
                and type(frame['file']) is str and type(frame['function']) is str
                and type(frame['line']) is int and frame['line'] > 0 for frame in item['frames']))
    def calls(item):
        return [(frame['file'], frame['function']) for frame in item['frames']]
    status_failure = chain[1]
    ui = status_failure['ui_observation']
    _require(type(ui) is dict and set(ui) == {'reason', 'attempts', 'elapsed_ms', 'errors'}
        and ui['reason'] == HUMAN_GATE_READ_TIMEOUT and type(ui['attempts']) is int and ui['attempts'] == 3
        and type(ui['elapsed_ms']) is int and 0 <= ui['elapsed_ms'] <= 10000
        and type(ui['errors']) is list and len(ui['errors']) == ui['attempts'])
    for error in ui['errors']:
        _require(type(error) is dict and set(error) == {'reason', 'retryable', 'exception_class',
            'message_sha256', 'message_characters'} and error['retryable'] is True
            and error['reason'] in (HUMAN_GATE_READ_TIMEOUT, 'HUMAN_GATE_UI_OBSERVATION_UNVERIFIED',
                                    'HUMAN_GATE_UI_CONTEXT_UNAVAILABLE')
            and type(error['exception_class']) is str and re.fullmatch('[A-Za-z_][A-Za-z0-9_]{0,99}', error['exception_class'])
            and type(error['message_sha256']) is str and re.fullmatch('[a-f0-9]{64}', error['message_sha256'])
            and type(error['message_characters']) is int and 0 <= error['message_characters'] <= 65536)
    _require(ui['errors'][-1] == dict(reason=HUMAN_GATE_READ_TIMEOUT, retryable=True,
        exception_class=chain[2]['class'], message_sha256=chain[2]['message_sha256'],
        message_characters=chain[2]['message_characters']))
    _require(status_failure['message_sha256'] == _sha(HUMAN_GATE_READ_TIMEOUT)
        and status_failure['message_characters'] == len(HUMAN_GATE_READ_TIMEOUT)
        and calls(chain[0]) == [('/app/agent/native_browser_hook.py', '_ask'),
            ('/app/browser_runtime/dom.py', 'ask')]
        and calls(status_failure) == [('/app/browser_runtime/dom.py', 'ask'),
            ('/app/browser_runtime/dom.py', 'status'),
            ('/app/agent/native_human_gate_status.py', 'visible_human_gate'),
            ('/app/agent/native_human_gate_status.py', 'unavailable')]
        and [frame['line'] for frame in status_failure['frames']] == [513, 232, 188, 159])
    # The archived synchronous call retains the app and SDK entry frames as
    # well as the Playwright internals in the locator timeout.
    locator = calls(chain[2])
    _require(locator[:1] == [('/app/agent/native_human_gate_status.py', 'visible_human_gate')]
        and chain[2]['frames'][0]['line'] == 178)
    playwright = r'/usr/(?:local/)?lib/python3\.\d+/(?:site|dist)-packages/playwright/'
    for frames, expected in ((locator[1:], (('sync_api/_generated.py', 'evaluate'),
            ('_impl/_sync_base.py', '_sync'), ('_impl/_locator.py', 'evaluate'),
            ('_impl/_locator.py', '_with_element'), ('_impl/_locator.py', 'element_handle'),
            ('_impl/_frame.py', 'wait_for_selector'), ('_impl/_connection.py', 'send'),
            ('_impl/_connection.py', 'wrap_api_call'))),
            (calls(chain[3]), (('_impl/_connection.py', 'wrap_api_call'),
                               ('_impl/_connection.py', '_inner_send')))):
        _require(len(frames) == len(expected) and all(re.fullmatch(playwright + re.escape(module), file)
            and actual == function for (file, actual), (module, function) in zip(frames, expected)))


def _ended_screening_review_identity(proof, payload, created, *, max_age):
    """Use exact old native rows only as provenance for an existing review."""
    identity = proof.get('screening_review_identity')
    if identity is None:
        return proof
    _require(type(identity) is dict and set(identity) == {'kind', 'source_capture_name',
        'source_capture_sha256', 'source_capture_bytes', 'source_observation',
        'source_observation_sha256', 'source_observation_bytes', 'changed_assistant_rows', 'ended_return_sha256'}
        and identity['kind'] == 'NATIVE_SCREENING_RECEIVED_REVIEW_IDENTITIES_V1'
        and identity['ended_return_sha256'] == proof['screening_ended_return']['sha256'])
    source = identity['source_observation']
    key = _sha(_wire({name: payload[name] for name in ('operation', 'request_sha256')}))[:16]
    _require(identity['source_capture_name'] == 'received-analysis-observation-' + key + '-'
        + str(identity['source_capture_sha256']) + '.json'
        and type(source) is dict and source.get('screening_review_identity') is None)
    envelope = dict(kind=RECEIVED_KIND, operation=payload['operation'], request_sha256=payload['request_sha256'],
        operation_completed=False, observation=source, observation_sha256=identity['source_observation_sha256'],
        observation_bytes=identity['source_observation_bytes'], capture_name=identity['source_capture_name'],
        capture_sha256=identity['source_capture_sha256'], capture_bytes=identity['source_capture_bytes'])
    old = _received_screening_shape(envelope, payload, created, max_age=max_age,
        now=proof['observed_at'], retained=True)
    rows, previous = proof['rows'], old['rows']
    semantic = lambda row: {key: value for key, value in row.items() if key != 'id'}
    _require(len(rows) == len(previous) and all(semantic(left) == semantic(right)
        for left, right in zip(rows, previous))
        and proof['rendered_prompt_receipt'] == old['rendered_prompt_receipt']
        and proof['page_url'] == old['page_url']
        and proof['screening_ended_return']['value']['at'] <= old['observed_at']
        and all(proof['room'][key] == old['room'][key] for key in ('day', 'room_id', 'url'))
        and proof['review_receipts'] == old['review_receipts'])
    changed = [index for index, (current, original) in enumerate(zip(rows, previous)) if current != original]
    _require(changed and changed == identity['changed_assistant_rows']
        and all(index % 2 == 1 and rows[index]['complete'] is True and previous[index]['complete'] is True
            and type(rows[index]['id']) is str and type(previous[index]['id']) is str for index in changed))
    return old


def _archived_screening_price_refusal(envelope, proof, payload, created, *, max_age, now):
    """Bind the archived, authenticated room tail of an expired prior-day attempt."""
    ended = proof.get('screening_ended_return', {})
    value = ended.get('value', {}) if type(ended) is dict else {}
    chain = value.get('chain') if type(value) is dict else None
    if (envelope.get('retained_screening_end') is not True or type(chain) is not list
            or len(chain) != 2 or type(chain[1]) is not dict
            or chain[1].get('reason') != SCREENING_DATA_REFUSAL):
        return False
    wib = ZoneInfo('Asia/Jakarta')
    room = proof['room']; anchors = room.get('anchors'); rows = proof['rows']
    session = proof.get('session_observation')
    key = _digest({name: payload[name] for name in ('operation', 'request_sha256')})[:16]
    room_tail = [_digest({key: value for key, value in row.items() if key != 'attachments'}) for row in rows]
    _require(datetime.fromtimestamp(created, wib).date().isoformat() == room['day']
        and datetime.fromtimestamp(now, wib).date().isoformat() > room['day']
        and now - created > max_age and now - proof['finished_at'] > 120
        and type(session) is dict and session.get('reason') == 'CONNECTED'
        and proof.get('screening_review_identity') is None
        and len(rows) == 2 and type(anchors) is list and len(anchors) == proof['row_offset'] + 2
        and all(type(anchor) is str and re.fullmatch('[a-f0-9]{64}', anchor) for anchor in anchors)
        and anchors[-2:] == room_tail
        and envelope['capture_name'] == 'received-analysis-observation-' + key + '-'
            + envelope['capture_sha256'] + '.json')
    return True


def _validate_ended_screening(envelope, payload, created, *, max_age, now, retained=False):
    proof = _received_screening_shape(envelope, payload, created,
        max_age=max_age, now=now, retained=retained)
    archived_price_refusal = retained and _archived_screening_price_refusal(
        envelope, proof, payload, created, max_age=max_age, now=now)
    ended = _ended_screening_return(proof, payload, created, max_age=max_age,
        archived_price_refusal=archived_price_refusal)
    stale = (now - created > max_age or datetime.fromtimestamp(now, ZoneInfo('Asia/Jakarta')).date().isoformat()
        != proof['room']['day'])
    return proof, ended, stale, archived_price_refusal


def _ended_screening_disposition(proof, ended, *, archived_price_refusal):
    if archived_price_refusal:
        return 'REPLY_RECEIVED'
    from agent.neurobro_reply import _TECHNICAL, screening_input_unreadable

    site_unavailable = ended.get('gate_failure', {}).get('reason') == 'SITE_STATUS'
    text = proof['rows'][-1]['text']
    unreadable = (screening_input_unreadable(text) if ended['chain'][1]['reason'] == HUMAN_GATE_READ_TIMEOUT
        else _TECHNICAL.search(text) is not None)
    return ('TECHNICAL_REPLY_RECEIVED' if not site_unavailable and unreadable
        else 'REPLY_RECEIVED')


def _ended_screening_cycle_data(cycle, index, count, *, close_cycle):
    data = json.loads(cycle['data'])
    data['screen'] = index
    if index:
        data['replacements'] += 1
    if close_cycle:
        data.pop('replacement_due', None)
    else:
        data['replacement_due'] = count
    return data


def _ended_screening_retry_at(db, operation, current, ended, disposition, *, archived_price_refusal):
    reason = ended['chain'][1]['reason']
    if reason == SCREENING_DATA_REFUSAL and not archived_price_refusal:
        return _screening_data_retry_not_before(db, operation, current)
    if (reason == HUMAN_GATE_READ_TIMEOUT and disposition == 'TECHNICAL_REPLY_RECEIVED'
            and datetime.fromtimestamp(current, ZoneInfo('Asia/Jakarta')).date().isoformat() == operation[:10]):
        return _screening_data_retry_not_before(db, operation, current, failed_at=ended['at'])
    return None


def _retire_ended_screening(provider, envelope, payload, before, *, index, count, current,
        max_age, permitted, retained=False):
    """Atomically retain the received text without fabricating typed output."""
    db = provider.db; operation = payload['operation']; cycle = before['robot_cycles']
    api, job = before['api_requests'], before['robot_jobs']
    proof, ended, stale, archived_price_refusal = _validate_ended_screening(envelope, payload, api['created'],
        max_age=max_age, now=current, retained=retained)
    if retained and not archived_price_refusal:
        _require(current - proof['finished_at'] > 120 and ended['phase'] == 'INITIAL'
            and ended['chain'][1]['class'] == 'ReplyIncomplete'
            and ended['chain'][1]['reason'] == 'NEUROBRO_INPUT_UNREADABLE')
    _require(stale, 'SCREENING_ENDED_RESPONSE_AWAITING_EXPIRY')
    _require(before['research_browser_responses'] is None and api['output'] is None
        and api['state'] in ('PENDING', 'NEEDS_REVIEW')
        and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
    sealed = copy.deepcopy(envelope)
    sealed['retirement'] = dict(kind=ENDED_NOEXEC, canonical_result=False,
        disposition=_ended_screening_disposition(proof, ended, archived_price_refusal=archived_price_refusal),
        failure_sha256=proof['screening_ended_return']['sha256'], max_age=max_age,
        preimage_sha256=_sha(_wire(before)))
    data_refusal = ended['chain'][1]['reason'] == SCREENING_DATA_REFUSAL and not archived_price_refusal
    status_timeout = ended['chain'][1]['reason'] == HUMAN_GATE_READ_TIMEOUT
    site_unavailable = ended.get('gate_failure', {}).get('reason') == 'SITE_STATUS'
    close_cycle = archived_price_refusal or (status_timeout
        and datetime.fromtimestamp(current, ZoneInfo('Asia/Jakarta')).date().isoformat() != cycle['day'])
    data = _ended_screening_cycle_data(cycle, index, count, close_cycle=close_cycle)
    cycle_state = 'COMPLETE' if close_cycle else 'ACTIVE'
    db.execute('BEGIN IMMEDIATE')
    try:
        _require(permitted() is True and _snapshot(db, operation, cycle['id']) == before, 'RESEARCH_PAUSED')
        _require(not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
        if (ended['chain'][1]['class'] == 'ReplyIncomplete' or data_refusal or status_timeout
                or site_unavailable or archived_price_refusal):
            _screening_no_descendants(db, operation, cycle['id'], data['seen'],
                earlier_accepted_before=api['created'] if site_unavailable or status_timeout else None)
        retry = _ended_screening_retry_at(db, operation, current, ended, sealed['retirement']['disposition'],
            archived_price_refusal=archived_price_refusal)
        if retry is not None:
            sealed['retirement']['retry_not_before'] = retry
        raw = _wire(sealed)
        _require(db.execute('SELECT 1 FROM screening_response_recoveries WHERE operation=?', (operation,)).fetchone() is None)
        db.execute('INSERT INTO screening_response_recoveries VALUES(?,?,?,?,?,?,?,?)',
            (operation, payload['request_sha256'], _sha(raw), raw, _wire(before), 'NOEXEC', current, current))
        _require(db.execute('UPDATE api_requests SET state=?,output=NULL,failure_code=? '
            'WHERE operation=? AND state=? AND body_hash=? AND attempts=1 AND output IS NULL',
            (RECEIVED_TERMINAL, RECEIVED_REASON, operation, api['state'], payload['request_sha256'])).rowcount == 1)
        _require(db.execute("UPDATE robot_jobs SET state='COMPLETE' WHERE operation=? AND state=?",
            (operation, job['state'])).rowcount == 1)
        _require(db.execute('UPDATE robot_cycles SET state=?,data=? WHERE id=? AND state=? AND data=?',
            (cycle_state, json.dumps(data), cycle['id'], cycle['state'], cycle['data'])).rowcount == 1)
        db.execute('COMMIT')
    except BaseException:
        if db.in_transaction: db.execute('ROLLBACK')
        raise
    return 'NOEXEC'


def _sealed_ended_screening(db, journal, body, request_hash):
    """Validate the non-canonical seal without pretending a response exists."""
    envelope = json.loads(journal['proof']); before = json.loads(journal['preimage'])
    retirement = envelope.get('retirement'); operation = body['operation']
    fields = {'kind', 'canonical_result', 'disposition', 'failure_sha256', 'max_age', 'preimage_sha256'}
    _require(type(retirement) is dict and set(retirement) in (fields, fields | {'retry_not_before'})
        and retirement['kind'] == ENDED_NOEXEC and retirement['canonical_result'] is False
        and retirement['preimage_sha256'] == _sha(journal['preimage'])
        and journal['phase'] == 'NOEXEC' and journal['request_sha256'] == request_hash
        and journal['proof_sha256'] == _sha(journal['proof'])
        and journal['created'] == journal['updated'] and _finite(journal['created']))
    api = before['api_requests']; job = before['robot_jobs']; cycle = before['robot_cycles']
    _require(api['operation'] == job['operation'] == operation and api['body_hash'] == request_hash
        and type(api['attempts']) is int and api['attempts'] == 1 and api['idempotency'] is None
        and api['state'] in ('PENDING', 'NEEDS_REVIEW') and api['output'] is None
        and api['failure_code'] in (None, 'NEUROBRO_BROWSER_OUTCOME_UNKNOWN', 'LOCAL_PROCESSING_FAILED')
        and job['kind'] == 'SCREENING' and job['symbol'] is None and job['risk_target'] is None
        and job['state'] in ('PENDING', 'NEEDS_REVIEW') and job['cycle'] == cycle['id']
        and cycle['state'] in ('ACTIVE', 'NEEDS_REVIEW') and before['robot_settings']['enabled'] == 1
        and before['research_browser_responses'] is None)
    proof, ended, stale, archived_price_refusal = _validate_ended_screening(envelope,
        {**body, 'request_sha256': request_hash},
        api['created'], max_age=retirement['max_age'], now=journal['created'], retained=True)
    status_timeout = ended['chain'][1]['reason'] == HUMAN_GATE_READ_TIMEOUT
    if archived_price_refusal or (status_timeout
            and datetime.fromtimestamp(journal['created'], ZoneInfo('Asia/Jakarta')).date().isoformat() != cycle['day']):
        index, count = map(int, operation.rsplit(':', 2)[1:])
        data = _ended_screening_cycle_data(cycle, index, count, close_cycle=True)
        _require(_row(db, 'robot_cycles', 'id', cycle['id']) == {**cycle,
            'state': 'COMPLETE', 'data': json.dumps(data)})
        _screening_no_descendants(db, operation, cycle['id'], data['seen'],
            earlier_accepted_before=api['created'] if status_timeout else None)
    disposition = _ended_screening_disposition(proof, ended, archived_price_refusal=archived_price_refusal)
    retry = _ended_screening_retry_at(db, operation, journal['created'], ended, disposition,
        archived_price_refusal=archived_price_refusal)
    _require(('retry_not_before' not in retirement) if retry is None else retirement.get('retry_not_before') == retry)
    _require(stale and retirement['failure_sha256'] == proof['screening_ended_return']['sha256']
        and retirement['disposition'] == disposition
        and _row(db, 'api_requests', 'operation', operation) == {**api,
            'state': RECEIVED_TERMINAL, 'output': None, 'failure_code': RECEIVED_REASON}
        and _row(db, 'robot_jobs', 'operation', operation) == {**job, 'state': 'COMPLETE'}
        and _row(db, 'research_browser_responses', 'operation', operation) is None
        and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
    return before, envelope


def _screening_data_retry_not_before(db, operation, current, *, failed_at=None):
    # Allow one retry after a new 15m market-data window. Consecutive no-data
    # replies wait through the next WIB reset to avoid spending site quota on
    # the same failed request. A real decision breaks that streak.
    retry = (current if failed_at is None else failed_at) + PROVIDER_ERROR_BACKOFF[-1]
    previous = db.execute('''SELECT r.* FROM robot_jobs j
        LEFT JOIN screening_response_recoveries r ON r.operation=j.operation
        WHERE j.kind='SCREENING' AND j.rowid < (SELECT rowid FROM robot_jobs WHERE operation=?)
        ORDER BY j.rowid DESC LIMIT 1''', (operation,)).fetchone()
    if previous is None or previous['phase'] != 'NOEXEC':
        return retry
    _require(previous['proof_sha256'] == _sha(previous['proof']))
    retirement = json.loads(previous['proof']).get('retirement', {})
    if retirement.get('kind') == ENDED_NOEXEC and 'retry_not_before' in retirement:
        wib = datetime.fromtimestamp(current, ZoneInfo('Asia/Jakarta'))
        retry = max(retry, (wib.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp())
    return retry


def _duplicate_screening_source(envelope, payload, created, *, catalog, max_age, now, retained=False):
    """Identify a reviewed prefix by its original receipt, never its position.

    Duplicate initial messages remain non-canonical.  Only an expired request
    with a unique genuine Mini DONE and the exact archived room prefix may be
    retired.  Both actual answers remain in the sealed observation.
    """
    _require(type(envelope) is dict and envelope.get('kind') == RECEIVED_KIND
        and envelope.get('operation') == payload['operation']
        and envelope.get('request_sha256') == payload['request_sha256']
        and envelope.get('operation_completed') is False)
    proof = envelope.get('observation'); raw = _wire(proof)
    key = _digest({name: payload[name] for name in ('operation', 'request_sha256')})[:16]
    _require(envelope.get('observation_sha256') == _sha(raw)
        and envelope.get('observation_bytes') == len(raw.encode())
        and type(envelope.get('capture_sha256')) is str
        and re.fullmatch('[a-f0-9]{64}', envelope['capture_sha256'])
        and envelope.get('capture_name') == 'received-analysis-observation-' + key + '-'
            + envelope['capture_sha256'] + '.json'
        and type(envelope.get('capture_bytes')) is int and 0 < envelope['capture_bytes'] <= 8 * 1024 * 1024)
    _require(type(proof) is dict and proof.get('schema_version') == 2
        and type(proof['schema_version']) is int and proof.get('kind') == RECEIVED_KIND
        and proof.get('operation') == payload['operation'] and proof.get('request_sha256') == payload['request_sha256']
        and proof.get('payload_sha256') == _digest(payload) and proof.get('native_source_sha256') == RECEIVED_NATIVE_SOURCE
        and proof.get('operation_completed') is False
        and all(type(proof.get(name)) is int and proof[name] == 0
            for name in ('orders_sent', 'model_calls', 'provider_messages', 'uploads'))
        and proof.get('status') == 'CONNECTED' and proof.get('stage') == 'OBSERVED_WITHOUT_COMPLETION'
        and proof.get('errors') == [] and proof.get('stable_snapshot_reads') == 4
        and type(proof['stable_snapshot_reads']) is int
        and _finite(created) and _finite(now) and _finite(proof.get('observed_at')) and _finite(proof.get('finished_at'))
        and 0 < created <= proof['observed_at'] <= proof['finished_at'] <= now
        and (retained or now - proof['finished_at'] <= 120)
        and type(max_age) is int and 30 <= max_age <= 300)
    rows = proof.get('duplicate_screening_rows'); room = proof.get('room')
    witness = proof.get('room_witness'); scope = proof.get('operation_scope'); cache = proof.get('rendered_prompt_receipt')
    _require(type(rows) is list and len(rows) == 4 and proof.get('rows') == [] and proof.get('row_offset') is None
        and type(room) is dict and type(witness) is dict and type(scope) is dict and type(cache) is dict
        and proof.get('file_tiles') == [] and proof.get('receipt_files') == {}
        and proof.get('prepared_materials', []) == [] and type(proof.get('review_receipts')) is list
        and len(proof['review_receipts']) == 1 and proof.get('room_initial_state') == 'BOUND'
        and proof.get('screening_ended_return') is None and proof.get('screening_ended_return_error') is None
        and proof.get('screening_review_identity') is None
        and scope.get('verified') is False and scope.get('initial_user') is None
        and scope.get('latest_user') is None and scope.get('user_rows') == []
        and scope.get('reply_row') is None and scope.get('reason') == 'INITIAL_PROMPT_NOT_UNIQUE'
        and scope.get('reply_complete') is False and scope.get('unmatched_intents') == []
        and witness.get('initial_screening_user_rows') == [0, 2]
        and witness.get('native_room_matches') is True and witness.get('journal_url_matches') is True
        and witness.get('same_loaded_room_verified') is False and witness.get('followup_user_rows') == []
        and room.get('day') == payload['operation'][:10]
        and room.get('marker') == payload['marker']
        and type(room.get('room_id')) is str and re.fullmatch('[a-f0-9]{32}', room['room_id'])
        and type(room.get('url')) is str and room['url'].startswith('https://app.neurobro.ai/')
        and room['url'] == proof.get('page_url') and type(room.get('anchors')) is list and len(room['anchors']) == 2
        and cache.get('operation') == payload['operation'] and cache.get('payload_sha256') == _digest(payload)
        and type(cache.get('rendered_prompt')) is str and cache.get('rendered_sha256') == _sha(cache['rendered_prompt'])
        and room.get('first_prompt_sha256') == _sha(cache['rendered_prompt'].replace('\r\n', '\n').strip())
        and cache['rendered_prompt'].count(payload['marker']) == 1)

    def valid_row(row, role):
        allowed = {'role', 'text', 'attachments'} | ({'id', 'complete'} if role == 'assistant' else set())
        return (type(row) is dict and set(row) <= allowed and row.get('role') == role
            and type(row.get('text')) is str and bool(row['text']) and row.get('attachments', []) == []
            and (role == 'user' or row.get('complete') is True and type(row.get('id')) is str
                and re.fullmatch('[A-Za-z0-9_.:-]{1,160}', row['id'])))

    _require(all(valid_row(row, 'user' if index % 2 == 0 else 'assistant') for index, row in enumerate(rows))
        and rows[0]['text'] == rows[2]['text'] == cache['rendered_prompt']
        and rows[1]['id'] != rows[3]['id'])

    def semantic(row):
        return (row['role'], row['text'], row.get('complete'), row.get('attachments', []))

    stale = (now - created > max_age
        or datetime.fromtimestamp(now, ZoneInfo('Asia/Jakarta')).date().isoformat() != room['day'])
    approved = []
    for entry in proof['review_receipts']:
        value = _review_entry(entry); request = value.get('request', {})
        context = request.get('conversation_context', {})
        if not (type(context) is dict and set(context) == {'native_operation', 'native_request_sha256', 'turns'}
                and context['native_operation'] == payload['operation']
                and context['native_request_sha256'] == payload['request_sha256']
                and type(context['turns']) is list and len(context['turns']) == 2):
            continue
        source = context['turns']
        _require(valid_row(source[0], 'user') and valid_row(source[1], 'assistant')
            and source[0]['text'] == cache['rendered_prompt'])
        anchors = [_digest({name: child for name, child in row.items() if name != 'attachments'}) for row in source]
        if anchors != room['anchors']:
            continue
        matches = [index for index in (0, 2)
            if [semantic(row) for row in rows[index:index + 2]] == [semantic(row) for row in source]]
        # The full archived prefix and the actual review identify this pair.
        # Position alone, equal user text, or a later unreviewed answer cannot.
        _require(matches == [0])
        source_proof = {**proof, 'review_receipts': [entry]}
        output, review = _reviewed_screening_output(source_proof, payload, source, require_approval=True)
        _require(review['decision']['action'] == 'SCREENING' and review['needs_followup'] is False
            and review['decision']['question'] == '' and created <= value['model_operation']['updated_at']
            <= value['observed_at'] <= proof['observed_at'])
        # Expired NOEXEC evidence is historical, including its first seal.
        # Current market eligibility cannot make a received old reply unknown.
        # Fresh decisions still require the existing live catalog guard.
        count = int(payload['operation'][-1])
        if retained or stale:
            from .neuroapi import SYMBOL_PATTERN
            _require(type(output) is dict and set(output) == {'symbols'}
                and type(output['symbols']) is list and len(output['symbols']) == count
                and all(type(symbol) is str and re.fullmatch(SYMBOL_PATTERN, symbol) for symbol in output['symbols'])
                and len(set(output['symbols'])) == count)
        else:
            selections(output, catalog, count=count)
        approved.append(dict(review_sha256=entry['sha256'], request_id=value['request_id'],
            reviewed_reply_sha256=_sha(source[1]['text']), duplicate_tail_sha256=_digest(rows[2:])))
    _require(len(approved) == 1)
    return approved[0], stale


def _retire_duplicate_screening(provider, envelope, payload, before, *, index, count,
        current, catalog, max_age, permitted):
    db = provider.db; operation = payload['operation']; api = before['api_requests']
    job = before['robot_jobs']; cycle = before['robot_cycles']
    identity, stale = _duplicate_screening_source(envelope, payload, api['created'],
        catalog=catalog, max_age=max_age, now=current)
    _require(stale, 'SCREENING_DUPLICATE_RESPONSE_AWAITING_EXPIRY')
    _require(before['research_browser_responses'] is None and api['output'] is None
        and api['state'] in ('PENDING', 'NEEDS_REVIEW')
        and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
    sealed = copy.deepcopy(envelope)
    sealed['retirement'] = dict(kind=DUPLICATE_NOEXEC, canonical_result=False,
        disposition='REVIEWED_DUPLICATE_RECEIVED', max_age=max_age,
        preimage_sha256=_sha(_wire(before)), **identity)
    raw = _wire(sealed); data = json.loads(cycle['data']); data.update(screen=index, replacement_due=count)
    if index: data['replacements'] += 1
    db.execute('BEGIN IMMEDIATE')
    try:
        _require(permitted() is True and _snapshot(db, operation, cycle['id']) == before, 'RESEARCH_PAUSED')
        _require(not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
        _require(db.execute('SELECT 1 FROM screening_response_recoveries WHERE operation=?', (operation,)).fetchone() is None)
        db.execute('INSERT INTO screening_response_recoveries VALUES(?,?,?,?,?,?,?,?)',
            (operation, payload['request_sha256'], _sha(raw), raw, _wire(before), 'NOEXEC', current, current))
        _require(db.execute('UPDATE api_requests SET state=?,output=NULL,failure_code=? '
            'WHERE operation=? AND state=? AND body_hash=? AND attempts=1 AND output IS NULL',
            (RECEIVED_TERMINAL, RECEIVED_REASON, operation, api['state'], payload['request_sha256'])).rowcount == 1)
        _require(db.execute("UPDATE robot_jobs SET state='COMPLETE' WHERE operation=? AND state=?",
            (operation, job['state'])).rowcount == 1)
        _require(db.execute("UPDATE robot_cycles SET state='ACTIVE',data=? WHERE id=? AND state=? AND data=?",
            (json.dumps(data), cycle['id'], cycle['state'], cycle['data'])).rowcount == 1)
        db.execute('COMMIT')
    except BaseException:
        if db.in_transaction: db.execute('ROLLBACK')
        raise
    return 'NOEXEC'


def _sealed_duplicate_screening(db, journal, body, request_hash):
    envelope = json.loads(journal['proof']); before = json.loads(journal['preimage'])
    retirement = envelope.get('retirement'); operation = body['operation']
    _require(type(retirement) is dict and set(retirement) == {'kind', 'canonical_result', 'disposition',
        'max_age', 'preimage_sha256', 'review_sha256', 'request_id', 'reviewed_reply_sha256', 'duplicate_tail_sha256'}
        and retirement['kind'] == DUPLICATE_NOEXEC and retirement['canonical_result'] is False
        and retirement['disposition'] == 'REVIEWED_DUPLICATE_RECEIVED'
        and retirement['preimage_sha256'] == _sha(journal['preimage'])
        and journal['phase'] == 'NOEXEC' and journal['request_sha256'] == request_hash
        and journal['proof_sha256'] == _sha(journal['proof']) and journal['created'] == journal['updated']
        and _finite(journal['created']))
    api = before['api_requests']; job = before['robot_jobs']; cycle = before['robot_cycles']
    _require(api['operation'] == job['operation'] == operation and api['body_hash'] == request_hash
        and type(api['attempts']) is int and api['attempts'] == 1 and api['idempotency'] is None
        and api['state'] in ('PENDING', 'NEEDS_REVIEW') and api['output'] is None
        and api['failure_code'] in (None, 'NEUROBRO_BROWSER_OUTCOME_UNKNOWN', 'LOCAL_PROCESSING_FAILED')
        and job['kind'] == 'SCREENING' and job['symbol'] is None and job['risk_target'] is None
        and job['state'] in ('PENDING', 'NEEDS_REVIEW') and job['cycle'] == cycle['id']
        and cycle['state'] in ('ACTIVE', 'NEEDS_REVIEW') and before['robot_settings']['enabled'] == 1
        and before['research_browser_responses'] is None)
    identity, stale = _duplicate_screening_source(envelope, {**body, 'request_sha256': request_hash},
        api['created'], catalog=None, max_age=retirement['max_age'], now=journal['created'], retained=True)
    _require(stale and all(retirement[name] == value for name, value in identity.items())
        and _row(db, 'api_requests', 'operation', operation) == {**api,
            'state': RECEIVED_TERMINAL, 'output': None, 'failure_code': RECEIVED_REASON}
        and _row(db, 'robot_jobs', 'operation', operation) == {**job, 'state': 'COMPLETE'}
        and _row(db, 'research_browser_responses', 'operation', operation) is None
        and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
    return before, envelope


def _matches_rendered_screening_followup(payload, rows, text, count, prior):
    """Check the exact historical public footer without a browser renderer."""
    from agent.neurobro_reply import (ReplyIncomplete, parse_reply_for_payload, screening_interpretation,
        screening_excluded_followup, screening_json_contract, screening_clarification_question)

    request, review = prior
    if 'conversation_context' not in request:
        return False
    decision = review['decision']
    answer = rows[-1]['text']
    capacity = 'satu coin' if count == 1 else 'dua coin'
    projected = 'public_excluded_symbols' in (payload['context'] or {})
    policies = (True,) if projected else (True, False)
    if decision['action'] == 'SCREENING':
        try:
            screening_interpretation(answer, payload, request, review, request['conversation_context']['turns'])
        except ReplyIncomplete as error:
            if str(error) == 'NEUROBRO_SCREENING_EXCLUDED_SYMBOL':
                questions = [screening_excluded_followup(payload, decision['symbols'], count, live=live)
                    for live in policies]
            elif str(error) == 'NEUROBRO_SCREENING_COUNT_MISMATCH':
                questions = [('Kapasitas saat ini meminta ' + capacity + '. Pertahankan pilihan yang sudah jelas '
                    'dan lengkapi jumlah coin yang belum terpenuhi, lalu nyatakan pilihan final. '
                    'Belum perlu memberikan level setup sebelum chart coin tersebut dikirim.')]
            else:
                return False
        else:
            return False
    elif decision['action'] == 'CLARIFY':
        questions = [screening_clarification_question(payload, decision['question'], live=live)
            for live in policies]
    else:
        try:
            parse_reply_for_payload(answer, payload)
        except ReplyIncomplete:
            questions = [_received_coin_summary(count)]
        else:
            return False
    contract = (screening_json_contract(count, public_scope=projected)
        + '\nSetelah penjelasanmu, akhiri jawaban dengan satu JSON final sesuai format yang diminta.')
    return any(text == (question if question.endswith(contract) else question.rstrip() + '\n\n' + contract)
        for question in questions)


def _screening_source(provider, envelope, payload, created, *, catalog, max_age, now,
        retained=False, require_approval=True):
    """Validate original source/decision custody without admitting market eligibility."""
    from agent.neurobro_reply import screening_input_unreadable
    from .neuroapi import screening_count
    proof = _received_screening_shape(envelope, payload, created,
        max_age=max_age, now=now, retained=retained)
    rows = proof['rows']; room = proof['room']; users = list(range(0, len(rows), 2))
    count = screening_count(payload['output_schema'])
    _require(count in (1, 2) and not screening_input_unreadable(rows[-1]['text']), 'NEUROBRO_INPUT_UNREADABLE')
    output, review = _reviewed_screening_output(proof, payload, rows, require_approval=require_approval)
    if payload['context'] is not None:
        _require(not set(output['symbols']) & set(payload['context']['excluded_symbols']))
    for index in users[1:]:
        prefix = rows[:index]
        matched = _screening_review(proof, payload, prefix, with_request=True, prior=True)
        if matched is not None and _matches_rendered_screening_followup(payload, prefix, rows[index]['text'], count, matched):
            continue
        prior = matched[1] if matched is not None else None
        if prior is not None and prior['decision']['action'] == 'CLARIFY':
            _require(rows[index]['text'].strip() == prior['decision']['question'].strip())
        else:
            _require(rows[index]['text'].replace('\r\n', '\n').strip() == _received_coin_summary(count)
                and _reviewed_screening_output(proof, payload, prefix)[0] == output)
    stale = now - created > max_age or datetime.fromtimestamp(now, ZoneInfo('Asia/Jakarta')).date().isoformat() != room['day']
    if require_approval:
        decision = review['decision']
        from agent.neurobro_reply import screening_market_hold
        held = screening_market_hold(rows[-1]['text'], output['symbols'])
        # A real CLARIFY is not final approval and must never resume a fresh
        # selection. An obsolete initial turn also needs the authenticated
        # review-only NO-SEND return bound to that exact DONE receipt. A normal
        # CLARIFY could precede an uncertain followup Send and proves no closure.
        stale_clarification = (stale and not held and len(rows) == 2
            and review['needs_followup'] is True and decision['action'] == 'CLARIFY'
            and decision['symbols'] in ([], output['symbols']))
        if stale_clarification:
            _require(_retained_review_return(provider, envelope, payload, review,
                catalog=catalog, max_age=max_age), 'SCREENING_STALE_REVIEW_RETURN_NOT_RETAINED')
        _require(stale_clarification or review['needs_followup'] is False and decision['question'] == ''
            and (decision == {'action': 'SCREENING', 'symbols': output['symbols'], 'question': ''}
                or decision['action'] == 'HOLD' and held
                and decision['symbols'] in ([], output['symbols'])), 'NEUROBRO_DECISION_CONFLICT')
    result = {key: payload[key] for key in ('operation', 'marker', 'request_sha256')}
    result.update(output=output, assistant_text=rows[-1]['text'], chart_evidence=[],
        response_id='dom-' + _sha(room['url'] + '\n' + payload['marker'] + '\n' + rows[-1]['text']))
    return result, proof['finished_at'], stale, review



def validate_received_screening(provider, envelope, payload, created, *, catalog, max_age, now,
        retained=False, require_approval=True):
    """Check source custody and live market eligibility before native recording."""
    from .neuroapi import screening_count
    result, received, stale, _ = _screening_source(provider, envelope, payload, created,
        catalog=catalog, max_age=max_age, now=now, retained=retained, require_approval=require_approval)
    selections(result['output'], catalog, screening_count(payload['output_schema']))
    return result, received, stale


def _ineligible_screening_source(provider, envelope, payload, created, *, catalog_keys, max_age, now,
        retained=False):
    """A complete, authentic choice can be known yet ineligible for execution."""
    from .neuroapi import screening_count, SYMBOL_PATTERN
    from agent.neurobro_reply import screening_market_hold
    _require(type(catalog_keys) is list and bool(catalog_keys)
        and all(type(symbol) is str and 0 < len(symbol) <= 128 for symbol in catalog_keys)
        and catalog_keys == sorted(set(catalog_keys)), 'SCREENING_CATALOG_REQUIRED')
    result, _, _, review = _screening_source(provider, envelope, payload, created,
        catalog=dict.fromkeys(catalog_keys), max_age=max_age, now=now, retained=retained)
    output = result['output']; count = screening_count(payload['output_schema'])
    _require(type(output) is dict and set(output) == {'symbols'} and type(output['symbols']) is list
        and len(output['symbols']) == count
        and all(type(symbol) is str and re.fullmatch(SYMBOL_PATTERN, symbol) for symbol in output['symbols'])
        and len(set(output['symbols'])) == count)
    # A HOLD or clarification retains its own existing decision semantics.
    if (review['needs_followup'] is not False or review['decision'] != {
            'action': 'SCREENING', 'symbols': output['symbols'], 'question': ''}
            or screening_market_hold(result['assistant_text'], output['symbols'])):
        return None
    missing = [symbol for symbol in output['symbols'] if symbol not in catalog_keys]
    return (output['symbols'], missing) if missing else None


def _ineligible_cycle_data(before, *, index, count, missing):
    data = json.loads(before['robot_cycles']['data'])
    _require(type(index) is int and index >= 0 and type(count) is int and count in (1, 2)
        and before['api_requests']['operation'] == before['robot_cycles']['id'] + ':screening:' + str(index) + ':' + str(count))
    _require(type(data) is dict and data.get('queue') == [] and data.get('screen') == index - 1
        and type(data.get('screen')) is int and type(data.get('replacements')) is int
        and data['replacements'] >= 0 and type(data.get('seen')) is list
        and type(data.get('round_symbols')) is list)
    data.update(screen=index, replacement_due=count,
        seen=data['seen'] + [symbol for symbol in missing if symbol not in data['seen']])
    if index:
        data['replacements'] += 1
    return data


def _ineligible_preimage(before, operation, request_hash):
    api = before['api_requests']; job = before['robot_jobs']; cycle = before['robot_cycles']
    request = before['research_browser_requests']
    _require(api['operation'] == job['operation'] == request['operation'] == operation
        and api['body_hash'] == request['request_sha256'] == request_hash
        and _sha(request['request_body']) == request_hash
        and type(api['attempts']) is int and api['attempts'] == 1 and api['idempotency'] is None
        and api['state'] in ('PENDING', 'NEEDS_REVIEW') and api['output'] is None
        and api['failure_code'] in (None, 'NEUROBRO_BROWSER_OUTCOME_UNKNOWN', 'LOCAL_PROCESSING_FAILED')
        and job['kind'] == 'SCREENING' and job['symbol'] is None and job['risk_target'] is None
        and job['state'] in ('PENDING', 'NEEDS_REVIEW') and job['cycle'] == cycle['id']
        and cycle['id'] == operation.rsplit(':screening:', 1)[0] and cycle['day'] == operation[:10]
        and cycle['entry_epoch'] == int(cycle['id'].rsplit(':', 1)[1])
        and cycle['state'] in ('ACTIVE', 'NEEDS_REVIEW') and before['robot_settings']['enabled'] == 1
        and before['research_browser_responses'] is None)
    return api, job, cycle


def _retire_ineligible_screening(provider, envelope, payload, before, *, index, count,
        current, catalog, max_age, permitted):
    db = provider.db; operation = payload['operation']
    api, job, cycle = _ineligible_preimage(before, operation, payload['request_sha256'])
    _require(type(catalog) is dict and bool(catalog) and all(type(key) is str for key in catalog),
        'SCREENING_CATALOG_REQUIRED')
    keys = sorted(catalog)
    source = _ineligible_screening_source(provider, envelope, payload, api['created'],
        catalog_keys=keys, max_age=max_age, now=current)
    if source is None:
        return None
    selected, missing = source
    _require(before['research_browser_responses'] is None and api['output'] is None
        and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
    sealed = copy.deepcopy(envelope)
    sealed['retirement'] = dict(kind=INELIGIBLE_NOEXEC, canonical_result=False,
        disposition='INELIGIBLE_SELECTION', reason=RECEIVED_INELIGIBLE_REASON, max_age=max_age,
        preimage_sha256=_sha(_wire(before)), selected_symbols=selected, missing_symbols=missing,
        catalog_keys=keys, catalog_keys_sha256=_digest(keys), catalog_observed_at=current)
    raw = _wire(sealed); data = _ineligible_cycle_data(before, index=index, count=count, missing=missing)
    db.execute('BEGIN IMMEDIATE')
    try:
        _require(permitted() is True and _snapshot(db, operation, cycle['id']) == before, 'RESEARCH_PAUSED')
        _require(not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
        _require(db.execute('SELECT 1 FROM screening_response_recoveries WHERE operation=?', (operation,)).fetchone() is None)
        db.execute('INSERT INTO screening_response_recoveries VALUES(?,?,?,?,?,?,?,?)',
            (operation, payload['request_sha256'], _sha(raw), raw, _wire(before), 'NOEXEC', current, current))
        _require(db.execute('UPDATE api_requests SET state=?,output=NULL,failure_code=? '
            'WHERE operation=? AND state=? AND body_hash=? AND attempts=1 AND output IS NULL',
            (RECEIVED_INELIGIBLE_TERMINAL, RECEIVED_INELIGIBLE_REASON, operation,
                api['state'], payload['request_sha256'])).rowcount == 1)
        _require(db.execute("UPDATE robot_jobs SET state='COMPLETE' WHERE operation=? AND state=?",
            (operation, job['state'])).rowcount == 1)
        _require(db.execute("UPDATE robot_cycles SET state='ACTIVE',data=? WHERE id=? AND state=? AND data=?",
            (json.dumps(data), cycle['id'], cycle['state'], cycle['data'])).rowcount == 1)
        db.execute('COMMIT')
    except BaseException:
        if db.in_transaction:
            db.execute('ROLLBACK')
        raise
    return 'NOEXEC'


def _sealed_ineligible_screening(db, journal, body, request_hash):
    envelope = json.loads(journal['proof']); before = json.loads(journal['preimage'])
    retirement = envelope.get('retirement'); operation = body['operation']
    _require(type(retirement) is dict and set(retirement) == {'kind', 'canonical_result',
        'disposition', 'reason', 'max_age', 'preimage_sha256', 'selected_symbols', 'missing_symbols',
        'catalog_keys', 'catalog_keys_sha256', 'catalog_observed_at'}
        and retirement['kind'] == INELIGIBLE_NOEXEC and retirement['canonical_result'] is False
        and retirement['disposition'] == 'INELIGIBLE_SELECTION'
        and retirement['reason'] == RECEIVED_INELIGIBLE_REASON
        and retirement['preimage_sha256'] == _sha(journal['preimage'])
        and retirement['catalog_keys_sha256'] == _digest(retirement['catalog_keys'])
        and retirement['catalog_observed_at'] == journal['created']
        and journal['phase'] == 'NOEXEC' and journal['request_sha256'] == request_hash
        and journal['proof_sha256'] == _sha(journal['proof'])
        and journal['created'] == journal['updated'] and _finite(journal['created']))
    api, job, cycle = _ineligible_preimage(before, operation, request_hash)
    source = _ineligible_screening_source(None, envelope, {**body, 'request_sha256': request_hash},
        api['created'], catalog_keys=retirement['catalog_keys'], max_age=retirement['max_age'],
        now=journal['created'], retained=True)
    _require(source is not None and source == (retirement['selected_symbols'], retirement['missing_symbols']))
    match = re.fullmatch(r'.*:screening:(0|[1-9]\d*):([12])', operation)
    _require(match is not None)
    _ineligible_cycle_data(before, index=int(match[1]), count=int(match[2]), missing=source[1])
    _require(_row(db, 'api_requests', 'operation', operation) == {**api,
            'state': RECEIVED_INELIGIBLE_TERMINAL, 'output': None, 'failure_code': RECEIVED_INELIGIBLE_REASON}
        and _row(db, 'robot_jobs', 'operation', operation) == {**job, 'state': 'COMPLETE'}
        and _row(db, 'research_browser_requests', 'operation', operation) == before['research_browser_requests']
        and (current_cycle := _row(db, 'robot_cycles', 'id', cycle['id'])) is not None
        and all(current_cycle[name] == cycle[name] for name in ('id', 'day', 'entry_epoch'))
        and _row(db, 'research_browser_responses', 'operation', operation) is None
        and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?', (operation,)).fetchone())
    return before, envelope


def _excluded_screening_source(envelope, payload, created, *, max_age, now, retained=False):
    """Retire obsolete authored selections only with an applicable no-exec witness."""
    from agent.neurobro_reply import (ReplyIncomplete, fully_excluded_screening_selection,
        parse_screening_reply)
    from .owner_source_protocol import NEW_OPERATION_SECONDS

    context = payload['context']
    proof = envelope.get('observation')
    if context is None or type(proof) is not dict:
        return None
    rows = proof.get('rows')
    if type(rows) is not list or len(rows) < 2 or len(rows) % 2:
        return None
    reviewed_followup = len(rows) > 2
    if not reviewed_followup and proof.get('review_receipts') != []:
        return None
    _require(type(max_age) is int and 30 <= max_age <= 300 and _finite(created) and _finite(now))
    day = datetime.fromtimestamp(now, ZoneInfo('Asia/Jakarta')).date().isoformat()
    origin = payload['operation'][:10]
    if day < origin:
        return None
    reply = rows[-1].get('text') if type(rows[-1]) is dict else None
    selected = fully_excluded_screening_selection(reply, context)
    if selected is None:
        # The old rule rejected the whole pair even when just one selection
        # was excluded. Allow *only* aged, proven ended repeated followups to
        # use the same NOEXEC path; no cached output or replacement order.
        if (not reviewed_followup or not NEW_OPERATION_SECONDS + UNKNOWN_DISPATCH_GRACE_SECONDS
                < now - created <= 25 * 3600):
            return None
        try:
            picks = parse_screening_reply(reply)['symbols']
        except (ReplyIncomplete, KeyError, TypeError):
            return None
        excluded = context.get('excluded_symbols')
        if (type(excluded) is not list or not all(type(x) is str for x in excluded)
                or len(picks)!=2 or len(set(picks).intersection(excluded)) != 1):
            return None
        # Reuse the stricter explicit-final parser for the symbol identities.
        # Do not change the signed context used by the custody checks below.
        selected = fully_excluded_screening_selection(reply, {**context, 'excluded_symbols': picks})
        if selected is None or set(selected)!=set(picks):
            return None
    if reviewed_followup:
        ended = proof.get('screening_ended_return')
        value = ended.get('value') if type(ended) is dict else None
        chain = value.get('chain') if type(value) is dict else None
        if not (type(chain) is list and len(chain) == 2 and type(chain[1]) is dict
                and chain[1].get('reason') == 'NEUROBRO_CLARIFICATION_NO_PROGRESS'):
            return None
    _received_screening_shape(envelope, payload, created, max_age=max_age, now=now, retained=retained)
    key = _digest({name: payload[name] for name in ('operation', 'request_sha256')})[:16]
    _require(envelope['capture_name'] == 'received-analysis-observation-' + key + '-'
            + envelope['capture_sha256'] + '.json'
        and proof.get('room_initial_state') == 'BOUND'
        and proof['room_witness'].get('journal_url_matches') is True
        and proof.get('screening_ended_return_error') is None)
    ended = proof.get('screening_ended_return')
    if reviewed_followup:
        _ended_screening_return(proof, payload, created, max_age=max_age, excluded_symbols=selected)
    elif ended is not None:
        _require(type(ended) is dict and type(ended.get('value')) is dict)
        failure = ended['value']
        _require(failure.get('operation') == payload['operation']
            and failure.get('request_sha256') == payload['request_sha256']
            and failure.get('phase') == 'INITIAL' and failure.get('accepted_reply_sha256') is None
            and failure.get('followup_intent_sha256') == [])
    _require(day != origin or now - created > max_age, 'SCREENING_EXCLUDED_RESPONSE_AWAITING_EXPIRY')
    return selected


def _screening_locator_timeout(proof, payload, created):
    """Recognize the pinned initial native call ending at a Playwright locator."""
    entry = _screening_end_custody(proof, payload, created)
    ended = entry['value']
    chain = ended['chain']
    _require(ended['phase'] == 'INITIAL' and 'gate_failure' not in ended
        and entry['hook_source_sha256'] in (ANALYSIS_HOLD_ENDED_RETURN_HOOK, SCREENING_SCOPE_ENDED_RETURN_HOOK,
            SCREENING_FOLLOWUP_ENDED_RETURN_HOOK)
        and type(chain) is list and len(chain) == 3)
    for item, kind in zip(chain, ('OutcomeUnknown', 'TimeoutError', 'TimeoutError')):
        _require(type(item) is dict and set(item) == {'class', 'reason', 'frames',
            'message_sha256', 'message_characters'} and item['class'] == kind and item['reason'] is None
            and type(item['message_sha256']) is str and re.fullmatch('[a-f0-9]{64}', item['message_sha256'])
            and type(item['message_characters']) is int and 0 <= item['message_characters'] <= 65536
            and type(item['frames']) is list and 1 <= len(item['frames']) <= 24)
        _require(all(type(frame) is dict and set(frame) == {'file', 'function', 'line'}
            and type(frame['file']) is str and type(frame['function']) is str
            and type(frame['line']) is int and frame['line'] > 0 for frame in item['frames']))
    outer = [(frame['file'], frame['function']) for frame in chain[0]['frames']]
    _require(outer == [('/app/agent/native_browser_hook.py', '_ask'), ('/app/browser_runtime/dom.py', 'ask')])
    playwright = r'/usr/(?:local/)?lib/python3\.\d+/(?:site|dist)-packages/playwright/'

    def ends_with(frames, expected):
        return len(frames) >= len(expected) and all(
            re.fullmatch(playwright + r'_impl/' + re.escape(name), frame['file'])
            and (function is None or frame['function'] == function)
            for frame, (name, function) in zip(frames[-len(expected):], expected))

    _require(ends_with(chain[1]['frames'], (('_locator.py', 'evaluate'), ('_locator.py', '_with_element'),
        ('_locator.py', 'element_handle'), ('_frame.py', 'wait_for_selector'),
        ('_connection.py', 'send'), ('_connection.py', 'wrap_api_call')))
        and ends_with(chain[2]['frames'], (('_connection.py', 'wrap_api_call'), ('_connection.py', '_inner_send'))))
    return entry


def _ambiguous_screening_source(envelope, payload, created, *, max_age, now, retained=False):
    """Prove a stale, non-actionable initial reply without asking Mini again."""
    from agent.neurobro_reply import ReplyIncomplete, _json_tail, _TECHNICAL, parse_reply_for_payload
    from .owner_source_protocol import NEW_OPERATION_SECONDS

    proof = envelope.get('observation')
    if type(proof) is not dict or type(proof.get('rows')) is not list or len(proof['rows']) != 2:
        return None
    reviews = proof.get('review_receipts')
    if type(reviews) is not list or len(reviews) != 1 or proof.get('screening_ended_return') is None:
        return None
    _require(type(max_age) is int and 30 <= max_age <= 300 and _finite(created) and _finite(now))
    day = datetime.fromtimestamp(now, ZoneInfo('Asia/Jakarta')).date().isoformat()
    origin = payload['operation'][:10]
    if day < origin or (day == origin and now - created <= max_age):
        return None
    rows = proof['rows']
    reply = rows[1].get('text') if type(rows[1]) is dict else None
    if type(reply) is not str or _TECHNICAL.search(reply):
        return None
    try:
        summary = _json_tail(reply, preserve_keys=True)
        if summary is None or summary[0] != {'SYMBOLS': []}:
            return None
        parse_reply_for_payload(reply, payload)
    except ReplyIncomplete as error:
        if str(error) != AMBIGUOUS_REASON:
            return None
    else:
        return None
    _received_screening_shape(envelope, payload, created, max_age=max_age, now=now, retained=retained)
    key = _digest({name: payload[name] for name in ('operation', 'request_sha256')})
    _require(envelope['capture_name'] == 'received-analysis-observation-' + key[:16] + '-'
            + envelope['capture_sha256'] + '.json'
        and proof.get('room_initial_state') == 'BOUND'
        and proof['room_witness'].get('journal_url_matches') is True
        and proof.get('screening_ended_return_error') is None)
    matched = _screening_review(proof, payload, rows, with_request=True)
    if matched is None or matched[1]['decision']['action'] != 'CLARIFY':
        return None
    request, result = matched
    receipt = reviews[0]
    review = receipt['value']
    ended = _screening_locator_timeout(proof, payload, created)
    # The initial call ended before this exact review. Coordinator recovery
    # sees only the already-posted pair. Its separate review RPC cannot Send.
    _require(result['needs_followup'] is True and type(request.get('conversation_context')) is dict
        and receipt['name'] == 'screening-review-' + key + '-' + request['request_id'] + '.json'
        and ended['value']['at'] < review['model_operation']['updated_at'] <= review['observed_at']
        <= proof['observed_at'])
    _require(proof['observed_at'] > created + NEW_OPERATION_SECONDS + UNKNOWN_DISPATCH_GRACE_SECONDS,
        'SCREENING_UNKNOWN_DISPATCH_WINDOW')
    return dict(review_sha256=receipt['sha256'], ended_return_sha256=ended['sha256'])


def _archived_approval_source(envelope, payload, created, *, max_age, now, retained=False):
    """An authenticated expired coin shortlist can only retire its old request."""
    from .owner_source_protocol import NEW_OPERATION_SECONDS
    _require(envelope.get('retained_screening_approval') is True
        and envelope.get('retained_screening_end') is not True
        and _finite(created) and _finite(now)
        and now - created > max(300, NEW_OPERATION_SECONDS + UNKNOWN_DISPATCH_GRACE_SECONDS)
        and now - created <= 25 * 3600, 'SCREENING_ARCHIVED_APPROVAL_WINDOW')
    proof = _received_screening_shape(envelope, payload, created, max_age=max_age, now=now, retained=True)
    key = _digest({name: payload[name] for name in ('operation', 'request_sha256')})[:16]
    _require(envelope['capture_name'] == 'received-analysis-observation-' + key + '-'
             + envelope['capture_sha256'] + '.json'
        and now - proof['finished_at'] > 120
        and proof.get('room_initial_state') == 'BOUND' and proof['room_witness'].get('journal_url_matches') is True
        and len(proof['rows']) == 2 and len(proof['review_receipts']) == 1
        and 'screening_terminal_error' not in proof and not proof.get('prepared_materials'))
    result, _, stale, review = _screening_source(None, envelope, payload, created,
        catalog={}, max_age=max_age, now=now, retained=True)
    _require(stale is True and review['needs_followup'] is False
        and review['decision'] == {'action': 'SCREENING', 'symbols': result['output']['symbols'], 'question': ''})
    from agent.neurobro_reply import screening_market_hold
    _require(not screening_market_hold(result['assistant_text'], result['output']['symbols']))
    return dict(review_sha256=proof['review_receipts'][0]['sha256'])


def _malformed_replacement_source(envelope, payload, created, *, max_age, now, retained=False):
    """Retire an expired, source-bound malformed replacement without accepting a coin."""
    from agent.neurobro_reply import ReplyIncomplete, parse_reply_for_payload, _TECHNICAL
    from .owner_source_protocol import NEW_OPERATION_SECONDS

    context = payload.get('context')
    proof = envelope.get('observation')
    if type(context) is not dict or type(proof) is not dict:
        return None
    rows, reviews = proof.get('rows'), proof.get('review_receipts')
    if (type(rows) is not list or len(rows) != 4 or type(reviews) is not list or len(reviews) != 2
            or proof.get('screening_ended_return') is None or not _finite(created) or not _finite(now)
            or not NEW_OPERATION_SECONDS + UNKNOWN_DISPATCH_GRACE_SECONDS < now - created <= 25 * 3600):
        return None
    reply = rows[-1].get('text') if type(rows[-1]) is dict else None
    if type(reply) is not str or _TECHNICAL.search(reply):
        return None
    try:
        parse_reply_for_payload(reply, payload)
    except ReplyIncomplete as error:
        if str(error) != MALFORMED_REASON:
            return None
    else:
        return None
    proof = _received_screening_shape(envelope, payload, created, max_age=max_age, now=now, retained=retained)
    key = _digest({name: payload[name] for name in ('operation', 'request_sha256')})[:16]
    _require(envelope['capture_name'] == 'received-analysis-observation-' + key + '-'
             + envelope['capture_sha256'] + '.json'
        and proof.get('room_initial_state') == 'BOUND' and proof['room_witness'].get('journal_url_matches') is True
        and proof.get('screening_ended_return_error') is None and 'screening_terminal_error' not in proof)
    ended = _screening_end_custody(proof, payload, created)
    value = ended['value']; chain = value['chain']
    _require(value['phase'] == 'FOLLOWUP_SENT' and 'gate_failure' not in value
        and ended['hook_source_sha256'] == SCREENING_FOLLOWUP_ENDED_RETURN_HOOK
        and type(chain) is list and len(chain) == 2
        and all(type(entry) is dict for entry in chain))
    outer, inner = chain
    reason = inner.get('reason')
    _require(outer.get('class') == 'OutcomeUnknown' and outer.get('reason') is None
        and inner.get('class') == 'ReplyIncomplete'
        and reason in ('NEUROBRO_CLARIFICATION_NO_PROGRESS', MALFORMED_REASON)
        and inner.get('message_sha256') == _sha(reason) and inner.get('message_characters') == len(reason))
    def stack(entry):
        frames = entry.get('frames')
        _require(type(frames) is list and 1 <= len(frames) <= 12
            and all(type(item) is dict and set(item) == {'file', 'function', 'line'}
                and type(item['line']) is int and item['line'] > 0 for item in frames))
        return [(item['file'], item['function']) for item in frames]
    _require(stack(outer) == [('/app/agent/native_browser_hook.py', '_ask'), ('/app/browser_runtime/dom.py', 'ask')])
    native = [('/app/browser_runtime/dom.py', 'ask'), ('/app/agent/native_browser_hook.py', 'delegated_answer'),
        ('/app/agent/native_browser_hook.py', 'review')]
    if reason == MALFORMED_REASON:
        native += [('/app/agent/neurobro_reply.py', name) for name in
            ('screening_interpretation', '_screening_json_choices', '_json_tail')]
    _require(stack(inner) == native)
    count = context.get('requested_count')
    excluded = set(context['excluded_symbols'])
    earlier = _screening_review(proof, payload, rows[:2], with_request=True, prior=True)
    final = _screening_review(proof, payload, rows, with_request=True)
    _require(count in (1,2) and earlier is not None and final is not None
        and _matches_rendered_screening_followup(payload, rows[:2], rows[2]['text'], count, earlier))
    previous_at = created
    receipt_hashes = []
    for is_final, (request, review) in enumerate((earlier, final)):
        picks = review['decision']['symbols']
        _require(review['decision']['action'] == 'SCREENING' and review['needs_followup'] is False
            and len(picks) == count and len(set(picks)) == count
            and all(type(coin) is str and re.fullmatch('[A-Z0-9]{2,18}USDT', coin) for coin in picks))
        if not is_final:
            _require(bool(set(picks) & excluded))
        elif reason == 'NEUROBRO_CLARIFICATION_NO_PROGRESS':
            _require(bool(set(picks) & excluded))
        else:
            _require(not (set(picks) & excluded))
        entries = [entry for entry in reviews if entry.get('value', {}).get('request_id') == request['request_id']]
        _require(len(entries) == 1)
        entry = entries[0]; v = entry['value']
        _require(v['model_operation']['operation_id'] == 'delegated-model:' + request['request_id']
            and previous_at <= v['model_operation']['updated_at'] <= v['observed_at'] <= value['at'])
        previous_at = v['observed_at']
        receipt_hashes.append(entry['sha256'])
    return dict(review_sha256s=receipt_hashes, ended_return_sha256=ended['sha256'])


def _unreadable_clarification_source(envelope, payload, created, *, max_age, now, retained=False):
    """Close only a completed, expired screening clarification whose native handler ended."""
    from agent.neurobro_reply import ReplyIncomplete, parse_reply_for_payload, screening_input_unreadable

    context = payload.get('context'); proof = envelope.get('observation')
    if type(context) is not dict or type(proof) is not dict:
        return None
    rows, reviews = proof.get('rows'), proof.get('review_receipts')
    if (type(rows) is not list or len(rows) not in (4, 6, 8) or type(reviews) is not list
            or len(reviews) != len(rows)//2 or proof.get('screening_ended_return') is None
            or not _finite(created) or not _finite(now)
            or type(max_age) is not int or not 30<=max_age<=300
            or not max(180,max_age)<now-created<=25*3600):
        return None
    final = rows[-1].get('text') if type(rows[-1]) is dict else None
    if type(final) is not str or not screening_input_unreadable(final):
        return None
    try:
        parse_reply_for_payload(final, payload)
    except ReplyIncomplete as exc:
        if str(exc) != UNREADABLE_CLARIFICATION_REASON:
            return None
    else:
        return None
    proof = _received_screening_shape(envelope, payload, created, max_age=max_age, now=now, retained=retained)
    key = _digest({name:payload[name] for name in ('operation','request_sha256')})[:16]
    _require(envelope['capture_name']=='received-analysis-observation-'+key+'-'+envelope['capture_sha256']+'.json'
        and proof.get('room_initial_state')=='BOUND' and proof['room_witness'].get('journal_url_matches') is True
        and proof.get('screening_ended_return_error') is None and 'screening_terminal_error' not in proof)
    ended = _screening_end_custody(proof,payload,created)
    value=ended['value'];chain=value['chain']; reason='NEUROBRO_CLARIFICATION_NO_PROGRESS'
    _require(value['phase']=='FOLLOWUP_SENT' and 'gate_failure' not in value
        and ended['hook_source_sha256']==SCREENING_FOLLOWUP_ENDED_RETURN_HOOK
        and type(chain) is list and len(chain)==2 and all(type(item)is dict for item in chain))
    outer,inner=chain
    _require(outer.get('class')=='OutcomeUnknown' and outer.get('reason') is None
        and inner.get('class')=='ReplyIncomplete' and inner.get('reason')==reason
        and inner.get('message_sha256')==_sha(reason) and inner.get('message_characters')==len(reason))
    def stack(entry):
        frames=entry.get('frames')
        _require(type(frames)is list and 1<=len(frames)<=12 and all(type(frame)is dict
            and set(frame)=={'file','function','line'} and type(frame['line'])is int and frame['line']>0 for frame in frames))
        return [(frame['file'],frame['function']) for frame in frames]
    _require(stack(outer)==[('/app/agent/native_browser_hook.py','_ask'),('/app/browser_runtime/dom.py','ask')]
        and stack(inner)==[('/app/browser_runtime/dom.py','ask'),
            ('/app/agent/native_browser_hook.py','delegated_answer'),('/app/agent/native_browser_hook.py','review')])
    count=context['requested_count'];excluded=set(context['excluded_symbols']);clock=created;hashes=[]
    for end in range(2,len(rows)+1,2):
        is_final=end==len(rows)
        matched=_screening_review(proof,payload,rows[:end],with_request=True,prior=not is_final)
        _require(matched is not None)
        request,answer=matched
        if not is_final:
            _require(_matches_rendered_screening_followup(payload,rows[:end],rows[end]['text'],count,matched))
        else:
            picks=answer['decision']['symbols']
            _require(answer['decision']['action']=='SCREENING' and answer['needs_followup'] is False
                and len(picks)==count and len(set(picks))==count and bool(set(picks)&excluded))
        bound=[entry for entry in reviews if entry.get('value',{}).get('request_id')==request['request_id']]
        _require(len(bound)==1)
        entry=bound[0]; mark=entry['value']
        _require(mark['model_operation']['operation_id']=='delegated-model:'+request['request_id']
            and clock<=mark['model_operation']['updated_at']<=mark['observed_at']<=value['at'])
        clock=mark['observed_at'];hashes.append(entry['sha256'])
    _require(len(set(hashes))==len(reviews))
    return dict(review_sha256s=hashes,ended_return_sha256=ended['sha256'])


def _rejected_mini_malformed_source(envelope, payload, created, *, max_age, now, retained=False):
    """Retire an expired malformed authored reply rejected before any follow-up."""
    from agent.neurobro_reply import ReplyIncomplete, _TECHNICAL, parse_reply_for_payload
    from .owner_source_protocol import NEW_OPERATION_SECONDS

    proof = envelope.get('observation')
    if type(proof) is not dict or not _finite(now) or not _finite(created):
        return None
    ended = proof.get('screening_ended_return')
    if type(ended) is not dict or type(ended.get('value')) is not dict:
        return None
    result = ended['value']
    chain = result.get('chain')
    rows = proof.get('rows')
    if (not NEW_OPERATION_SECONDS + UNKNOWN_DISPATCH_GRACE_SECONDS < now-created <= 25*3600
            or type(rows) is not list or len(rows) != 2 or proof.get('review_receipts') != []
            or type(chain) is not list or len(chain) != 2 or any(type(x) is not dict for x in chain)
            or chain[-1].get('reason') != REJECTED_MINI_REASON or result.get('phase') != 'INITIAL'
            or proof.get('room_initial_state') != 'BOUND'):
        return None
    reply = rows[1].get('text') if type(rows[1]) is dict else None
    if type(reply) is not str or not reply.strip() or _TECHNICAL.search(reply):
        return None
    try:
        parse_reply_for_payload(reply, payload)
    except ReplyIncomplete as error:
        if str(error) != MALFORMED_REASON:
            return None
    else:
        return None
    archived = envelope.get('retained_screening_mini_rejection') is not None
    proof = _received_screening_shape(envelope, payload, created, max_age=max_age, now=now,
        retained=retained or archived, allow_checkpointed_malformed=True)
    key = _digest({name: payload[name] for name in ('operation', 'request_sha256')})
    _require(envelope['capture_name'] == 'received-analysis-observation-' + key[:16] + '-'
        + envelope['capture_sha256'] + '.json'
        and proof['room_witness'].get('journal_url_matches') is True
        and proof.get('screening_ended_return_error') is None and 'screening_terminal_error' not in proof
        and (not proof.get('screening_history_search') or archived)
        and not proof.get('screening_review_identity')
        and result.get('accepted_reply_sha256') is None and result.get('followup_intent_sha256') == []
        and 'gate_failure' not in result)
    bound = _screening_end_custody(proof, payload, created)
    outer, inner = chain
    def stack(entry):
        frames = entry.get('frames')
        _require(type(frames) is list and 1 <= len(frames) <= 12
            and all(type(item) is dict and set(item) == {'file', 'function', 'line'}
                and type(item['line']) is int and item['line'] > 0 for item in frames))
        return [(item['file'], item['function']) for item in frames]
    hook, dom, client = '/app/agent/native_browser_hook.py', '/app/browser_runtime/dom.py', '/app/agent/dialogue_client.py'
    _require(outer.get('class') == 'OutcomeUnknown' and outer.get('reason') is None
        and inner.get('class') == 'DialogueError' and inner.get('message_sha256') == _sha(REJECTED_MINI_REASON)
        and inner.get('message_characters') == len(REJECTED_MINI_REASON)
        and stack(outer) == [(hook, '_ask'), (dom, 'ask')]
        and stack(inner) == [(dom, 'ask'), (hook, 'delegated_answer'), (hook, 'review'),
            (client, 'request'), (client, '_request')])
    return {'ended_return_sha256': bound['sha256']}


def _unusable_reason(kind):
    if kind == REJECTED_MINI_NOEXEC:
        return REJECTED_MINI_REASON
    if kind == UNREADABLE_CLARIFICATION_NOEXEC:
        return UNREADABLE_CLARIFICATION_REASON
    if kind == MALFORMED_NOEXEC:
        return MALFORMED_REASON
    if kind == ARCHIVED_APPROVAL_NOEXEC:
        return ARCHIVED_APPROVAL_REASON
    return AMBIGUOUS_REASON if kind == AMBIGUOUS_NOEXEC else RECEIVED_INELIGIBLE_REASON


def _unusable_screening_retry_at(db, operation, current, kind):
    return current + _no_progress_screening_backoff(db, operation, kind=kind,
        terminal=RECEIVED_INELIGIBLE_TERMINAL)


def _retire_unusable_screening(db, envelope, payload, before, evidence, *, kind, index, count,
        current, max_age, permitted):
    operation = payload['operation']; request_hash = payload['request_sha256']
    api, job, cycle = _ineligible_preimage(before, operation, request_hash)
    day = datetime.fromtimestamp(current, ZoneInfo('Asia/Jakarta')).date().isoformat()
    cycle_state, data = _noexec_cycle_disposition(before, index, count, day)
    preimage = _wire(before)
    db.execute('BEGIN IMMEDIATE')
    try:
        _require(permitted() is True and _snapshot(db, operation, cycle['id']) == before, 'RESEARCH_PAUSED')
        _screening_no_descendants(db, operation, cycle['id'], data['seen'])
        _require(_row(db, 'screening_response_recoveries', 'operation', operation) is None)
        retirement = dict(kind=kind, canonical_result=False, **evidence, max_age=max_age,
            preimage_sha256=_sha(preimage), retry_not_before=_unusable_screening_retry_at(db, operation, current, kind))
        raw = _wire({**envelope, 'retirement': retirement})
        db.execute('INSERT INTO screening_response_recoveries VALUES(?,?,?,?,?,?,?,?)',
            (operation, request_hash, _sha(raw), raw, preimage, 'NOEXEC', current, current))
        _require(db.execute('UPDATE api_requests SET state=?,failure_code=? '
            'WHERE operation=? AND state=? AND body_hash=? AND attempts=1 AND output IS NULL',
            (RECEIVED_INELIGIBLE_TERMINAL, _unusable_reason(kind), operation,
                api['state'], request_hash)).rowcount == 1)
        _require(db.execute("UPDATE robot_jobs SET state='REQUEST_REJECTED' WHERE operation=? AND state=?",
            (operation, job['state'])).rowcount == 1)
        _require(db.execute("UPDATE robot_cycles SET state=?,data=? WHERE id=? AND state=? AND data=?",
            (cycle_state, json.dumps(data), cycle['id'], cycle['state'], cycle['data'])).rowcount == 1)
        db.execute('COMMIT')
    except BaseException:
        if db.in_transaction:
            db.execute('ROLLBACK')
        raise
    return 'NOEXEC'


def _sealed_unusable_screening(db, journal, body, request_hash):
    envelope = json.loads(journal['proof']); before = json.loads(journal['preimage'])
    operation = body['operation']; retirement = envelope['retirement']
    kind = retirement['kind']
    fields = {AMBIGUOUS_NOEXEC: {'review_sha256', 'ended_return_sha256'},
        ARCHIVED_APPROVAL_NOEXEC: {'review_sha256'}, EXCLUDED_NOEXEC: {'selected_symbols'},
        MALFORMED_NOEXEC: {'review_sha256s', 'ended_return_sha256'},
        UNREADABLE_CLARIFICATION_NOEXEC: {'review_sha256s', 'ended_return_sha256'},
        REJECTED_MINI_NOEXEC: {'ended_return_sha256'}}.get(kind, set())
    _require(set(retirement) == fields | {'kind', 'canonical_result', 'max_age', 'preimage_sha256', 'retry_not_before'}
        and kind in (EXCLUDED_NOEXEC, AMBIGUOUS_NOEXEC, ARCHIVED_APPROVAL_NOEXEC, MALFORMED_NOEXEC, UNREADABLE_CLARIFICATION_NOEXEC, REJECTED_MINI_NOEXEC) and retirement['canonical_result'] is False
        and retirement['preimage_sha256'] == _sha(journal['preimage'])
        and journal['phase'] == 'NOEXEC' and journal['request_sha256'] == request_hash
        and journal['proof_sha256'] == _sha(journal['proof'])
        and _finite(journal['created']) and journal['created'] == journal['updated']
        and retirement['retry_not_before'] == _unusable_screening_retry_at(db, operation, journal['created'], kind))
    api, job, cycle = _ineligible_preimage(before, operation, request_hash)
    validate = {AMBIGUOUS_NOEXEC: _ambiguous_screening_source, EXCLUDED_NOEXEC: _excluded_screening_source,
        ARCHIVED_APPROVAL_NOEXEC: _archived_approval_source, MALFORMED_NOEXEC: _malformed_replacement_source,
        UNREADABLE_CLARIFICATION_NOEXEC: _unreadable_clarification_source,
        REJECTED_MINI_NOEXEC: _rejected_mini_malformed_source}[kind]
    evidence = validate(envelope, {**body, 'request_sha256': request_hash}, api['created'],
        max_age=retirement['max_age'], now=journal['created'], retained=True)
    if kind == EXCLUDED_NOEXEC:
        evidence = {'selected_symbols': evidence}
    reason = _unusable_reason(kind)
    _require(evidence is not None and evidence == {key: retirement[key] for key in fields}
        and _row(db, 'api_requests', 'operation', operation) == {**api,
            'state': RECEIVED_INELIGIBLE_TERMINAL, 'failure_code': reason}
        and _row(db, 'robot_jobs', 'operation', operation) == {**job, 'state': 'REQUEST_REJECTED'}
        and _row(db, 'research_browser_requests', 'operation', operation) == before['research_browser_requests']
        and (current_cycle := _row(db, 'robot_cycles', 'id', cycle['id'])) is not None
        and all(current_cycle[name] == cycle[name] for name in ('id', 'day', 'entry_epoch'))
        and _row(db, 'research_browser_responses', 'operation', operation) is None
        and not db.execute('SELECT 1 FROM order_intents WHERE id=? OR candidate_id=?',
            (operation, operation)).fetchone())
    return before, retirement


def _native_screening_receipt(provider, operation, result, received, cached):
    from .research_provider import response_output_text
    receipt = _row(provider.db, 'research_browser_responses', 'operation', operation)
    _require(receipt is not None and receipt['response_id'] == result['response_id']
        and receipt['output_sha256'] == _sha(cached) and receipt['assistant_text'] == result['assistant_text']
        and receipt['assistant_sha256'] == _sha(result['assistant_text'])
        and receipt['chart_evidence'] == response_output_text([]) and receipt['received_at'] == received
        and receipt['chart_max_age'] == provider.chart_max_age)
    return receipt


def completed_screening_market_hold(db, operation):
    """Recognize an accepted all-HOLD response for NO-SEND review, never execute it."""
    from agent.neurobro_reply import parse_reply_for_payload, screening_market_hold
    try:
        body, request_hash, match = stored_screening_request(db, operation)
        api = _row(db, 'api_requests', 'operation', operation)
        receipt = _row(db, 'research_browser_responses', 'operation', operation)
        if (api['state'] != 'COMPLETE' or api['attempts'] != 1 or api['idempotency'] is not None
                or api['failure_code'] is not None or receipt is None
                or receipt['assistant_sha256'] != _sha(receipt['assistant_text'])):
            return False
        from .owner_source_protocol import read_screening_interpretation
        output = read_screening_interpretation(db, receipt['assistant_text'], body)
        if output is None:
            output = parse_reply_for_payload(receipt['assistant_text'], body)
        if len(output['symbols']) != int(match[4]):
            return False
        encoded = json.dumps({'symbols': output['symbols']})
        return (api['body_hash'] == request_hash and api['output'] == encoded
            and receipt['output_sha256'] == _sha(encoded)
            and screening_market_hold(receipt['assistant_text'], output['symbols']))
    except Exception:
        return False


def recover_received_screening(provider, envelope, *, catalog, max_age, now=None, permitted=lambda: True):
    """Seal evidence before native recording, then resume exactly one saved job."""
    db = provider.db; current = time.time() if now is None else now
    _require(not db.in_transaction and _finite(current) and current > 0 and permitted() is True)
    _require(type(envelope) is dict)
    operation = envelope.get('operation')
    body, request_hash, match = stored_screening_request(db, operation)
    index = int(match[3]); count = int(match[4]); cycle_id = operation.rsplit(':screening:', 1)[0]
    payload = {**body, 'request_sha256': request_hash}
    before = _snapshot(db, operation, cycle_id)
    db.execute(RECEIVED_SCHEMA)
    journal = _row(db, 'screening_response_recoveries', 'operation', operation)
    if journal is not None:
        _require(journal['request_sha256'] == request_hash and journal['proof_sha256'] == _sha(journal['proof']))
        if journal['phase'] in ('RESUME_CACHED', 'NOEXEC'):
            retirement_kind = json.loads(journal['proof']).get('retirement', {}).get('kind')
            if retirement_kind == PROVIDER_ERROR_NOEXEC:
                _sealed_provider_error(db, journal, body, request_hash)
            elif retirement_kind == ENDED_NOEXEC:
                _sealed_ended_screening(db, journal, body, request_hash)
            elif retirement_kind == DUPLICATE_NOEXEC:
                _sealed_duplicate_screening(db, journal, body, request_hash)
            elif retirement_kind == INELIGIBLE_NOEXEC:
                _sealed_ineligible_screening(db, journal, body, request_hash)
            elif retirement_kind in (EXCLUDED_NOEXEC, AMBIGUOUS_NOEXEC, ARCHIVED_APPROVAL_NOEXEC, MALFORMED_NOEXEC, UNREADABLE_CLARIFICATION_NOEXEC, REJECTED_MINI_NOEXEC):
                _sealed_unusable_screening(db, journal, body, request_hash)
            elif retirement_kind == UNKNOWN_NOEXEC:
                _require(envelope.get('request_sha256') == request_hash)
                _sealed_unknown_screening(db, journal, body, request_hash, match)
            return journal['phase']
        _require(journal['phase'] == 'PREPARED')
        envelope = json.loads(journal['proof']); before = json.loads(journal['preimage'])
    api, job, request, old_receipt, cycle, settings = (before[name] for name in (
        'api_requests', 'robot_jobs', 'research_browser_requests', 'research_browser_responses', 'robot_cycles', 'robot_settings'))
    accepted_hold = api is not None and completed_screening_market_hold(db, operation)
    classified_error = _preclassified_provider_error(api, job, cycle)
    _require(all(value is not None for value in (api, job, request, cycle, settings))
        and settings['enabled'] == 1 and type(api['attempts']) is int and api['attempts'] == 1
        and api['idempotency'] is None and (api['output'] is None or accepted_hold)
        and (api['state'] in ('PENDING', 'NEEDS_REVIEW') or accepted_hold or classified_error)
        and (classified_error or api['failure_code'] in (None, 'NEUROBRO_BROWSER_OUTCOME_UNKNOWN', 'LOCAL_PROCESSING_FAILED'))
        and job['cycle'] == cycle_id and job['kind'] == 'SCREENING' and job['symbol'] is None and job['risk_target'] is None
        and (classified_error or job['state'] in ('PENDING', 'NEEDS_REVIEW')) and cycle['state'] in ('ACTIVE', 'NEEDS_REVIEW')
        and cycle['day'] == match[1] and cycle['entry_epoch'] == int(match[2]))
    data = json.loads(cycle['data'])
    _require(type(data) is dict and data.get('queue') == [] and type(data.get('screen')) is int
        and data['screen'] == index - 1 and type(data.get('replacements')) is int and data['replacements'] >= 0
        and type(data.get('seen')) is list and type(data.get('round_symbols')) is list)
    if index and not _exposure_only_screening(body['context']):
        _require(set(data['seen']) <= set(body['context']['excluded_symbols']))
    _require(not classified_error or 'screening_terminal_error' in envelope.get('observation', {}))
    if envelope.get('retained_screening_approval') is True:
        _require(journal is None and not accepted_hold and not classified_error and old_receipt is None)
        evidence = _archived_approval_source(envelope, payload, api['created'], max_age=max_age, now=current)
        return _retire_unusable_screening(db, envelope, payload, before, evidence,
            kind=ARCHIVED_APPROVAL_NOEXEC, index=index, count=count, current=current, max_age=max_age,
            permitted=permitted)
    if journal is None and envelope.get('retained_screening_end') is True:
        # A reloaded room can lose the visible turn. Retained proof only grants
        # an expired research retirement, never resume or canonical output.
        return _retire_ended_screening(provider, envelope, payload, before, index=index,
            count=count, current=current, max_age=max_age, permitted=permitted, retained=True)
    history = envelope.get('observation', {}).get('screening_history_search')
    if journal is None and type(history) is dict and history.get('outcome') in UNKNOWN_HISTORY_OUTCOMES:
        return _retire_unknown_screening(provider, envelope, payload, before, match,
            current=current, permitted=permitted)
    if journal is None and 'screening_terminal_error' in envelope.get('observation', {}):
        return _retire_provider_error(provider, envelope, payload, before, index=index,
            count=count, current=current, max_age=max_age, permitted=permitted)
    if journal is None and not accepted_hold and old_receipt is None:
        rejected_mini = _rejected_mini_malformed_source(envelope, payload, api['created'],
            max_age=max_age, now=current)
        if rejected_mini is not None:
            return _retire_unusable_screening(db, envelope, payload, before, rejected_mini,
                kind=REJECTED_MINI_NOEXEC, index=index, count=count, current=current,
                max_age=max_age, permitted=permitted)
        unreadable = _unreadable_clarification_source(envelope, payload, api['created'], max_age=max_age, now=current)
        if unreadable is not None:
            return _retire_unusable_screening(db, envelope, payload, before, unreadable,
                kind=UNREADABLE_CLARIFICATION_NOEXEC, index=index, count=count, current=current,
                max_age=max_age, permitted=permitted)
        malformed = _malformed_replacement_source(envelope, payload, api['created'], max_age=max_age, now=current)
        if malformed is not None:
            return _retire_unusable_screening(db, envelope, payload, before, malformed, kind=MALFORMED_NOEXEC,
                index=index, count=count, current=current, max_age=max_age, permitted=permitted)
        ambiguous = _ambiguous_screening_source(envelope, payload, api['created'], max_age=max_age, now=current)
        if ambiguous is not None:
            return _retire_unusable_screening(db, envelope, payload, before, ambiguous, kind=AMBIGUOUS_NOEXEC,
                index=index, count=count, current=current, max_age=max_age, permitted=permitted)
        selected = _excluded_screening_source(envelope, payload, api['created'], max_age=max_age, now=current)
        if selected is not None:
            return _retire_unusable_screening(db, envelope, payload, before, {'selected_symbols': selected},
                kind=EXCLUDED_NOEXEC, index=index, count=count, current=current, max_age=max_age, permitted=permitted)
    if journal is None and 'duplicate_screening_rows' in envelope.get('observation', {}):
        return _retire_duplicate_screening(provider, envelope, payload, before, index=index,
            count=count, current=current, catalog=catalog() if callable(catalog) else catalog,
            max_age=max_age, permitted=permitted)
    ended = envelope.get('observation', {}).get('screening_ended_return')
    rows = envelope.get('observation', {}).get('rows', [])
    reviews = envelope.get('observation', {}).get('review_receipts', [])
    if (journal is None and type(ended) is dict and type(ended.get('value')) is dict
            and ended['value'].get('accepted_reply_sha256') is None
            and ended['value'].get('phase') in ('INITIAL', 'FOLLOWUP_SENT')
            and type(rows) is list and type(reviews) is list and len(rows) >= 2
            and (len(reviews) == len(rows) // 2 - 1
                or len(rows) == 2 and len(reviews) == 1 and ended['value']['phase'] == 'INITIAL')):
        proof = _received_screening_shape(envelope, payload, api['created'],
            max_age=max_age, now=current)
        try:
            ended_return = _ended_screening_return(proof, payload, api['created'], max_age=max_age)
        except Review as error:
            if str(error) != 'SCREENING_RESPONSE_RECOVERY_UNVERIFIED':
                raise
            # A retained timeout is not proof that interpretation ended before
            # another Send. Positive received custody still follows the normal
            # source-bound Mini approval path; never infer NOT_SENT or replay.
            pass
        else:
            # A fresh complete reply after a transient status read can still
            # follow the ordinary bound review. Expired replies cannot trade.
            if (ended_return['chain'][1]['reason'] != HUMAN_GATE_READ_TIMEOUT
                    or current - api['created'] > max_age
                    or datetime.fromtimestamp(current, ZoneInfo('Asia/Jakarta')).date().isoformat() != cycle['day']):
                return _retire_ended_screening(provider, envelope, payload, before, index=index,
                    count=count, current=current, max_age=max_age, permitted=permitted)
    if callable(catalog):
        catalog = catalog()
    if journal is None and not accepted_hold and old_receipt is None:
        retired = _retire_ineligible_screening(provider, envelope, payload, before, index=index,
            count=count, current=current, catalog=catalog, max_age=max_age, permitted=permitted)
        if retired is not None:
            return retired
    result, received, stale = validate_received_screening(provider, envelope, payload, api['created'],
        catalog=catalog, max_age=max_age, now=current, retained=journal is not None)
    interpretation = _received_interpretation_proof(envelope['observation'], payload)
    if interpretation is not None:
        result['screening_interpretation'] = interpretation
    cached = canonical_output(result['output'], body['output_schema'], catalog)
    from agent.neurobro_reply import screening_market_hold
    held = screening_market_hold(result['assistant_text'], result['output']['symbols'])
    _require(not accepted_hold or held)
    if old_receipt is not None:
        # The native recorder may already have retained the exact raw response
        # before its final parsing/COMPLETE commit. Keep that real receipt clock.
        previous_received = old_receipt.get('received_at')
        _require(_finite(previous_received) and api['created'] <= previous_received <= received)
        _native_screening_receipt(provider, operation, result, previous_received, cached)
        received = previous_received
    if journal is None:
        raw = _wire(envelope)
        db.execute('INSERT INTO screening_response_recoveries VALUES(?,?,?,?,?,?,?,?)',
            (operation, request_hash, _sha(raw), raw, _wire(before), 'PREPARED', current, current))
    _require(permitted() is True, 'RESEARCH_PAUSED')
    native_api = _row(db, 'api_requests', 'operation', operation)
    if native_api == api and not accepted_hold:
        provider._record_browser_response(operation, body, request_hash, result, body['output_schema'],
            lambda value: selections(value, catalog, count), body['context'], catalog=catalog,
            received_at=received, recovery=True)
    else:
        _require((journal is not None or accepted_hold)
            and native_api == {**api, 'state': 'COMPLETE', 'output': cached, 'failure_code': None})
    receipt = _native_screening_receipt(provider, operation, result, received, cached)
    db.execute('BEGIN IMMEDIATE')
    try:
        _require(permitted() is True, 'RESEARCH_PAUSED')
        after = _snapshot(db, operation, cycle_id)
        _require(all(after[name] == before[name] for name in ('research_browser_requests', 'robot_jobs', 'robot_cycles', 'robot_settings'))
            and after['research_browser_responses'] == receipt
            and after['api_requests'] == {**api, 'state': 'COMPLETE', 'output': cached, 'failure_code': None})
        if stale or held:
            data['screen'] = index
            data['replacement_due'] = count
            if index:
                data['replacements'] += 1
            if held:
                data['seen'] = list(dict.fromkeys(data['seen'] + result['output']['symbols']))
                data['queue'] = []; data['round_symbols'] = []; data['replacement_due'] = count
            _require(db.execute('UPDATE api_requests SET state=?,output=NULL,failure_code=? WHERE operation=? AND state=\'COMPLETE\' AND output=?',
                (RECEIVED_HOLD_TERMINAL if held else RECEIVED_TERMINAL,
                 RECEIVED_HOLD_REASON if held else RECEIVED_REASON, operation, cached)).rowcount == 1)
            _require(db.execute('UPDATE robot_jobs SET state=\'COMPLETE\' WHERE operation=? AND state=?', (operation, job['state'])).rowcount == 1)
            _require(db.execute('UPDATE robot_cycles SET state=\'ACTIVE\',data=? WHERE id=? AND state=? AND data=?',
                (json.dumps(data), cycle_id, cycle['state'], cycle['data'])).rowcount == 1)
            phase = 'NOEXEC'
        else:
            _require(db.execute('UPDATE robot_jobs SET state=\'PENDING\' WHERE operation=? AND state=?', (operation, job['state'])).rowcount == 1)
            _require(db.execute('UPDATE robot_cycles SET state=\'ACTIVE\' WHERE id=? AND state=? AND data=?',
                (cycle_id, cycle['state'], cycle['data'])).rowcount == 1)
            phase = 'RESUME_CACHED'
        _require(db.execute('UPDATE screening_response_recoveries SET phase=?,updated=? WHERE operation=? AND phase=\'PREPARED\'',
            (phase, current, operation)).rowcount == 1)
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK')
        raise
    return phase


def received_screening_replacement_due(db, cycle_id, data, *, _cycle=None):
    """Only a sealed non-executable or market-HOLD screening requests a new round."""
    due = data.get('replacement_due')
    index = data.get('screen')
    if (type(due) is not int or due not in (1, 2) or type(index) is not int
            or index < 0 or data.get('queue') != []):
        return 0
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='screening_response_recoveries'").fetchone():
        return 0
    operation = cycle_id + ':screening:' + str(index) + ':' + str(due)
    try:
        journal = (_row(db, 'screening_response_recoveries', 'operation',
            operation + COMPLETED_STALE_AUDIT_SUFFIX)
            or _row(db, 'screening_response_recoveries', 'operation', operation))
        if journal is None or journal['phase'] != 'NOEXEC' or journal['proof_sha256'] != _sha(journal['proof']):
            return 0
        body, request_hash, match = stored_screening_request(db, operation)
        before = json.loads(journal['preimage']); envelope = json.loads(journal['proof'])
        if envelope.get('kind') == COMPLETED_STALE_NOEXEC:
            expected = _sealed_completed_stale_screening(db, journal, _cycle=_cycle)
            _require(expected == data)
            return due
        retirement_kind = envelope.get('retirement', {}).get('kind')
        if retirement_kind == UNKNOWN_NOEXEC:
            before, retirement = _sealed_unknown_screening(db, journal, body, request_hash, match)
            current = time.time()
            _require(_finite(current) and current >= journal['created'])
            day = datetime.fromtimestamp(journal['created'], ZoneInfo('Asia/Jakarta')).date().isoformat()
            state, expected_data = _noexec_cycle_disposition(before, index, due, day)
            cycle = _row(db, 'robot_cycles', 'id', cycle_id) if _cycle is None else _cycle
            _require(state == 'ACTIVE' and cycle['state'] == state and data == expected_data
                and json.loads(cycle['data']) == data)
            return due if current >= retirement['retry_not_before'] else 0
        if retirement_kind == PROVIDER_ERROR_NOEXEC:
            before, envelope = _sealed_provider_error(db, journal, body, request_hash)
            expected_data = _provider_error_cycle_data(before, index=index, count=due)
            cycle = _row(db, 'robot_cycles', 'id', cycle_id) if _cycle is None else _cycle
            _require(data == expected_data and json.loads(cycle['data']) == data and cycle['state'] == 'ACTIVE')
            current = time.time()
            _require(_finite(current) and current >= journal['created'])
            return due if current >= envelope['retirement']['retry_not_before'] else 0
        if retirement_kind == INELIGIBLE_NOEXEC:
            before, envelope = _sealed_ineligible_screening(db, journal, body, request_hash)
            expected_data = _ineligible_cycle_data(before, index=index, count=due,
                missing=envelope['retirement']['missing_symbols'])
            cycle = _row(db, 'robot_cycles', 'id', cycle_id) if _cycle is None else _cycle
            _require(data == expected_data and json.loads(cycle['data']) == data and cycle['state'] == 'ACTIVE')
            return due
        if retirement_kind in (EXCLUDED_NOEXEC, AMBIGUOUS_NOEXEC, ARCHIVED_APPROVAL_NOEXEC, MALFORMED_NOEXEC, UNREADABLE_CLARIFICATION_NOEXEC, REJECTED_MINI_NOEXEC):
            before, retirement = _sealed_unusable_screening(db, journal, body, request_hash)
            current = time.time()
            _require(_finite(current) and current >= journal['created'])
            day = datetime.fromtimestamp(current, ZoneInfo('Asia/Jakarta')).date().isoformat()
            state, expected_data = _noexec_cycle_disposition(before, index, due, day)
            cycle = _row(db, 'robot_cycles', 'id', cycle_id) if _cycle is None else _cycle
            _require(state == 'ACTIVE' and cycle['state'] == state and data == expected_data
                and json.loads(cycle['data']) == data)
            return due if current >= retirement['retry_not_before'] else 0
        if retirement_kind in (ENDED_NOEXEC, DUPLICATE_NOEXEC):
            before, envelope = (_sealed_ended_screening(db, journal, body, request_hash)
                if retirement_kind == ENDED_NOEXEC else _sealed_duplicate_screening(db, journal, body, request_hash))
            original_data = json.loads(before['robot_cycles']['data'])
            expected_data = {**original_data, 'screen': index, 'replacement_due': due}
            if index: expected_data['replacements'] += 1
            cycle = _row(db, 'robot_cycles', 'id', cycle_id) if _cycle is None else _cycle
            _require(data == expected_data and json.loads(cycle['data']) == data and cycle['state'] == 'ACTIVE')
            return due if time.time() >= envelope['retirement'].get('retry_not_before', 0) else 0
        api = _row(db, 'api_requests', 'operation', operation); job = _row(db, 'robot_jobs', 'operation', operation)
        cycle = _row(db, 'robot_cycles', 'id', cycle_id) if _cycle is None else _cycle
        receipt = _row(db, 'research_browser_responses', 'operation', operation)
        proof = envelope['observation']; final = proof['rows'][-1]
        original_data = json.loads(before['robot_cycles']['data'])
        held = api['state'] == RECEIVED_HOLD_TERMINAL and api['failure_code'] == RECEIVED_HOLD_REASON
        expected_data = {**original_data, 'screen': index, 'replacement_due': due}
        if index:
            expected_data['replacements'] += 1
        if held:
            from agent.neurobro_reply import screening_market_hold
            output, review = _reviewed_screening_output(proof,
                {**body, 'request_sha256': request_hash}, proof['rows'])
            _require(screening_market_hold(final['text'], output['symbols']) and review is not None
                and review['needs_followup'] is False and review['decision']['question'] == ''
                and (review['decision'] == {'action': 'SCREENING', 'symbols': output['symbols'], 'question': ''}
                    or review['decision']['action'] == 'HOLD'
                    and review['decision']['symbols'] in ([], output['symbols'])))
            expected_data.update(seen=list(dict.fromkeys(original_data['seen'] + output['symbols'])),
                round_symbols=[])
        _require(journal['request_sha256'] == request_hash and envelope['request_sha256'] == request_hash
            and envelope['observation_sha256'] == _sha(_wire(proof)) and proof['payload_sha256'] == _digest({**body, 'request_sha256': request_hash})
            and data == expected_data and json.loads(cycle['data']) == data and cycle['state'] == 'ACTIVE'
            and api == {**before['api_requests'],
                'state': RECEIVED_HOLD_TERMINAL if held else RECEIVED_TERMINAL, 'output': None,
                'failure_code': RECEIVED_HOLD_REASON if held else RECEIVED_REASON}
            and job == {**before['robot_jobs'], 'state': 'COMPLETE'} and job['cycle'] == cycle_id
            and receipt is not None and receipt['assistant_text'] == final['text']
            and receipt['assistant_sha256'] == _sha(final['text'])
            and receipt['response_id'] == 'dom-' + _sha(proof['room']['url'] + '\n' + body['marker'] + '\n' + final['text'])
            and receipt['received_at'] == (before['research_browser_responses']['received_at']
                if before['research_browser_responses'] is not None else proof['finished_at']))
        return due
    except (Review, KeyError, TypeError, ValueError):
        return 0


def _completed_stale_screening_source(db, before, *, now, max_age):
    """Validate an expired accepted reply, without another browser/model call."""
    from .research_provider import source_evidence, BROWSER_SOURCE
    api, job, request, receipt, cycle, settings = (before[name] for name in (
        'api_requests', 'robot_jobs', 'research_browser_requests',
        'research_browser_responses', 'robot_cycles', 'robot_settings'))
    _require(all(value is not None for value in (api, job, request, receipt, cycle, settings)))
    body, request_hash, match = stored_screening_request(db, api['operation'])
    count = int(match[4]); index = int(match[3]); data = json.loads(cycle['data'])
    _require(cycle['id'] == api['operation'].rsplit(':screening:', 1)[0]
        and cycle['day'] == match[1] and cycle['entry_epoch'] == int(match[2])
        and job['operation'] == api['operation'] and job['cycle'] == cycle['id']
        and job['kind'] == 'SCREENING' and job['symbol'] is None and job['risk_target'] is None
        and ((job['state'], cycle['state']) == ('COMPLETE', 'COMPLETE')
            and data.get('screen') == index and data.get('replacements') == index
            or (job['state'], cycle['state']) == ('PENDING', 'ACTIVE')
            and data.get('screen') == index - 1 and data.get('replacements') == max(0, index - 1))
        and type(data.get('target')) is int and count <= data['target'] <= 2
        and data.get('queue') == [] and type(data.get('round_symbols')) is list
        and type(data.get('seen')) is list and len(data['seen']) == len(set(data['seen']))
        and all(type(symbol) is str and re.fullmatch('[A-Z0-9]{2,18}USDT', symbol)
            for symbol in data['seen'] + data['round_symbols'])
        and (job['state'] == 'PENDING' or data['round_symbols'] == [])
        and api['state'] == 'COMPLETE' and api['failure_code'] is None
        and type(api['attempts']) is int and api['attempts'] == 1 and api['idempotency'] is None
        and type(settings['enabled']) is int and settings['enabled'] == 1
        and type(max_age) is int and 30 <= max_age <= 300
        and _finite(now) and _finite(api['created']) and _finite(receipt['received_at'])
        and 0 < api['created'] <= receipt['received_at'] <= now
        and now - api['created'] > max_age)
    if 'replacement_due' in data:
        # A new screening can complete before its coordinator consumes the
        # previous round's due flag. Revalidate that exact predecessor against
        # this retained preimage even after a later retirement advances it.
        previous = {**data, 'screen': index - 1, 'replacements': max(0, index - 1)}
        predecessor = {**cycle, 'state': 'ACTIVE', 'data': json.dumps(previous)}
        _require(index > 0 and type(data['replacement_due']) is int
            and data['replacement_due'] in (1, 2)
            and received_screening_replacement_due(db, cycle['id'], previous,
                _cycle=predecessor) == data['replacement_due'])
    output = json.loads(api['output'])
    catalog = {symbol: {} for symbol in output.get('symbols', [])} if type(output) is dict else {}
    _require(canonical_output(output, body['output_schema'], catalog) == api['output'])
    new_scope = index > 0 and _exposure_only_screening(body['context'])
    seen = set(data['seen'])
    _require((new_scope or not set(output['symbols']) & seen)
        and (index == 0 or not set(output['symbols']) & set(body['context']['excluded_symbols'])))
    # For the new scope a duplicate can be part of the signed selection.
    # Its completed analysis belongs to an older job, never to this request.
    for symbol in (s for s in output['symbols'] if not new_scope or s not in seen):
        _require(not db.execute('SELECT 1 FROM robot_candidates WHERE cycle=? AND symbol=? LIMIT 1',
                (cycle['id'], symbol)).fetchone()
            and not db.execute('SELECT 1 FROM robot_jobs WHERE cycle=? AND kind=\'ANALYSIS\' AND symbol=? LIMIT 1',
                (cycle['id'], symbol)).fetchone()
            and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=? LIMIT 1',
                (cycle['id'] + ':analysis-v9:' + symbol,)).fetchone())
    evidence = source_evidence(db, api['operation'])
    _require(evidence.get('source_type') == BROWSER_SOURCE
        and type(evidence.get('provider_evidence_sha256')) is str
        and re.fullmatch('[a-f0-9]{64}', evidence['provider_evidence_sha256']) is not None
        and request == _row(db, 'research_browser_requests', 'operation', api['operation'])
        and receipt == _row(db, 'research_browser_responses', 'operation', api['operation']))
    held = completed_screening_market_hold(db, api['operation'])
    expected = {**data, 'screen': index, 'round_symbols': [],
        'replacements': index, 'replacement_due': count}
    if held:
        expected['seen'] = list(dict.fromkeys(data['seen'] + output['symbols']))
    return request_hash, evidence, expected


def _completed_stale_recovery_schema(db):
    expected = [('operation', 'TEXT', 0, 1), ('request_sha256', 'TEXT', 1, 0),
        ('proof_sha256', 'TEXT', 1, 0), ('proof', 'TEXT', 1, 0),
        ('preimage', 'TEXT', 1, 0), ('phase', 'TEXT', 1, 0),
        ('created', 'REAL', 1, 0), ('updated', 'REAL', 1, 0)]
    _require([(row['name'], row['type'], row['notnull'], row['pk'])
        for row in db.execute('PRAGMA table_info(screening_response_recoveries)')] == expected)


def _completed_stale_primary_recovery(db, primary, before):
    """Validate a prior RESUME_CACHED seal without overwriting its history."""
    if primary is None:
        return None
    api = before['api_requests']; job = before['robot_jobs']
    _require(primary['operation'] == api['operation'] and primary['phase'] == 'RESUME_CACHED'
        and primary['request_sha256'] == api['body_hash']
        and primary['proof_sha256'] == _sha(primary['proof'])
        and _finite(primary['created']) and _finite(primary['updated'])
        and primary['created'] <= primary['updated'])
    original = json.loads(primary['preimage']); envelope = json.loads(primary['proof'])
    old_api = original['api_requests']; old_job = original['robot_jobs']; old_cycle = original['robot_cycles']
    body, request_hash, match = stored_screening_request(db, api['operation'])
    _require(old_api['state'] in ('PENDING', 'NEEDS_REVIEW') and old_api['output'] is None
        and old_job['state'] in ('PENDING', 'NEEDS_REVIEW')
        and old_cycle['state'] in ('ACTIVE', 'NEEDS_REVIEW')
        and api == {**old_api, 'state': 'COMPLETE', 'output': api['output'], 'failure_code': None}
        and job == {**old_job, 'state': job['state']}
        and original['research_browser_requests'] == before['research_browser_requests'])
    output = json.loads(api['output']); catalog = {symbol: {} for symbol in output['symbols']}
    # This validates the genuine archived browser/Mini approval, not merely a
    # self-consistent journal hash. Final approvals require no provider object.
    result, received, stale = validate_received_screening(None, envelope,
        {**body, 'request_sha256': request_hash}, api['created'], catalog=catalog,
        max_age=before['research_browser_responses']['chart_max_age'],
        now=primary['updated'], retained=True)
    from agent.neurobro_reply import screening_market_hold
    _require(not stale and not screening_market_hold(result['assistant_text'], output['symbols'])
        and canonical_output(result['output'], body['output_schema'], catalog) == api['output'])
    receipt = before['research_browser_responses']; retained = original['research_browser_responses']
    _require(receipt['assistant_text'] == result['assistant_text']
        and receipt['response_id'] == result['response_id']
        and receipt['output_sha256'] == _sha(api['output'])
        and receipt['received_at'] == (retained['received_at'] if retained is not None else received)
        and (retained is None or retained == receipt))
    old_data = json.loads(old_cycle['data']); data = json.loads(before['robot_cycles']['data'])
    index = int(match[3])
    _require(old_cycle['id'] == before['robot_cycles']['id']
        and all(old_cycle[name] == before['robot_cycles'][name] for name in ('day', 'entry_epoch'))
        and old_data['screen'] == index - 1
        and (data == old_data if job['state'] == 'PENDING' else data == {**old_data,
            'screen': index, 'replacements': old_data['replacements'] + bool(index),
            'queue': [], 'round_symbols': []}))
    return _sha(_wire(primary))


def _sealed_completed_stale_screening(db, journal, *, _cycle=None):
    """Recheck the append-only seal and unchanged original source after restart."""
    _completed_stale_recovery_schema(db)
    before = json.loads(journal['preimage']); proof = json.loads(journal['proof'])
    _require(type(proof) is dict and set(proof) == {'kind', 'operation', 'request_sha256',
        'preimage_sha256', 'source_evidence', 'max_age', 'market_hold', 'primary_recovery_sha256'}
        and proof['kind'] == COMPLETED_STALE_NOEXEC and journal['phase'] == 'NOEXEC'
        and journal['operation'] in (proof['operation'], proof['operation'] + COMPLETED_STALE_AUDIT_SUFFIX)
        and proof['operation'] == before['api_requests']['operation']
        and proof['request_sha256'] == journal['request_sha256']
        and proof['preimage_sha256'] == _sha(journal['preimage'])
        and journal['proof_sha256'] == _sha(journal['proof'])
        and journal['created'] == journal['updated']
        and type(proof['market_hold']) is bool
        and proof['market_hold'] == completed_screening_market_hold(db, proof['operation']))
    primary = (_row(db, 'screening_response_recoveries', 'operation', proof['operation'])
        if journal['operation'] != proof['operation'] else None)
    _require((journal['operation'] == proof['operation']) == (proof['primary_recovery_sha256'] is None)
        and _completed_stale_primary_recovery(db, primary, before) == proof['primary_recovery_sha256'])
    request_hash, evidence, expected_data = _completed_stale_screening_source(db, before,
        now=journal['created'], max_age=proof['max_age'])
    _require(request_hash == journal['request_sha256'] and evidence == proof['source_evidence'])
    after = _snapshot(db, proof['operation'], before['robot_cycles']['id'])
    retained_cycle = after['robot_cycles'] if _cycle is None else _cycle
    _require(all(after[name] == before[name] for name in
        ('api_requests', 'research_browser_requests', 'research_browser_responses'))
        and after['robot_jobs'] == {**before['robot_jobs'], 'state': 'COMPLETE'}
        and retained_cycle == {**before['robot_cycles'],
            'state': 'ACTIVE', 'data': json.dumps(expected_data)})
    return expected_data


def _completed_stale_no_other_pending(db, operation):
    _require(not db.execute("SELECT 1 FROM api_requests WHERE operation!=? "
        "AND operation NOT LIKE 'post-trade-evaluation:%' AND state IN ('PENDING','NEEDS_REVIEW') LIMIT 1",
        (operation,)).fetchone()
        and not db.execute("SELECT 1 FROM robot_jobs WHERE operation!=? "
            "AND state IN ('PENDING','NEEDS_REVIEW') LIMIT 1", (operation,)).fetchone())


def _resume_completed_stale_screening(coordinator, today, account):
    """Retire only a proved unconsumed screening, never replay its Send."""
    db = coordinator.db
    if not coordinator.allowed(today):
        return None
    # Research-only recovery callers retain their smaller existing interface.
    # This optional transition needs the real coordinator's quota/budget view.
    if not all(callable(method) for method in (
            getattr(coordinator.store, 'entries', None),
            getattr(coordinator.store, 'results', None),
            getattr(coordinator, 'execution_slots', None),
            getattr(coordinator, 'research_budget', None))):
        return None
    if db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN "
            "('research_browser_requests','research_browser_responses')").fetchone()[0] != 2:
        return None
    cycle_id = today + ':robot-v9:' + str(coordinator.store.entries(today))
    cycle = _row(db, 'robot_cycles', 'id', cycle_id)
    if cycle is None or cycle['state'] not in ('ACTIVE', 'COMPLETE'):
        return None
    data = json.loads(cycle['data'])
    if (data.get('queue') != [] or type(data.get('screen')) is not int
            or data['screen'] < -1 or type(data.get('replacements')) is not int):
        return None
    jobs = list(db.execute("SELECT j.* FROM robot_jobs j JOIN api_requests a ON a.operation=j.operation "
        "JOIN research_browser_requests r ON r.operation=j.operation AND r.provider='NEUROBRO_WEB' "
        "WHERE j.cycle=? AND j.kind='SCREENING' AND j.state IN ('PENDING','COMPLETE') "
        "AND a.state='COMPLETE' AND a.output IS NOT NULL", (cycle_id,)))
    if not jobs:
        return None
    try:
        jobs = [job for job in jobs if (match := re.fullmatch(re.escape(cycle_id)
            + r':screening:(0|[1-9]\d{0,11}):([12])', job['operation'])) is not None
            and int(match[1]) == data['screen'] + (job['state'] == 'PENDING')]
        if not jobs:
            return None
        pending = [job for job in jobs if job['state'] == 'PENDING']
        if pending:
            jobs = pending
        _require(len(jobs) == 1)
        operation = jobs[0]['operation']
        existing_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='screening_response_recoveries'").fetchone()
        primary = _row(db, 'screening_response_recoveries', 'operation', operation) if existing_table else None
        audit = (_row(db, 'screening_response_recoveries', 'operation',
            operation + COMPLETED_STALE_AUDIT_SUFFIX) if existing_table else None)
        journal = audit or primary
        if journal is not None:
            if audit is not None or json.loads(journal['proof']).get('kind') == COMPLETED_STALE_NOEXEC:
                _sealed_completed_stale_screening(db, journal)
                return None
            _require(journal['phase'] == 'RESUME_CACHED')
        if jobs[0]['state'] == 'COMPLETE':
            # A successfully consumed screening legitimately leaves an ACTIVE
            # cycle while its HOLD/setup results are handled. Its old request
            # age is not a new recovery operation or a replacement blocker.
            if cycle['state'] != 'COMPLETE' or data.get('round_symbols') != []:
                return None
            output = json.loads(_row(db, 'api_requests', 'operation', operation)['output'])
            if (type(output) is dict and type(output.get('symbols')) is list
                    and any(symbol in data.get('seen', []) or db.execute(
                        'SELECT 1 FROM robot_candidates WHERE cycle=? AND symbol=? LIMIT 1',
                        (cycle_id, symbol)).fetchone() for symbol in output['symbols'])):
                return None
        if jobs[0]['state'] == 'PENDING' and completed_screening_market_hold(db, operation):
            return None
        api = _row(db, 'api_requests', 'operation', operation)
        current = time.time(); max_age = coordinator.market.max_age
        if _finite(api['created']) and current - api['created'] <= max_age:
            return None
        _require(coordinator.execution_slots(account, today) > 0
            and coordinator.research_budget(data, coordinator.store.results(cycle_id)) > 0)
        before = _snapshot(db, operation, cycle_id)
        request_hash, evidence, replacement = _completed_stale_screening_source(db, before,
            now=current, max_age=max_age)
        primary_hash = _completed_stale_primary_recovery(db, primary, before)
        audit_key = operation if primary is None else operation + COMPLETED_STALE_AUDIT_SUFFIX
        _completed_stale_no_other_pending(db, operation)
        proof = {'kind': COMPLETED_STALE_NOEXEC, 'operation': operation,
            'request_sha256': request_hash, 'preimage_sha256': _sha(_wire(before)),
            'source_evidence': evidence, 'max_age': max_age,
            'market_hold': completed_screening_market_hold(db, operation),
            'primary_recovery_sha256': primary_hash}
        raw = _wire(proof)
        db.execute('BEGIN IMMEDIATE')
        try:
            _require(coordinator.allowed(today) and _snapshot(db, operation, cycle_id) == before,
                'RESEARCH_PAUSED')
            if existing_table:
                _require(_row(db, 'screening_response_recoveries', 'operation', operation) == primary
                    and _row(db, 'screening_response_recoveries', 'operation',
                        operation + COMPLETED_STALE_AUDIT_SUFFIX) is None)
            _completed_stale_no_other_pending(db, operation)
            _require(coordinator.execution_slots(account, today) > 0
                and coordinator.research_budget(data, coordinator.store.results(cycle_id)) > 0
                and _completed_stale_screening_source(db, before, now=current, max_age=max_age)
                    == (request_hash, evidence, replacement)
                and _completed_stale_primary_recovery(db, primary, before) == primary_hash)
            db.execute(RECEIVED_SCHEMA)
            _completed_stale_recovery_schema(db)
            db.execute('INSERT INTO screening_response_recoveries VALUES(?,?,?,?,?,?,?,?)',
                (audit_key, request_hash, _sha(raw), raw, _wire(before), 'NOEXEC', current, current))
            if before['robot_jobs']['state'] == 'PENDING':
                _require(db.execute("UPDATE robot_jobs SET state='COMPLETE' WHERE operation=? AND state='PENDING'",
                    (operation,)).rowcount == 1)
            _require(db.execute("UPDATE robot_cycles SET state='ACTIVE',data=? WHERE id=? AND state=? AND data=?",
                (json.dumps(replacement), cycle_id, cycle['state'], cycle['data'])).rowcount == 1)
            db.execute('COMMIT')
        except BaseException:
            if db.in_transaction:
                db.execute('ROLLBACK')
            raise
        return coordinator.store.report('WAITING', account,
            wait_reason='SCREENING_RECEIVED_STALE_REPLACEMENT_PENDING')
    except Exception:
        return coordinator.store.report('WAITING', account,
            wait_reason='SCREENING_COMPLETED_STALE_RECOVERY_UNVERIFIED')


def _resume_provider_error_cooldown(coordinator, today, account):
    """Wait after a verified site failure without a model/Send/health probe."""
    db = coordinator.db
    current = time.time()
    _require(_finite(current) and current > 0)
    cycles = list(db.execute("SELECT * FROM robot_cycles WHERE day=? AND state='ACTIVE' ORDER BY entry_epoch,rowid", (today,)))
    for row in cycles:
        cycle = dict(row); data = json.loads(cycle['data'])
        index, count = data.get('screen'), data.get('replacement_due')
        if (type(index) is not int or index < 0 or type(count) is not int
                or count not in (1, 2) or data.get('queue') != []):
            continue
        operation = cycle['id'] + ':screening:' + str(index) + ':' + str(count)
        journal = _row(db, 'screening_response_recoveries', 'operation', operation)
        if journal is None or json.loads(journal['proof']).get('retirement', {}).get('kind') != PROVIDER_ERROR_NOEXEC:
            continue
        body, request_hash, _ = stored_screening_request(db, operation)
        before, envelope = _sealed_provider_error(db, journal, body, request_hash)
        _require(data == _provider_error_cycle_data(before, index=index, count=count)
            and current >= journal['created'])
        if current < envelope['retirement']['retry_not_before']:
            if not coordinator.allowed(today):
                return coordinator.store.report('WAITING', account, wait_reason=coordinator.pause_reason())
            return coordinator.store.report('WAITING', account,
                wait_reason='NEUROBRO_WEB_PROCESSING_FAILED_RETRY_PENDING')
    return None


def _resume_unknown_cooldown(coordinator, today, account):
    db = coordinator.db
    row = db.execute('SELECT operation FROM robot_jobs WHERE kind=\'SCREENING\' ORDER BY rowid DESC LIMIT 1').fetchone()
    if row is None:
        return None
    journal = _row(db, 'screening_response_recoveries', 'operation', row['operation'])
    if journal is None or journal['phase'] != 'NOEXEC':
        return None
    retirement = json.loads(journal['proof']).get('retirement', {})
    kind = retirement.get('kind')
    if kind == ENDED_NOEXEC and 'retry_not_before' in retirement:
        body, request_hash, _ = stored_screening_request(db, row['operation'])
        _, envelope = _sealed_ended_screening(db, journal, body, request_hash)
        if time.time() < envelope['retirement']['retry_not_before']:
            return coordinator.store.report('WAITING', account, wait_reason=(
                SCREENING_DATA_RETRY if coordinator.allowed(today) else coordinator.pause_reason()))
        return None
    if kind in (EXCLUDED_NOEXEC, AMBIGUOUS_NOEXEC, ARCHIVED_APPROVAL_NOEXEC, MALFORMED_NOEXEC, UNREADABLE_CLARIFICATION_NOEXEC, REJECTED_MINI_NOEXEC) and row['operation'][:10] == today:
        body, request_hash, _ = stored_screening_request(db, row['operation'])
        _, retirement = _sealed_unusable_screening(db, journal, body, request_hash)
        if time.time() < retirement['retry_not_before']:
            reason = {AMBIGUOUS_NOEXEC: AMBIGUOUS_RETRY, EXCLUDED_NOEXEC: EXCLUDED_RETRY,
                ARCHIVED_APPROVAL_NOEXEC: ARCHIVED_APPROVAL_RETRY, MALFORMED_NOEXEC: MALFORMED_RETRY,
                UNREADABLE_CLARIFICATION_NOEXEC: SCREENING_DATA_RETRY,
                REJECTED_MINI_NOEXEC: REJECTED_MINI_RETRY}[kind]
            return coordinator.store.report('WAITING', account, wait_reason=(
                reason if coordinator.allowed(today) else coordinator.pause_reason()))
        return None
    if kind != UNKNOWN_NOEXEC:
        return None
    body, request_hash, match = stored_screening_request(db, row['operation'])
    _, retirement = _sealed_unknown_screening(db, journal, body, request_hash, match)
    if time.time() < retirement['retry_not_before']:
        unbound = json.loads(journal['proof'])['observation']['screening_history_search']['outcome'] == 'UNBOUND_INITIAL_EXHAUSTED'
        reason = ('SCREENING_UNKNOWN_AWAITING_WIB_ROLLOVER' if unbound and today == match[1]
                  else 'SCREENING_UNKNOWN_REPLACEMENT_COOLDOWN')
        return coordinator.store.report('WAITING', account, wait_reason=(
            reason if coordinator.allowed(today) else coordinator.pause_reason()))
    return None


def resume_uncertain_screening(coordinator, today, account, *, only_operation=None):
    """Recover a bound screening, including its existing reply-only Mini review."""
    observe = getattr(coordinator.neuro, 'observe_received_screening', None)
    if not callable(observe):
        return None
    has_recoveries = coordinator.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='screening_response_recoveries'").fetchone()
    # A later request can put the same cycle in NEEDS_REVIEW again. A
    # previously sealed provider failure must not take one of the two slots
    # used to detect conflicting recovery work.
    unsealed_provider = '''
        AND NOT EXISTS (SELECT 1 FROM screening_response_recoveries r
            WHERE r.operation=j.operation AND r.request_sha256=a.body_hash AND r.phase='NOEXEC')
        ''' if has_recoveries else ''
    jobs = list(coordinator.db.execute(f'''SELECT j.* FROM robot_jobs j JOIN api_requests a ON a.operation=j.operation
        JOIN robot_cycles c ON c.id=j.cycle
        WHERE j.kind='SCREENING' AND a.attempts=1 AND a.output IS NULL AND (
        (j.state IN ('PENDING','NEEDS_REVIEW') AND ((a.state='NEEDS_REVIEW' AND a.failure_code IN
        ('NEUROBRO_BROWSER_OUTCOME_UNKNOWN','LOCAL_PROCESSING_FAILED')) OR a.state='PENDING')) OR
        (j.state='REQUEST_REJECTED' AND a.state='REJECTED_PROVIDER_ERROR'
        AND a.failure_code='NEUROBRO_WEB_PROCESSING_FAILED' AND c.state='NEEDS_REVIEW' AND c.day=?
        {unsealed_provider}))
        ORDER BY a.created LIMIT 2''', (today,)))
    accepted = list(coordinator.db.execute('''SELECT j.* FROM robot_jobs j JOIN api_requests a ON a.operation=j.operation
        WHERE j.kind='SCREENING' AND j.state='PENDING' AND a.state='COMPLETE'
        AND a.attempts=1 ORDER BY a.created LIMIT 2'''))
    jobs.extend(job for job in accepted if completed_screening_market_hold(coordinator.db, job['operation'])
        and job['operation'] not in {item['operation'] for item in jobs})
    if has_recoveries:
        prepared = list(coordinator.db.execute('''SELECT j.* FROM robot_jobs j JOIN api_requests a ON a.operation=j.operation
            JOIN screening_response_recoveries r ON r.operation=j.operation WHERE j.kind='SCREENING'
            AND j.state IN ('PENDING','NEEDS_REVIEW') AND a.state='COMPLETE' AND a.attempts=1
            AND r.phase='PREPARED' AND r.request_sha256=a.body_hash ORDER BY a.created LIMIT 2'''))
        jobs.extend(job for job in prepared if job['operation'] not in {item['operation'] for item in jobs})
    if only_operation is not None:
        jobs = [job for job in jobs if job['operation'] == only_operation]
        if not jobs:
            return None
    if not jobs:
        if has_recoveries:
            try:
                cooldown = _resume_provider_error_cooldown(coordinator, today, account)
            except Exception:
                return coordinator.store.report('WAITING', account,
                    wait_reason='SCREENING_PROVIDER_ERROR_RECOVERY_UNVERIFIED')
            if cooldown is not None:
                return cooldown
            try:
                cooldown = _resume_unknown_cooldown(coordinator, today, account)
            except Exception:
                return coordinator.store.report('WAITING', account,
                    wait_reason='SCREENING_RESPONSE_RECOVERY_UNVERIFIED')
            if cooldown is not None:
                return cooldown
        try:
            completed_stale = _resume_completed_stale_screening(coordinator, today, account)
        except Exception:
            return coordinator.store.report('WAITING', account,
                wait_reason='SCREENING_COMPLETED_STALE_RECOVERY_UNVERIFIED')
        if completed_stale is not None:
            return completed_stale
    if len(jobs) != 1:
        return None
    operation = jobs[0]['operation']
    if not coordinator.allowed(today):
        return coordinator.store.report('WAITING', account, wait_reason=coordinator.pause_reason())
    try:
        api = _row(coordinator.db, 'api_requests', 'operation', operation)
        if api['state'] == 'COMPLETE':
            coordinator.neuro.require_key()
            journal = _row(coordinator.db, 'screening_response_recoveries', 'operation', operation) if has_recoveries else None
            if journal is not None:
                _require(journal['phase'] == 'PREPARED' and journal['proof_sha256'] == _sha(journal['proof']))
                envelope = json.loads(journal['proof'])
            else:
                _require(completed_screening_market_hold(coordinator.db, operation))
                envelope = observe(operation)
        else:
            envelope = observe(operation)
        if only_operation is not None:
            _require(type(envelope) is dict and envelope.get('operation') == operation
                     and envelope.get('request_sha256') == api['body_hash'])
        try:
            observation = envelope.get('observation') if type(envelope) is dict else None
            if type(observation) is dict and observation.get('status') in (
                    'LOGIN_REQUIRED', 'LOGIN_IN_PROGRESS', 'CHALLENGE_REQUIRED', 'BUSY', 'UNAVAILABLE'):
                raise Review('NEUROBRO_' + observation['status'])
            history = observation.get('screening_history_search') if type(observation) is dict else None
            noexec_candidate = type(observation) is dict and ('screening_terminal_error' in observation
                or type(history) is dict and history.get('outcome') in UNKNOWN_HISTORY_OUTCOMES
                or envelope.get('retained_screening_end') is True
                or envelope.get('retained_screening_approval') is True
                or envelope.get('retained_screening_mini_rejection') is not None)
            scope_reason = observation.get('operation_scope', {}).get('reason') if type(observation) is dict else None
            if scope_reason in ('INITIAL_PROMPT_NOT_FOUND', 'SCREENING_REPLY_NOT_COMPLETE',
                    'SCREENING_HISTORY_ROOM_UNVERIFIED') and not noexec_candidate:
                reason = 'SCREENING_HISTORY_SEARCH_PENDING' if scope_reason == 'INITIAL_PROMPT_NOT_FOUND' else scope_reason
                _require(observation.get('status') == 'CONNECTED', 'NEUROBRO_' + str(observation.get('status')))
                raise Review(reason)
            phase = recover_received_screening(coordinator.neuro, envelope,
                catalog={} if noexec_candidate else coordinator.market.catalog,
                max_age=coordinator.market.max_age, permitted=lambda: coordinator.allowed(today))
        except Review as error:
            if str(error) not in ('SCREENING_MINI_APPROVAL_NOT_RETAINED', 'SCREENING_STALE_REVIEW_RETURN_NOT_RETAINED'):
                raise
            review = getattr(coordinator.neuro, 'review_received_screening', None)
            _require(callable(review), 'SCREENING_MINI_APPROVAL_NOT_RETAINED')
            _require(coordinator.allowed(today), 'RESEARCH_PAUSED')
            reviewed = review(operation, envelope)
            if isinstance(reviewed, dict) and reviewed.get('kind') == REVIEW_RETURN_KIND:
                retain_screening_review_return(coordinator.neuro, envelope, reviewed,
                    catalog=coordinator.market.catalog(), max_age=coordinator.market.max_age,
                    permitted=lambda: coordinator.allowed(today))
            # Re-observe the native footer and durable actual review next tick.
            return coordinator.store.report('WAITING', account, wait_reason=(
                'SCREENING_REVIEW_INCOMPLETE' if isinstance(reviewed, dict)
                and reviewed.get('kind') == 'NATIVE_RECEIVED_SCREENING_REVIEW_INCOMPLETE_V1'
                else 'SCREENING_RECEIVED_REVIEW_RECONCILING'))
    except Exception as error:
        reason = str(error)
        safe = {'NEUROBRO_LOGIN_REQUIRED', 'NEUROBRO_LOGIN_IN_PROGRESS', 'NEUROBRO_CHALLENGE_REQUIRED',
            'NEUROBRO_BUSY', 'NEUROBRO_UNAVAILABLE', 'NEUROBRO_BROWSER_NOT_CONFIGURED', 'RESEARCH_PAUSED',
            'SCREENING_REPLY_NOT_COMPLETE', 'SCREENING_MINI_APPROVAL_NOT_RETAINED', 'NEUROBRO_INPUT_UNREADABLE',
            'SCREENING_ENDED_RESPONSE_AWAITING_EXPIRY',
            'SCREENING_DUPLICATE_RESPONSE_AWAITING_EXPIRY', 'SCREENING_EXCLUDED_RESPONSE_AWAITING_EXPIRY',
            'SCREENING_RESPONSE_OBSERVATION_PENDING', 'SCREENING_REVIEW_OUTCOME_UNKNOWN', 'SCREENING_REVIEW_INCOMPLETE',
            'SCREENING_HISTORY_SEARCH_PENDING', 'SCREENING_HISTORY_ROOM_UNVERIFIED', 'SCREENING_UNKNOWN_DISPATCH_WINDOW'}
        return coordinator.store.report('WAITING', account,
            wait_reason=reason if reason in safe else 'SCREENING_RESPONSE_RECOVERY_UNVERIFIED')
    state = _row(coordinator.db, 'api_requests', 'operation', operation)['state']
    held = state == RECEIVED_HOLD_TERMINAL
    if state == PROVIDER_ERROR_TERMINAL:
        return coordinator.store.report('WAITING', account,
            wait_reason='NEUROBRO_WEB_PROCESSING_FAILED_RETRY_PENDING')
    if state == UNKNOWN_TERMINAL:
        if only_operation is None:
            cooldown = _resume_unknown_cooldown(coordinator, today, account)
            if cooldown is not None:
                return cooldown
        return coordinator.store.report('WAITING', account, wait_reason='SCREENING_UNKNOWN_REPLACEMENT_PENDING')
    if state == RECEIVED_INELIGIBLE_TERMINAL:
        if only_operation is None:
            cooldown = _resume_unknown_cooldown(coordinator, today, account)
            if cooldown is not None:
                return cooldown
        return coordinator.store.report('WAITING', account, wait_reason='SCREENING_INELIGIBLE_REPLACEMENT_PENDING')
    if only_operation is None and state == RECEIVED_TERMINAL:
        cooldown = _resume_unknown_cooldown(coordinator, today, account)
        if cooldown is not None:
            return cooldown
    return coordinator.store.report('WAITING', account, wait_reason=(
        'SCREENING_HOLD_REPLACEMENT_PENDING' if held else
        'SCREENING_RECEIVED_STALE_REPLACEMENT_PENDING' if phase == 'NOEXEC' else 'SCREENING_RECEIVED_RESUME_PENDING'))
