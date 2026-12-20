"""Fence a completed, non-actionable Top 50 conversation after WIB rollover.

Only the existing coordinator may consume this result. Keep the original Mini
turn and failure in the journal. Never turn a clarification into a decision.
"""
from datetime import datetime
import json
import re
from zoneinfo import ZoneInfo

from .analysis_continuation import active_grant
from .analysis_response_recovery import (
    UNKNOWN_TERMINAL, _snapshot, _top50_mini_review, _unknown_analysis_request,
    digest, finite, need, sha, validate_observation, wire,
)
from .analysis_technical_settlement import OUTCOME, _no_intent, _rank
from .analysis_unknown_expiry import CUTOFF_GRACE_SECONDS
from .owner_source_protocol import NEW_OPERATION_SECONDS


PHASE = 'INITIAL_EXPIRED_NOEXEC'


def _validate_expired_lookup(envelope, payload, now):
    """Only the non-executing rollover path may pair these two failed captures."""
    proof = envelope['observation']
    lookup = envelope['expired_sent_lookup']
    pin = lookup['capture_sha256']
    key = digest({k: payload[k] for k in ('operation', 'request_sha256')})[:16]
    observed, finished = lookup['observed_at'], lookup['finished_at']
    fields = ('operation', 'request_sha256', 'payload_sha256', 'room', 'rendered_prompt_receipt',
              'prepared_materials', 'review_receipts', 'receipt_files')
    need(re.fullmatch('[a-f0-9]{64}', pin) and pin != envelope['capture_sha256']
         and type(lookup['capture_bytes']) is int and 0 < lookup['capture_bytes'] <= 8 * 1024 * 1024
         and finite(observed) and finite(finished)
         and proof['finished_at'] <= observed <= finished <= now and now-finished <= 120
         and payload['operation'][:10] < datetime.fromtimestamp(observed, ZoneInfo('Asia/Jakarta')).date().isoformat()
         and lookup == dict(kind='NATIVE_EXPIRED_SENT_LOOKUP_V1',
            operation=payload['operation'], request_sha256=payload['request_sha256'],
            observed_at=observed, finished_at=finished, status='CONNECTED', stage='SENT_ROOM_RESTORE',
            history_restore_attempted=True, history_restored=False, room_initial_state='SENT',
            operation_completed=False, orders_sent=0, model_calls=0, provider_messages=0, uploads=0,
            errors=[dict(exception_class='DailyRoomUnavailable', stage='SENT_ROOM_RESTORE',
                         reason='NEUROBRO_DAILY_ROOM_NOT_FOUND')],
            capture_sha256=pin, capture_bytes=lookup['capture_bytes'],
            capture_name=f'received-analysis-observation-{key}-{pin}.json',
            historical_capture_sha256=envelope['capture_sha256'],
            shared_sha256=digest({name: proof[name] for name in fields})))
    need(proof['room_initial_state'] == 'SENT'
         and proof['stage'] in ('CURRENT_ATTACHMENT_WITNESSES', 'AFTER_IMAGE_MATERIALIZATION')
         and proof['errors'] == [dict(exception_class='ValueError', stage=proof['stage'],
                                     reason='RECEIVED_ANALYSIS_SENT_ROOM_UNVERIFIED')]
         and len(proof['rows']) == 4 and len(proof['receipt_files']) == len(proof['review_receipts']) == 1
         and len(proof['room']['anchors']) == proof['row_offset'] > 0 and proof['row_offset'] % 2 == 0
         and proof['room']['updated_at'] <= proof['observed_at']
         and not any(proof.get(k) for k in ('manual_context_receipts','room_recovery')))
    review = proof['review_receipts'][0]['value']
    intent = next(iter(proof['receipt_files'].values()))['value']
    need(review['operation'] == payload['operation'] and review['request_sha256'] == payload['request_sha256']
         and review['reply_sha256'] == sha(proof['rows'][1]['text']) == intent['initial_reply_sha256']
         and review['transcript_sha256'] == intent['initial_turns_sha256']
         and review['response']['needs_followup'] is True and review['response']['decision']['action'] == 'CLARIFY')


