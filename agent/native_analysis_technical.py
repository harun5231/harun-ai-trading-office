"""Passive terminal-technical continuation evidence; no Send or trade operations.

Call only from the existing native observation path while the actor claim and
room lock are held. The caller supplies the *actual* native admission and first
Send file descriptors, not arbitrary paths or data supplied by a client.
"""
from __future__ import annotations

import hashlib
import math
import re

from .native_analysis_terminal import IDLE_RECHECK_SECONDS
from .native_received_analysis import canonical, native_digest, _gate
from .neurobro_reply import analysis_input_unreadable

KIND = 'NATIVE_ANALYSIS_CONTINUATION_TECHNICAL_END_V1'
CLOCK = 'NATIVE_ANALYSIS_CONTINUATION_TECHNICAL_IDLE_V1'
STOPPED = 'NATIVE_ANALYSIS_CONTINUATION_TECHNICAL_STOPPED_V1'
_HEX = re.compile(r'[0-9a-f]{64}')


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _time(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _entry(name, value):
    raw = canonical(value)
    return dict(name=name, value=value, sha256=_sha(raw), bytes=len(raw))


def _check_entry(entry, name):
    return (type(entry) is dict and type(entry.get('value')) is dict
        and entry == _entry(name, entry['value']))


def _file_identity(tile):
    # Compare least fields needed to bind positive, current four-file evidence.
    witness = tile['file_tile_witnesses']
    images = tile['images']
    if len(images) != 2 or any(img['visible'] is not True
            or img['decoded']['complete'] is not True
            or min(img['decoded']['width'], img['decoded']['height']) <= 0 for img in images):
        return False
    return any(len(group['names']) == len(group['witness']) == 4
        and len(set(group['names'])) == 4
        and {img['alt'] for img in images} == set(group['names'][:2])
        and all(item['name'] == name and item['ready'] is True and item['matches'] == 1
            for name, item in zip(group['names'], group['witness']))
        for group in witness)


def candidate(capture, payload, admission, first_send, *, during_admission=False):
    """Describe an exact current technical reply, or refuse; never author a decision."""
    try:
        grant = admission['value']['grant']
        attempt = admission['value']['attempt']
        gid = grant['grant_id']
        if type(gid) is not str or not _HEX.fullmatch(gid) or type(attempt) is not int or not 1 <= attempt <= 40:
            return None
        base = 'analysis-continuation-' + gid + ('' if attempt == 1 else '.' + str(attempt))
        if not _check_entry(admission, base + '.admitted.json') or not _check_entry(first_send, base + '.send-attempted.json'):
            return None
        op, req = payload['operation'], payload['request_sha256']
        seen = first_send['value']
        began, expires = grant['started_at'], grant['expires_at']
        observed, ended = capture['observed_at'], capture['finished_at']
        if not all(_time(x) for x in (began, expires, observed, ended, seen['attempted_at'], admission['value']['admitted_at'])):
            return None
        if (expires - began != 900 or not began <= admission['value']['admitted_at']
                 <= seen['attempted_at'] < expires
            or not (seen['attempted_at'] <= observed <= ended <= expires if during_admission else expires < observed <= ended)
            or any(item['operation'] != op or item['request_sha256'] != req for item in (grant, seen, capture))
            or seen['grant_id'] != gid
            or capture['status'] != 'CONNECTED' or capture['stage'] != 'OBSERVED_WITHOUT_COMPLETION'
            or capture['errors'] != [] or capture['stable_snapshot_reads'] != 4
            or capture['operation_completed'] is not False
            or any(capture[k] != 0 for k in ('orders_sent','model_calls','provider_messages','uploads'))
            or capture['room']['day'] != op[:10] or capture['page_url'] != capture['room']['url']
            or capture['room_witness']['same_loaded_room_verified'] is not True
            or capture['operation_scope']['verified'] is not True
            or capture['operation_scope']['reply_complete'] is not True
            or capture['operation_scope']['unmatched_intents'] != []):
            return None
        rows = capture['rows']
        if (capture['operation_scope']['reply_row'] != len(rows)-1
            or len(rows) % 2 or not 4 <= len(rows) <= 40
            or any(item['role'] != ('assistant' if i % 2 else 'user')
                or (i % 2 and item['complete'] is not True) for i, item in enumerate(rows))):
            return None
        technical = analysis_input_unreadable(rows[-1]['text'], readable_hold_caveats=True)
        if not technical:
            return None
        file_by_row = {tile['row']: tile for tile in capture['file_tiles']}
        if set(file_by_row) != set(range(0,len(rows),2)) or len(file_by_row) != len(capture['file_tiles']):
            return None
        if not all(tile['prompt_sha256'] == _sha(rows[i]['text'].encode()) and _file_identity(tile)
                   for i,tile in file_by_row.items()):
            return None
        seq = grant['next_followup_sequence']
        last = len(rows)//2-1
        if type(seq) is not int or not 1 <= seq <= last:
            return None
        raw = capture['receipt_files']
        source_at = seq*2
        if _sha(rows[source_at-1]['text'].encode()) != grant['reply_sha256']:
            return None
        intents = [e['value'] for k,e in raw.items() if k.endswith('.intent.json')]
        by_seq = {i['followup_sequence']: i for i in intents}
        if len(by_seq) != len(intents) or sorted(by_seq) != list(range(1,last+1)):
            return None
        for no in range(seq,last+1):
            intent = by_seq[no]
            send_check=intent['material_send_check']['send_checked_at']
            if (not _time(send_check) or not began <= send_check < expires
                or (no == seq and send_check > seen['attempted_at'])
                or (no > seq and send_check < seen['attempted_at'])
                or intent['operation'] != op or intent['request_sha256'] != req
                or intent['initial_reply_sha256'] != _sha(rows[no*2-1]['text'].encode())
                or intent['followup_prompt_sha256'] != _sha(rows[no*2]['text'].encode())):
                return None
        # Digests bind complete immutable evidence. The worker independently
        # checks all earlier author identities, grants, chart metadata and CAS.
        context = dict(operation=op, request_sha256=req, grant_id=gid, attempt=attempt,
            room={k:capture['room'][k] for k in ('day','room_id','url')},
            reply_sha256=_sha(rows[-1]['text'].encode()), rows_sha256=native_digest(rows),
            receipt_files_sha256=native_digest(raw), last_followup_sequence=last)
        return dict(base=base, context=context, grant=grant, observed=observed, finished=ended)
    except (KeyError, AttributeError, TypeError, ValueError, IndexError):
        return None


def terminal_receipt(actor, capture, payload, capture_entry, admission, first_send, *,
                     stopped, sample_idle, clock_load, clock_create):
    """Require four idle samples and the same immutable transcript after grace.

    Existing browser scope/receipt readers must provide data from the selected
    BOUND room. Each sample must read the real composer under the actor claim
    and return the exact operation-owned row identity digest, or None.
    """
    _gate(actor)
    v = candidate(capture, payload, admission, first_send)
    if v is None:
        return None
    ctx = v['context']
    end = stopped.get('value') if type(stopped) is dict else None
    if type(end) is not dict or not _check_entry(stopped, v['base']+'.technical-stopped.json'):
        return None
    stopped_at = end.get('stopped_at')
    if not _time(stopped_at) or not first_send['value']['attempted_at'] <= stopped_at <= v['observed']:
        return None
    if end != dict(schema_version=1, kind=STOPPED, terminal_reason='NEUROBRO_INPUT_UNREADABLE',
        admission_sha256=admission['sha256'], first_send_sha256=first_send['sha256'],
        stopped_at=stopped_at, **{k:ctx[k] for k in ('operation','request_sha256','grant_id','attempt',
            'reply_sha256','receipt_files_sha256','last_followup_sequence')}):
        return None
    expected = ctx['rows_sha256']
    for _ in range(4):
        _gate(actor)
        if sample_idle() != expected:
            return None
    _gate(actor)
    clock_id = 'analysis-technical-idle-' + native_digest(v['context']) + '.json'
    first = clock_load(clock_id)
    if first is None:
        clock_create(clock_id, dict(kind=CLOCK, binding=v['context'], observed_at=v['observed']))
        return None
    first_at = first.get('observed_at')
    if (first != dict(kind=CLOCK, binding=v['context'], observed_at=first_at)
        or not _time(first_at) or not v['grant']['expires_at'] < first_at <= v['observed'] - IDLE_RECHECK_SECONDS):
        return None
    if capture_entry['observation_sha256'] != _sha(canonical(capture)):
        return None
    base,ctx,grant=v['base'],v['context'],v['grant']
    value=dict(schema_version=1, kind=KIND, terminal_reason='NEUROBRO_INPUT_UNREADABLE',
        source_observation_sha256=grant['source_observation_sha256'],
        capture_name=capture_entry['capture_name'], capture_sha256=capture_entry['capture_sha256'],
        observation_sha256=capture_entry['observation_sha256'], readback_at=first_at,
        first_idle_at=first_at, idle_rechecked_at=v['observed'], exclusive_actor_read=True,
        activity='IDLE_NO_PENDING_SEND', admission=admission, first_send=first_send, stopped=stopped,
        **{k:ctx[k] for k in ('operation','request_sha256','grant_id','attempt',
            'reply_sha256','receipt_files_sha256','last_followup_sequence')})
    return _entry(base+'.technical-terminal.json',value)


def stopped_receipt(actor, capture, payload, admission, first_send, *, reason, stopped_at):
    """Bind a genuine no-progress stop to exact authorship and native receipt files.

    Caller must be the continuation's caught STOP after Send, not a later
    recovery scanner. Evidence is not canonical output and not a NOEXEC.
    """
    _gate(actor)
    if reason != 'NEUROBRO_CLARIFICATION_NO_PROGRESS' or not _time(stopped_at):
        return None
    # The originally observed terminal body and checked send must predate
    # expiration. The post-expiry read creates a separate terminal receipt.
    try:
        expires = admission['value']['grant']['expires_at']
        if not first_send['value']['attempted_at'] <= capture['finished_at'] <= stopped_at <= expires:
            return None
        verified=candidate(capture, payload, admission, first_send, during_admission=True)
        if verified is None:
            return None
        ctx=verified['context']
        return _entry(verified['base']+'.technical-stopped.json', dict(schema_version=1,
            kind=STOPPED, terminal_reason='NEUROBRO_INPUT_UNREADABLE', stopped_at=stopped_at,
            admission_sha256=admission['sha256'], first_send_sha256=first_send['sha256'],
            **{k:ctx[k] for k in ('operation','request_sha256','grant_id','attempt',
                'reply_sha256','receipt_files_sha256','last_followup_sequence')}))
    except (AttributeError,KeyError,TypeError,ValueError):
        return None