def _verify(provider, before, envelope, now):
    db = provider.db
    operation = envelope['operation']
    cycle = before['robot_cycles']
    payload = _unknown_analysis_request(before, operation, db=db)
    binding, _, _ = _rank(db, cycle, operation, pending=True)
    need(_top50_mini_review(payload) and finite(now)
         and cycle['day'] < datetime.fromtimestamp(now, ZoneInfo('Asia/Jakarta')).date().isoformat()
         and _no_intent(db, operation) and active_grant(db, operation) is None)
    # Repeat the same complete source, attachments and conversation checks as
    # admission. An approved decision fails this check and stays on the normal path.
    created = before['api_requests']['created']
    archived = 'expired_sent_lookup' in envelope
    if archived:
        _validate_expired_lookup(envelope, payload, now)
    basis = validate_observation(provider, envelope, payload, created, now=now,
                                 repair=True, retained=archived, expired_lookup=archived)
    proof = envelope['observation']
    key = digest(dict(operation=operation, request_sha256=payload['request_sha256']))[:16]
    pin = envelope['capture_sha256']
    offset = proof['row_offset']
    need(re.fullmatch('[a-f0-9]{64}', pin)
         and envelope['capture_name'] == f'received-analysis-observation-{key}-{pin}.json'
         and proof['room_witness']['journal_url_matches'] is True
         and envelope['same_loaded_room_verified'] is True
         and envelope['last_loaded_row_role'] == 'assistant'
         and envelope['last_loaded_reply_complete'] is True
         and envelope['last_loaded_reply_sha256'] == basis['reply_sha256']
         and type(offset) is int and offset >= 0 and offset + len(proof['rows']) == envelope['row_count']
         and not any(proof.get(k) for k in ('manual_context_tail', 'continuation_not_sent',
                                            'continuation_not_sent_error', 'analysis_history_absence',
                                            'analysis_posted_terminal')))
    # The original dispatch window, including the native return grace, must
    # have ended before this passive observation. Re-reading cannot renew it.
    need(created + NEW_OPERATION_SECONDS + CUTOFF_GRACE_SECONDS <= proof['observed_at'],
         'ANALYSIS_ROLLOVER_RECOVERY_PENDING')
    return dict(binding=binding, envelope=envelope, basis=basis,
                original_outcome='UNKNOWN', canonical_result=False,
                chart_max_age=provider.chart_max_age, preimage_sha256=sha(wire(before)))


def expire(provider, envelope, *, now, permitted):
    from .analysis_response_recovery import _retire_unknown_analysis
    _retire_unknown_analysis(provider, envelope, now=now, permitted=permitted, expired_review=True)


def settled_outcome(provider, binding, journal):
    """Replay the retained evidence and the exact no-order state after restart."""
    db, operation = provider.db, binding['operation']
    need(journal['operation'] == operation and journal['phase'] == PHASE
         and journal['created'] == journal['updated'] and sha(journal['proof']) == journal['proof_sha256'])
    old = json.loads(journal['preimage'])
    proof = json.loads(journal['proof'])
    need(journal['request_sha256'] == old['api_requests']['body_hash'] and proof['binding'] == binding
         and _verify(provider, old, proof['envelope'], journal['created']) == proof)
    current = _snapshot(db, operation, binding['cycle'])
    need(current['api_requests'] == dict(old['api_requests'], state=UNKNOWN_TERMINAL)
         and current['robot_jobs'] == dict(old['robot_jobs'], state='REQUEST_REJECTED')
         and current['robot_candidates'] == dict(old['robot_candidates'], failure_code=UNKNOWN_TERMINAL)
         and current['robot_cycles'] == dict(old['robot_cycles'], state='COMPLETE')
         and current['research_browser_requests'] == old['research_browser_requests']
         and current['research_browser_responses'] is None)
    return OUTCOME
