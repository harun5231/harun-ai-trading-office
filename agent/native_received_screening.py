"""Observe/review a posted screening in its existing BOUND room, without Send."""
from __future__ import annotations
import copy
from datetime import datetime
import hashlib
import json
import math
import re
import time
from zoneinfo import ZoneInfo

OBSERVE='SCREENING_RECEIVED_OBSERVE'
REVIEW='SCREENING_RECEIVED_REVIEW'
KIND='NATIVE_RECEIVED_SCREENING_OBSERVATION_V1'
REVIEW_KIND='NATIVE_RECEIVED_SCREENING_REVIEW_V1'
INCOMPLETE='NATIVE_RECEIVED_SCREENING_REVIEW_INCOMPLETE_V1'
RETURN_FAILURE_KIND='NATIVE_SCREENING_ENDED_RETURN_V1'
RETURN_FAILURE_PRODUCER='879e885b0a800b3a41a2de8523a706a4147e2214415e9f2a1e6022c5b7e932d5'
RETURN_FAILURE_HOOK='ca2bccfea0c9f389c066dd15f63b136c60e609a638b80e36ccb1b8bee903784b'
PREVIOUS_RETURN_FAILURE_HOOK='8498214906365ec2081af01a1049f466308cb36498c1dda1f765083afc3d1d49'
CONTEXT_RETURN_FAILURE_HOOK='235fb14a9932269beebf55dc669298cbeeef90d35d22e1b6e413e29129b5a007'
CURRENT_RETURN_FAILURE_HOOK='f4b5a212c6d5547dc97abe5f230353b1f744dfcc76704f2ee6b9fb578750b768'
PHASE_JSON_RETURN_FAILURE_HOOK='5f73c0629157ee1a44346cc0e31287997a44a4dafd3f4f00e17ba69316617b47'
TERMINAL_ERROR_RETURN_FAILURE_HOOK='1d516829b20a27229be3a991953b60fb2b78bfe97fa53c4f4c27b4301c7c31ae'
SCREENING_ATTEMPT_RETURN_FAILURE_HOOK='e99f8b1aa3668bc9798f899dee29e7143d57d844f9a69849e4d9a91ad204487d'
ANALYSIS_COMPOSE_RETURN_FAILURE_HOOK='917e3a71f8df653c27a2f414c1f2a1a9b2aa672f242a8b58af26f010a4deb1b8'
ANALYSIS_HOLD_RETURN_FAILURE_HOOK='e460ec40ff4a5e0e0fd1d9de14116c1f2ba294a5f1f691c7a275677675656e49'
SCREENING_SCOPE_RETURN_FAILURE_HOOK='a0753ea7d05824a802a2705c2d9ffe3b6ee39cc119f8019ebb42d0746e331d2b'
SCREENING_FOLLOWUP_RETURN_FAILURE_HOOK='32b8460ca29746fe4655b3056f9b5d437d7928fa6fb4436f85d568e353b0ed64'
ANALYSIS_RETURN_FAILURE_HOOKS = frozenset((ANALYSIS_COMPOSE_RETURN_FAILURE_HOOK, ANALYSIS_HOLD_RETURN_FAILURE_HOOK,
    SCREENING_SCOPE_RETURN_FAILURE_HOOK, SCREENING_FOLLOWUP_RETURN_FAILURE_HOOK))
TECHNICAL_RETURN_HOOKS = frozenset((SCREENING_ATTEMPT_RETURN_FAILURE_HOOK,
    *ANALYSIS_RETURN_FAILURE_HOOKS))
RETURN_FAILURE_SOURCES=frozenset(((RETURN_FAILURE_PRODUCER,RETURN_FAILURE_HOOK),
    (RETURN_FAILURE_PRODUCER,PREVIOUS_RETURN_FAILURE_HOOK),
    (RETURN_FAILURE_PRODUCER,CONTEXT_RETURN_FAILURE_HOOK),
    (RETURN_FAILURE_PRODUCER,CURRENT_RETURN_FAILURE_HOOK),
    (RETURN_FAILURE_PRODUCER,PHASE_JSON_RETURN_FAILURE_HOOK),
    (RETURN_FAILURE_PRODUCER,TERMINAL_ERROR_RETURN_FAILURE_HOOK),
    (RETURN_FAILURE_PRODUCER,SCREENING_ATTEMPT_RETURN_FAILURE_HOOK),
    (RETURN_FAILURE_PRODUCER,ANALYSIS_COMPOSE_RETURN_FAILURE_HOOK),
    (RETURN_FAILURE_PRODUCER,ANALYSIS_HOLD_RETURN_FAILURE_HOOK),
    (RETURN_FAILURE_PRODUCER,SCREENING_SCOPE_RETURN_FAILURE_HOOK),
    (RETURN_FAILURE_PRODUCER,SCREENING_FOLLOWUP_RETURN_FAILURE_HOOK)))
REVIEW_IDENTITY_KIND='NATIVE_SCREENING_RECEIVED_REVIEW_IDENTITIES_V1'
TERMINAL_ERROR_KIND='NATIVE_SCREENING_TERMINAL_PROVIDER_ERROR_V1'
HISTORY_SEARCH_KIND='NATIVE_SCREENING_HISTORY_SEARCH_V1'
TERMINAL_ANCESTOR_ABSENT='TARGET_ABSENT_AFTER_TERMINAL_ANCESTOR'
HISTORY_RETRY_SECONDS=60
TERMINAL_BODY_CONTRACT='RENDERED_BODY_TERMINAL_SUFFIX_ID_V1'
# Some provider error views omit the composer placeholder. That layout still
# shows its Retry control and complete toolbar. One attested layout also
# shows a separate dollar display after the disclaimer (run 47123098496).
TERMINAL_BODY_SUFFIX=(r'\n(?:\n?Tampilkan lebih banyak\n)?(?:[01]?\d|2[0-3])\.[0-5]\d\n'
    r'Neurobro tidak dapat menjawab pertanyaan ini\n'
    r'(?:(?:(?:\n?Coba lagi\n)?Tanyakan apa saja\n(?:\n?Ringan\nPrompt\n)?\n'
    r'|\n?Coba lagi\n\n?Ringan\nPrompt\n\n?)'
    r'Neurobro bisa keliru\. Bukan nasihat keuangan\.\n?'
    r'|Coba lagi\nRingan\nPrompt\nNeurobro bisa keliru\. Bukan nasihat keuangan\.\n\$[0-9]+\.[0-9]{2}\n?)')


def need(value,code='SCREENING_RECOVERY_RECEIVED_SCREENING_UNVERIFIED'):
    if not value:raise ValueError(code)


def history_target(rows, record, cached, payload, archive_root, page_url, state):
    """Classify only the operation's exact historical prompt in its owned room."""
    from .native_daily_room import identities, prefix_snapshot_matches
    from .native_received_analysis import native_digest, text_sha

    prompt = cached['rendered_prompt']
    marker = payload['marker']
    need(record['day'] == payload['operation'][:10]
        and cached['operation'] == payload['operation']
        and cached['payload_sha256'] == native_digest(payload)
        and cached['rendered_sha256'] == text_sha(prompt) and prompt.count(marker) == 1,
        'SCREENING_HISTORY_REQUEST_UNVERIFIED')
    matches = [index for index, row in enumerate(rows)
               if row.get('role') == 'user' and row.get('text') == prompt]
    anchors = record['anchors']
    url_matches = page_url == record['url'] and page_url.startswith('https://app.neurobro.ai/')
    binding = {key: record[key] for key in ('first_prompt_sha256', 'marker', 'history_titles')}
    anchor_count = len(anchors)

    def matches_anchors(window):
        return identities(window) == anchors or prefix_snapshot_matches(
            archive_root, record['day'], record['room_id'], anchors, window,
            binding=binding, allow_window=False)

    full_prefix = bool(url_matches and anchors and len(rows) >= anchor_count
        and matches_anchors(rows[:anchor_count]))
    # Initial SENT has no prefix. Its exact first authored prompt and marker
    # identify the room, but an empty view can never prove target absence.
    first_send = (url_matches and state == 'SENT' and not anchors and matches == [0]
        and record['marker'] == marker and record['first_prompt_sha256'] == text_sha(
            prompt.replace('\r\n', '\n').strip()))
    marker_mentions = sum(row.get('text', '').count(marker) for row in rows if row.get('role') == 'user')
    target = terminal_ancestor = None
    if full_prefix or first_send:
        if matches and marker_mentions == len(matches):
            target = True  # Duplicates remain visible for the existing refusal path.
        elif len(rows) == len(anchors) and not marker_mentions:
            target = False
        elif full_prefix and state in ('SENT', 'BOUND') and not marker_mentions:
            terminal_ancestor = _late_terminal_ancestor(rows, record, payload, archive_root)
            if terminal_ancestor is not None:
                target = False
    elif url_matches and anchors and len(matches) == marker_mentions == 1 and matches[0] > anchor_count:
        # A reloaded room can prepend older pages. Require the entire original
        # window immediately before its unique request. Only an offset-zero
        # prefix can support the separate absence and terminal proofs above.
        offset = matches[0]
        if matches_anchors(rows[offset-anchor_count:offset]):
            target = True
    result = dict(target=target, strict_prefix_verified=full_prefix,
        journal_url_matches=url_matches, target_matches=len(matches),
        marker_mentions=marker_mentions, rows_count=len(rows), anchors_count=len(anchors),
        rows_sha256=native_digest(rows), anchors_sha256=native_digest(anchors))
    if terminal_ancestor is not None:
        result['terminal_ancestor'] = terminal_ancestor
    return result


def same_historical_prefix(before, after, prefix_size):
    """Allow only a completed historical assistant's presentation ID to rotate."""
    if len(before) != len(after):
        return False
    for index, (old, current) in enumerate(zip(before, after)):
        if old == current:
            continue
        if (index >= prefix_size or old.get('role') != 'assistant' or old.get('complete') is not True
                or type(current.get('id')) is not str
                or re.fullmatch('[A-Za-z0-9_.:-]{1,160}', current['id']) is None
                or {key: value for key, value in old.items() if key != 'id'}
                != {key: value for key, value in current.items() if key != 'id'}):
            return False
    return True


def claim_history_search(root, payload, now, *, target_observed=False):
    """Remember navigation attempts across restarts without copying a result forward."""
    from .native_chart_followup import _directory, _private_file, pairs
    from .native_turn_batch import _write
    from .native_received_analysis import native_digest
    import os

    identity = {key: payload[key] for key in ('operation', 'request_sha256')}
    name = 'screening-history-checkpoint-' + native_digest(identity) + '.json'
    directory = _directory(root)
    prior = None
    try:
        try:
            raw = _private_file(directory, name, 4096)
        except FileNotFoundError:
            pass
        else:
            prior = json.loads(raw, object_pairs_hook=pairs)
            need(type(prior) is dict and set(prior) in ({*identity, 'started_at'},
                    {*identity, 'started_at', 'target_observed'})
                and all(prior[key] == value for key, value in identity.items())
                and type(prior['started_at']) in (int, float) and math.isfinite(prior['started_at'])
                and prior.get('target_observed', True) is True
                and 0 < prior['started_at'] <= now, 'SCREENING_HISTORY_CHECKPOINT_UNVERIFIED')
            if (not target_observed and not prior.get('target_observed')
                    and now - prior['started_at'] < HISTORY_RETRY_SECONDS):
                return False
    finally:
        os.close(directory)
    record = {**identity, 'started_at': now}
    if target_observed:
        need(prior is not None and prior['started_at'] == now, 'SCREENING_HISTORY_CHECKPOINT_UNVERIFIED')
        record['target_observed'] = True
    _write(root, name, record, replace=True)
    return True


def _technical_initial_return(entry):
    if type(entry) is not dict or type(entry.get('value')) is not dict:
        return False
    value = entry['value']
    chain = value.get('chain', [])
    return (entry.get('hook_source_sha256') in TECHNICAL_RETURN_HOOKS
        and value.get('phase') == 'INITIAL' and value.get('accepted_reply_sha256') is None
        and type(value.get('at')) in (int, float) and math.isfinite(value['at'])
        and value.get('followup_intent_sha256') == [] and type(chain) is list and len(chain) == 2
        and type(chain[1]) is dict
        and chain[1].get('class') == 'ReplyIncomplete' and chain[1].get('reason') == 'NEUROBRO_INPUT_UNREADABLE')


def _price_refused_initial_return(entry):
    if type(entry) is not dict or type(entry.get('value')) is not dict:
        return False
    value = entry['value']
    chain = value.get('chain')
    if not (entry.get('producer_source_sha256') == RETURN_FAILURE_PRODUCER
            and entry.get('hook_source_sha256') in ANALYSIS_RETURN_FAILURE_HOOKS
            and value.get('phase') == 'INITIAL' and value.get('accepted_reply_sha256') is None
            and value.get('followup_intent_sha256') == [] and 'gate_failure' not in value
            and type(value.get('at')) in (int, float) and math.isfinite(value['at'])
            and type(chain) is list and len(chain) == 2 and all(type(error) is dict for error in chain)):
        return False

    def frames(error):
        points = error.get('frames')
        if type(points) is list and all(type(point) is dict for point in points):
            return [(point.get('file'), point.get('function')) for point in points]
        return []

    outer, inner = chain
    dom = '/app/browser_runtime/dom.py'
    hook = '/app/agent/native_browser_hook.py'
    client = '/app/agent/dialogue_client.py'
    reason = 'DIALOGUE_PRICE_PROPOSAL_REFUSED'
    return (outer.get('class') == 'OutcomeUnknown' and outer.get('reason') is None
        and frames(outer) == [(hook, '_ask'), (dom, 'ask')]
        and inner.get('class') == 'DialogueError' and inner.get('reason') == reason
        and inner.get('message_sha256') == hashlib.sha256(reason.encode()).hexdigest()
        and inner.get('message_characters') == len(reason)
        and frames(inner) == [(dom, 'ask'), (hook, 'delegated_answer'), (hook, 'review'),
            (client, 'request'), (client, '_request')])


def _refused_capture(root, payload, capture):
    """A complete author reply before any accepted interpretation or follow-up."""
    rows = capture['rows']
    room = capture['room']
    scope = capture['operation_scope']
    witness = capture['room_witness']
    user = len(rows) - 2
    if not (user >= 0 and capture.get('room_initial_state') == 'BOUND'
            and capture.get('operation_completed') is False and capture.get('review_receipts') == []
            and capture.get('receipt_files') == {} and capture.get('file_tiles') == []
            and all(type(capture.get(name)) is int and capture[name] == 0
                for name in ('model_calls', 'provider_messages', 'uploads', 'orders_sent'))
            and all(witness.get(name) is True for name in (
                'journal_url_matches', 'same_loaded_room_verified', 'native_room_matches'))
            and witness.get('initial_screening_user_rows') == scope.get('user_rows') == [user]
            and witness.get('followup_user_rows') == [] and scope.get('unmatched_intents') == []
            and scope.get('initial_user') == scope.get('latest_user') == user
            and scope.get('reply_row') == user + 1 and rows[-2].get('role') == 'user'
            and rows[-1].get('role') == 'assistant' and rows[-1].get('complete') is True
            and type(rows[-1].get('text')) is str and rows[-1]['text'].strip()
            and all(row.get('attachments', []) == [] for row in rows[-2:])):
        return False
    target = history_target(rows, room, capture['rendered_prompt_receipt'], payload,
        root, capture['page_url'], 'BOUND')
    return target['strict_prefix_verified'] and target['target_matches'] == target['marker_mentions'] == 1


def _ended_capture_index(payload):
    from .native_received_analysis import native_digest
    key = native_digest({name: payload[name] for name in ('operation', 'request_sha256')})
    return 'screening-ended-capture-' + key + '.json'


def retain_ended_capture(root, payload, capture, saved):
    """Pin the first fully observed review for a refused initial response."""
    from .native_received_analysis import native_digest
    from .native_turn_batch import _write

    scope = capture.get('operation_scope', {})
    if (capture.get('status') != 'CONNECTED' or capture.get('errors') != []
            or capture.get('stage') != 'OBSERVED_WITHOUT_COMPLETION'
            or capture.get('stable_snapshot_reads') != 4 or scope.get('verified') is not True
            or scope.get('reply_complete') is not True or scope.get('unmatched_intents') != []):
        return
    ended = capture.get('screening_ended_return')
    if _price_refused_initial_return(ended) and _refused_capture(root, payload, capture):
        _write(root, _ended_capture_index(payload), saved)
        return
    reviews = capture.get('review_receipts', [])
    if (_technical_initial_return(ended) and len(reviews) == 1 and len(scope['user_rows']) == 1
            and reviews[0]['value'].get('transcript_sha256') == native_digest(
                capture['rows'][scope['initial_user']:scope['reply_row'] + 1])
            and reviews[0]['value'].get('model_operation', {}).get('state') == 'DONE'):
        _write(root, _ended_capture_index(payload), saved)


def _archived_approval_can_retire(prior, projected, reviews, *, now, record, live_rows, live_url, marker_seen):
    """Approve an old snapshot only for the worker's no-execution retirement."""
    import math
    from .native_received_analysis import native_digest
    if (len(reviews) != 1 or len(projected) != 2 or prior.get('room_initial_state') != 'BOUND'
            or not prior.get('room_witness', {}).get('journal_url_matches')
            or prior.get('receipt_files') != {} or prior.get('file_tiles') != []
            or prior.get('prepared_materials') or 'screening_terminal_error' in prior):
        return False
    finished = prior.get('finished_at')
    if type(finished) not in (int, float) or not math.isfinite(finished) or not 120 < now-finished <= 24*3600:
        return False
    scope = prior['operation_scope']
    if (scope.get('unmatched_intents') != [] or scope.get('user_rows') != [len(prior['rows'])-2]
            or scope.get('reply_row') != len(prior['rows'])-1):
        return False
    if marker_seen and live_url != record['url']:
        return False
    if live_url == record['url'] and live_rows:
        # A contradictory/advanced owned room must be read through the live path.
        old = prior['rows']
        if len(live_rows) > len(old):
            return False
        if not same_historical_prefix(old[:len(live_rows)], live_rows, len(live_rows)):
            last = live_rows[-1]
            index = len(live_rows)-1
            if (index == 0 or last.get('complete') is True or last.get('role') not in ('assistant', 'unknown')
                    or last.get('attachments') or type(last.get('text')) is not str
                    or old[index].get('role') != 'assistant' or not old[index]['text'].startswith(last['text'])
                    or not same_historical_prefix(old[:index], live_rows[:index], index)):
                return False
    review = reviews[0]['value']
    response = review.get('response', {})
    return (review.get('transcript_sha256') == native_digest(projected)
        and review.get('model_operation', {}).get('state') == 'DONE'
        and response.get('decision', {}).get('action') == 'SCREENING'
        and response.get('decision', {}).get('question') == ''
        and response.get('needs_followup') is False)


def retained_mini_rejection(root, payload, record, cached, now, monotonic, *,
        live_rows, live_url, reviews, receipt_files):
    """Read an already sealed rejected reply without navigating or sending."""
    import os
    from . import native_received_analysis as observer
    from .native_chart_followup import _directory, _private_file, pairs
    from .native_daily_room import identities, read_prefix_snapshot
    from .native_screening_recovery import NATIVE_DOM_SHA256
    from .neurobro_reply import ReplyIncomplete, parse_reply_for_payload

    if (reviews or receipt_files or live_url != record['url'] or not live_url.startswith('https://app.neurobro.ai/')
            or len(record.get('anchors') or []) < 2):
        return None
    ended = read_ended_return(root, payload)
    if ended is None:
        return None
    end = ended['value']; chain = end.get('chain')
    if (end.get('phase') != 'INITIAL' or end.get('accepted_reply_sha256') is not None
            or end.get('followup_intent_sha256') != [] or 'gate_failure' in end
            or not isinstance(chain, list) or len(chain) != 2 or not isinstance(chain[-1], dict)
            or chain[-1].get('class') != 'DialogueError' or chain[-1].get('reason') != 'DIALOGUE_MODEL_RESULT_INVALID'
            or type(end.get('at')) not in (int, float) or not 300 < now-end['at'] < 25*3600):
        return None
    saved_room = read_prefix_snapshot(root, record['day'], record['room_id'], record['anchors'])
    if not saved_room:
        return None
    anchor_pair = saved_room['value']['rows'][-2:]
    prompt = cached['rendered_prompt']; marker = payload['marker']
    if (anchor_pair[0].get('role') != 'user' or anchor_pair[0].get('text') != prompt
            or anchor_pair[1].get('role') != 'assistant' or anchor_pair[1].get('complete') is not True
            or prompt.count(marker) != 1):
        return None
    try:
        parse_reply_for_payload(anchor_pair[1]['text'], payload)
    except ReplyIncomplete as error:
        if str(error) != 'NEUROBRO_JSON_SUMMARY_INVALID':
            return None
    else:
        return None
    current = [i for i, row in enumerate(live_rows)
        if row.get('role') == 'user' and marker in row.get('text', '')]
    if current:
        if current != [len(live_rows) - 2] or live_rows[-2]['text'] != prompt:
            return None
        if not same_historical_prefix(anchor_pair,
                [{key: item for key, item in row.items() if key != 'attachments'} for row in live_rows[-2:]], 2):
            return None
    op_key = observer.digest({name: payload[name] for name in ('operation','request_sha256')})[:16]
    pattern = re.compile('received-analysis-observation-' + op_key + r'-([a-f0-9]{64})\.json')
    deadline = monotonic()+2
    folder = _directory(root)
    try:
        names=sorted((os.stat(name,dir_fd=folder,follow_symlinks=False).st_mtime_ns,name)
            for name in os.listdir(folder) if pattern.fullmatch(name))
        for _, name in dict.fromkeys(names[-96:][::-1]+names[:24]):
            if monotonic() >= deadline:
                return None
            try:
                raw = _private_file(folder,name,observer.MAX_CAPTURE)
                digest = hashlib.sha256(raw).hexdigest()
                if digest != pattern.fullmatch(name)[1]:
                    continue
                capture = json.loads(raw,object_pairs_hook=pairs)
                scope = capture.get('operation_scope') or {}
                rows = capture.get('rows') or []
                observed, finished = capture.get('observed_at'), capture.get('finished_at')
                if not (capture.get('operation') == payload['operation']
                        and capture.get('request_sha256') == payload['request_sha256']
                        and capture.get('payload_sha256') == observer.native_digest(payload)
                        and capture.get('native_source_sha256') == NATIVE_DOM_SHA256
                        and capture.get('room') == record and capture.get('page_url') == live_url
                        and capture.get('room_initial_state') == 'BOUND'
                        and capture.get('status') == 'CONNECTED' and capture.get('errors') == []
                        and capture.get('stage') == 'OBSERVED_WITHOUT_COMPLETION'
                        and capture.get('stable_snapshot_reads') == 4
                        and capture.get('screening_ended_return') == ended
                        and capture.get('rendered_prompt_receipt') == cached
                        and capture.get('review_receipts') == [] and capture.get('receipt_files') == {}
                        and scope.get('unmatched_intents') == []
                        and type(observed) in (int,float) and type(finished) in (int,float)
                        and end['at'] <= observed <= finished <= now
                        and len(rows) >= 2 and scope.get('user_rows') == [len(rows)-2]
                        and scope.get('reply_row') == len(rows)-1 and scope.get('reply_complete') is True
                        and all(row.get('attachments',[]) == [] for row in rows[-2:])):
                    continue
                selected = [{key:item for key,item in row.items() if key!='attachments'} for row in rows[-2:]]
                if identities(anchor_pair) != record['anchors'][-2:] or not same_historical_prefix(anchor_pair,selected,2):
                    continue
                result = observer._observation_result(capture,dict(capture_name=name,capture_sha256=digest,
                    capture_bytes=len(raw)),generic=True)
                result['retained_screening_mini_rejection'] = dict(anchor_pair=anchor_pair)
                return result
            except (OSError, ValueError, TypeError, KeyError):
                continue
    finally:
        os.close(folder)
    return None


def retained_reviewed_observation(root, payload, record, cached, reviews, now, monotonic, *,
        live_rows, live_url, marker_seen, receipt_files):
    """Reuse an immutable current review or original proof of a refused turn."""
    import os
    from . import native_received_analysis as observer
    from .native_chart_followup import _directory, _private_file, pairs
    from .native_screening_recovery import NATIVE_DOM_SHA256

    unreviewed_archive = (not reviews and not receipt_files
        and datetime.fromtimestamp(now, ZoneInfo('Asia/Jakarta')).date().isoformat() > record['day'])
    if not unreviewed_archive and (not reviews or receipt_files):
        return None

    # The same operation-bound namespace and private reader used by
    # review_identity_rows. Failed current observations cannot widen the scan.
    key = observer.digest({name: payload[name] for name in ('operation', 'request_sha256')})[:16]
    pattern = re.compile(r'received-analysis-observation-' + key + r'-([a-f0-9]{64})\.json')
    deadline = monotonic() + 1
    directory = _directory(root)
    try:
        try:
            ended = read_ended_return(root, payload)
        except (OSError, ValueError, TypeError, KeyError):
            ended = None  # Invalid return custody grants no archived recovery.
        technical = _technical_initial_return(ended)
        price_refused = unreviewed_archive and _price_refused_initial_return(ended)
        if not price_refused and not reviews:
            return None

        def read_capture(name):
            raw = _private_file(directory, name, observer.MAX_CAPTURE)
            digest = hashlib.sha256(raw).hexdigest()
            need(pattern.fullmatch(name)[1] == digest, 'SCREENING_HISTORY_CAPTURE_HASH_CHANGED')
            prior = json.loads(raw, object_pairs_hook=pairs)
            finished = prior.get('finished_at')
            scope = prior.get('operation_scope', {})
            archived = (technical and prior.get('screening_ended_return') == ended
                and scope.get('unmatched_intents') == [] and len(scope.get('user_rows', [])) == 1
                and len(reviews) == 1)
            if not (prior.get('kind') == KIND and prior.get('schema_version') == 2
                    and prior.get('operation') == payload['operation']
                    and prior.get('request_sha256') == payload['request_sha256']
                    and prior.get('payload_sha256') == observer.native_digest(payload)
                    and prior.get('native_source_sha256') == NATIVE_DOM_SHA256
                    and prior.get('stage') == 'OBSERVED_WITHOUT_COMPLETION' and prior.get('errors') == []
                    and prior.get('status') == 'CONNECTED' and prior.get('stable_snapshot_reads') == 4
                    and type(finished) in (int, float) and 0 <= now-finished
                    and (now-finished <= 120 or archived or price_refused or bool(reviews))
                    and scope.get('verified') is True and scope.get('reply_complete') is True
                    and prior.get('room') == record and prior.get('page_url') == record['url']
                    and prior.get('rendered_prompt_receipt') == cached and prior.get('review_receipts') == reviews):
                return None
            saved = dict(capture_name=name, capture_sha256=digest, capture_bytes=len(raw))
            if price_refused:
                if not (now-finished > 120 and prior.get('screening_ended_return') == ended
                        and ended['value']['at'] <= prior['observed_at'] <= finished
                        and _refused_capture(root, payload, prior)):
                    return None
                user = scope['initial_user']
                if marker_seen or (live_url == record['url'] and len(live_rows) > user):
                    # A partial reload may lag the original. A changed user,
                    # author text, or extra turn cannot corroborate the archive.
                    old = prior['rows']
                    if not (live_url == record['url'] and len(live_rows) in (user + 1, user + 2)
                            and same_historical_prefix(old[:user + 1], live_rows[:user + 1], user)):
                        return None
                    if len(live_rows) == user + 2:
                        latest = live_rows[-1]
                        if latest.get('complete') is True:
                            consistent = same_historical_prefix(old[-1:], live_rows[-1:], 1)
                        else:
                            consistent = (latest.get('role') in ('assistant', 'unknown')
                                and not latest.get('attachments') and type(latest.get('text')) is str
                                and old[-1]['text'].startswith(latest['text']))
                        if not consistent:
                            return None
                return prior, saved
            projected = observer._project_operation(prior)['rows']
            if _archived_approval_can_retire(prior, projected, reviews, now=now, record=record,
                    live_rows=live_rows, live_url=live_url, marker_seen=marker_seen):
                return prior, {**saved, 'retained_screening_approval': True}
            if marker_seen or not (now-finished <= 120 or archived):
                return None
            if any(item['value'].get('transcript_sha256') == observer.native_digest(projected)
                    and item['value'].get('model_operation', {}).get('state') == 'DONE'
                    and item['value'].get('response', {}).get('decision', {}).get('action') == 'SCREENING'
                    and item['value']['response'].get('needs_followup') is False
                    for item in reviews):
                return prior, saved
            return None

        if technical or price_refused:
            try:
                entry = json.loads(_private_file(directory, _ended_capture_index(payload), 4096),
                    object_pairs_hook=pairs)
                name = entry.get('capture_name') if type(entry) is dict else None
                indexed = read_capture(name) if type(name) is str and pattern.fullmatch(name) else None
            except (OSError, ValueError):
                indexed = None  # The index is a hint; its target is verified independently.
            if indexed is not None:
                return indexed
        recent = []
        with os.scandir(directory) as entries:
            for entry in entries:
                if monotonic() >= deadline:
                    return None
                if pattern.fullmatch(entry.name):
                    recent.append((entry.stat(follow_symlinks=False).st_mtime_ns, entry.name))
        names = [name for _, name in sorted(recent, reverse=True)[:8]]
        if technical or price_refused:
            # Older deployments did not index the first readable capture.
            floor = ended['value']['at'] * 1_000_000_000
            names.extend([name for timestamp, name in sorted(recent) if timestamp >= floor][:8])
        if reviews:
            names.extend(name for _, name in sorted(recent)[:8])
        for name in dict.fromkeys(names):
            if monotonic() >= deadline:
                return None
            result = read_capture(name)
            if result is not None:
                return result
    finally:
        os.close(directory)
    return None


def terminal_body_ui(body,rendered,marker):
    """Recognize the complete observed failure suffix, never quoted error text."""
    from .native_received_analysis import MAX_CAPTURE,text_sha
    if not(type(body)is str and type(rendered)is str and rendered
            and type(marker)is str and 0<len(body.encode())<=MAX_CAPTURE):return None
    body=body.replace('\r\n','\n')
    if body.count(rendered)!=1 or body.count(marker)!=1:return None
    suffix=body.split(rendered,1)[1]
    if re.fullmatch(TERMINAL_BODY_SUFFIX,suffix) is None:return None
    return dict(contract=TERMINAL_BODY_CONTRACT,body_text=body,body_sha256=text_sha(body),
        body_bytes=len(body.encode()),rendered_prompt_occurrences=1,marker_occurrences=1,suffix=suffix)


def read_terminal_body(raw,rendered,marker,*,diagnostics=None):
    """Passive rendered-body read on the existing actor; no Retry or navigation."""
    locator=getattr(raw.page,'locator',None)
    if not callable(locator):return None
    body=locator('body').inner_text(timeout=5000)
    ui=terminal_body_ui(body,rendered,marker)
    if (ui is None and type(diagnostics)is dict and type(body)is str
            and 'Neurobro tidak dapat menjawab pertanyaan ini'in body):
        diagnostics.update(kind='DIAGNOSTIC_ONLY_TERMINAL_UI_UNVERIFIED',body_tail=body[-4000:],
            body_sha256=hashlib.sha256(body.encode()).hexdigest(),body_bytes=len(body.encode()),
            rendered_prompt_occurrences=body.count(rendered),marker_occurrences=body.count(marker))
    return ui


def terminal_ui_authority(ui):
    """A terminal error is not pricing authority for unrelated page widgets."""
    authority = {key:ui[key]for key in('contract','suffix','rendered_prompt_occurrences','marker_occurrences')}
    # Full terminal parsing has already validated the layout. Compare only
    # the presence of the dollar display, keeping its newline and raw evidence.
    authority['suffix'] = re.sub(r'\n\$[0-9]+\.[0-9]{2}(?=\n?\Z)', '\n$<display>', authority['suffix'])
    return authority


def valid_terminal_ui(ui,rendered,marker):
    from .native_received_analysis import native_digest
    return bool(type(ui)is dict and type(ui.get('body_bytes'))is int
        and type(ui.get('rendered_prompt_occurrences'))is int and type(ui.get('marker_occurrences'))is int
        and native_digest(terminal_body_ui(ui.get('body_text'),rendered,marker))==native_digest(ui))


def terminal_error_proof(capture,payload,ui):
    """Bind a real posted user and terminal provider failure without an answer."""
    from .native_daily_room import identities
    from .native_received_analysis import native_digest,text_sha
    from .native_screening_recovery import NATIVE_DOM_SHA256
    validate(dict(action=OBSERVE,payload=payload))
    rows=capture.get('rows',[]);scope=capture.get('operation_scope',{});room=capture.get('room',{})
    rendered=capture.get('rendered_prompt_receipt',{}).get('rendered_prompt')
    initial=capture.get('room_witness',{}).get('initial_screening_user_rows')
    need(capture.get('kind')==KIND and capture.get('native_source_sha256')==NATIVE_DOM_SHA256
        and capture.get('operation')==payload['operation']and capture.get('request_sha256')==payload['request_sha256']
        and capture.get('payload_sha256')==native_digest(payload)and capture.get('status')=='CONNECTED'
        and capture.get('errors')==[]and capture.get('operation_completed')is False
        and capture.get('stage')=='OBSERVED_WITHOUT_COMPLETION'and capture.get('stable_snapshot_reads')==4)
    need(rows and initial==[len(rows)-1]and scope.get('initial_user')==scope.get('latest_user')==len(rows)-1
        and scope.get('user_rows')==initial and scope.get('reply_row')is None
        and scope.get('reply_complete')is False and scope.get('verified')is False
        and scope.get('unmatched_intents')==[]and rows[-1].get('role')=='user'
        and rows[-1].get('text')==rendered and rows[-1].get('attachments',[])==[]
        and capture.get('review_receipts')==[]and capture.get('receipt_files')=={}
        and capture.get('file_tiles')==[]and capture.get('prepared_materials')==[]
        and capture.get('room_witness',{}).get('native_room_matches')is True
        and capture.get('room_witness',{}).get('same_loaded_room_verified')is True
        and room.get('day')==payload['operation'][:10]and room.get('url')==capture.get('page_url')
        and type(room.get('room_id'))is str and re.fullmatch('[a-f0-9]{32}',room['room_id'])
        and type(room.get('url'))is str and room['url'].startswith('https://app.neurobro.ai/'))
    need(valid_terminal_ui(ui,rendered,payload['marker']))
    anchors=identities(rows)
    return dict(schema_version=1,kind=TERMINAL_ERROR_KIND,operation=payload['operation'],
        request_sha256=payload['request_sha256'],payload_sha256=native_digest(payload),marker=payload['marker'],
        native_source_sha256=NATIVE_DOM_SHA256,room={key:room[key]for key in('day','room_id','url')},
        rendered_prompt_sha256=text_sha(rendered),user_row=len(rows)-1,row_count=len(rows),
        row_identities=anchors,user_identity_sha256=anchors[-1],rows_identity_sha256=native_digest(anchors),
        prefix_identity_sha256=native_digest(anchors[:-1]),terminal_ui=copy.deepcopy(ui),
        observed_at=capture['observed_at'],stable_snapshot_reads=4)


def _terminal_error_name(day,room_id,anchors):
    from .native_received_analysis import native_digest
    return 'terminal-screening-error-'+native_digest(dict(day=day,room_id=room_id,anchors=anchors))+'.json'


def _late_terminal_ancestor(rows, record, payload, root):
    """Identify a single late assistant after a proved prior screening error."""
    import os
    from .native_chart_followup import _directory, _private_file, pairs
    from .native_daily_room import identities
    from .native_received_analysis import native_digest, text_sha
    from .native_screening_recovery import NATIVE_DOM_SHA256

    anchors = record['anchors']
    if not anchors or len(rows) != len(anchors) + 1:
        return None
    user, assistant = rows[-2:]
    if (user.get('role') != 'user' or user.get('attachments', []) != []
            or identities([user]) != [anchors[-1]] or type(user.get('text')) is not str
            or assistant.get('role') != 'assistant' or assistant.get('complete') is not True
            or assistant.get('attachments', []) != [] or type(assistant.get('id')) is not str
            or re.fullmatch('[A-Za-z0-9_.:-]{1,160}', assistant['id']) is None
            or any(row.get('id') == assistant['id'] for row in rows[:-1])
            or type(assistant.get('text')) is not str or not assistant['text'].strip()
            or payload['marker'] in assistant['text']):
        return None
    name = _terminal_error_name(record['day'], record['room_id'], anchors)
    pattern = r'(\d{4}-\d\d-\d\d:robot-v9:(?:0|[1-9]\d{0,11})):screening:(0|[1-9]\d{0,11}):[12]'
    try:
        directory = _directory(root)
        try:
            proof = json.loads(_private_file(directory, name, 8*1024*1024), object_pairs_hook=pairs)
        finally:
            os.close(directory)
        old = re.fullmatch(pattern, proof['operation'])
        new = re.fullmatch(pattern, payload['operation'])
        expected_marker = 'HARUN_' + text_sha(proof['operation'])[:32]
        age = proof['observed_at']
        need(old is not None and new is not None and old[1] == new[1]
            and int(old[2]) + 1 == int(new[2]) and proof['operation'][:10] == record['day']
            and proof['room'] == {key:record[key] for key in ('day','room_id','url')}
            and proof['kind'] == TERMINAL_ERROR_KIND and type(proof['schema_version']) is int
            and proof['schema_version'] == 1 and proof['native_source_sha256'] == NATIVE_DOM_SHA256
            and type(age) in (int, float) and math.isfinite(age) and 0 < age <= time.time()+5
            and type(proof['stable_snapshot_reads']) is int and proof['stable_snapshot_reads'] == 4
            and proof['row_identities'] == anchors and type(proof['row_count']) is int
            and proof['row_count'] == len(anchors) and type(proof['user_row']) is int
            and proof['user_row'] == len(anchors)-1
            and proof['user_identity_sha256'] == anchors[-1]
            and proof['rows_identity_sha256'] == native_digest(anchors)
            and proof['prefix_identity_sha256'] == native_digest(anchors[:-1])
            and proof['rendered_prompt_sha256'] == text_sha(user['text'])
            and proof['marker'] == expected_marker and user['text'].count(expected_marker) == 1
            and type(proof['request_sha256']) is str and re.fullmatch('[a-f0-9]{64}', proof['request_sha256'])
            and proof['request_sha256'] != payload['request_sha256']
            and valid_terminal_ui(proof['terminal_ui'], user['text'], expected_marker))
    except (OSError, KeyError, TypeError, ValueError):
        return None
    return {**{key:proof[key] for key in ('operation','request_sha256','rendered_prompt_sha256',
        'rows_identity_sha256','user_identity_sha256')}, 'assistant_sha256':text_sha(assistant['text'])}


def retain_terminal_error(root,proof,rendered):
    """Keep the first exact terminal observation; it never claims ledger closure."""
    import os
    from .native_turn_batch import _write
    from .native_chart_followup import _directory,_private_file,pairs
    name=_terminal_error_name(proof['room']['day'],proof['room']['room_id'],proof['row_identities'])
    _write(root,name,proof)
    directory=_directory(root)
    try:raw=_private_file(directory,name,8*1024*1024)
    finally:os.close(directory)
    old=json.loads(raw,object_pairs_hook=pairs)
    need(type(old)is dict and {key:value for key,value in old.items()if key not in('observed_at','terminal_ui')}==
        {key:value for key,value in proof.items()if key not in('observed_at','terminal_ui')}
        and valid_terminal_ui(old.get('terminal_ui'),rendered,old.get('marker'))
        and valid_terminal_ui(proof.get('terminal_ui'),rendered,proof.get('marker'))
        and terminal_ui_authority(old['terminal_ui'])==terminal_ui_authority(proof['terminal_ui'])
        and type(old.get('observed_at'))in(int,float)and 0<old['observed_at']<=proof['observed_at'])
    return name


def live_terminal_sample(room,payload,rendered):
    """Sample a posted screening failure; its native result remains UNKNOWN."""
    from .native_daily_room import identities
    from .native_screening_recovery import _native_source_digest,NATIVE_DOM_SHA256
    if room is None or getattr(room,'_connection',None) is None or getattr(room,'_prepared',False) is not True:return None
    validate(dict(action=OBSERVE,payload=payload))
    rows=room.full_turns();room.verify_prefix(rows)
    if (len(rows)!=room.offset+1 or rows[-1].get('role')!='user'
            or rows[-1].get('text')!=rendered or rows[-1].get('attachments',[])!=[]):return None
    selected=room._connection.execute('SELECT room_id,state FROM daily_rooms WHERE day=?',(room.day,)).fetchone()
    need(selected is not None and selected[0]==room.room_id and selected[1]=='SENT'
        and room.day==payload['operation'][:10]and _native_source_digest(room.native)==NATIVE_DOM_SHA256)
    ui=read_terminal_body(room.bridge,rendered,payload['marker'])
    if ui is None:return None
    return dict(operation=payload['operation'],request_sha256=payload['request_sha256'],
        room_id=room.room_id,url=room.bridge.page.url,row_identities=identities(rows),
        terminal_ui=terminal_ui_authority(ui))


def terminal_tail_for_successor(room,rows,payload):
    """Admit only a new native dispatch after an exactly observed failed tail.

    The ordinary worker owns the NOEXEC transition. This browser evidence
    attests the old UI outcome, never that the worker ledger was changed.
    The existing native hook checks the new dispatch before ask and Send.
    """
    import os
    from .native_daily_room import identities
    from .native_chart_followup import _directory,_private_file,pairs
    from .native_received_analysis import native_digest,text_sha
    from .native_screening_recovery import _native_source_digest,NATIVE_DOM_SHA256
    validate(dict(action=OBSERVE,payload=payload))
    anchors=identities(rows);name=_terminal_error_name(room.day,room.room_id,anchors)
    directory=_directory(room.store.root)
    try:
        try:raw=_private_file(directory,name,8*1024*1024)
        except FileNotFoundError:return False
    finally:os.close(directory)
    proof=json.loads(raw,object_pairs_hook=pairs);need(type(proof)is dict)
    old=proof.get('operation','')
    old_match=re.fullmatch(r'(\d{4}-\d{2}-\d{2}:robot-v9:(?:0|[1-9]\d{0,11})):screening:(0|[1-9]\d{0,11}):([12])',old)
    new_match=re.fullmatch(r'(\d{4}-\d{2}-\d{2}:robot-v9:(?:0|[1-9]\d{0,11})):screening:(0|[1-9]\d{0,11}):([12])',payload['operation'])
    fields={'schema_version','kind','operation','request_sha256','payload_sha256','marker','native_source_sha256',
        'room','rendered_prompt_sha256','user_row','row_count','row_identities','user_identity_sha256',
        'rows_identity_sha256','prefix_identity_sha256','terminal_ui','observed_at','stable_snapshot_reads'}
    need(type(proof)is dict and set(proof)==fields
        and all(type(proof.get(key))is int for key in('schema_version','row_count','user_row','stable_snapshot_reads'))
        and type(proof.get('observed_at'))in(int,float)and math.isfinite(proof['observed_at'])
        and 0<proof['observed_at']<=time.time()+5
        and all(type(proof.get(key))is str and re.fullmatch('[a-f0-9]{64}',proof[key])for key in('request_sha256','payload_sha256'))
        and old_match is not None and new_match is not None and old_match[1]==new_match[1]
        and int(new_match[2])==int(old_match[2])+1 and old[:10]==room.day
        and proof.get('kind')==TERMINAL_ERROR_KIND and proof.get('schema_version')==1
        and proof.get('native_source_sha256')==_native_source_digest(room.native)==NATIVE_DOM_SHA256
        and proof.get('room')==dict(day=room.day,room_id=room.room_id,url=room.bridge.page.url)
        and proof.get('row_identities')==anchors and proof.get('row_count')==len(rows)
        and proof.get('user_row')==len(rows)-1 and rows[-1].get('role')=='user'
        and rows[-1].get('attachments',[])==[]and proof.get('user_identity_sha256')==anchors[-1]
        and proof.get('rows_identity_sha256')==native_digest(anchors)
        and proof.get('prefix_identity_sha256')==native_digest(anchors[:-1])
        and proof.get('rendered_prompt_sha256')==text_sha(rows[-1]['text'])
        and proof.get('request_sha256')!=payload['request_sha256']
        and proof.get('marker')=='HARUN_'+text_sha(old)[:32]and proof.get('stable_snapshot_reads')==4)
    current_ui=read_terminal_body(room.bridge,rows[-1]['text'],proof['marker'])
    need(type(current_ui)is dict and valid_terminal_ui(proof.get('terminal_ui'),rows[-1]['text'],proof['marker'])
        and terminal_ui_authority(current_ui)==terminal_ui_authority(proof['terminal_ui']))
    return True


def read_ended_return(root,payload):
    """Passively retain the first native return; it never claims model success.

    The native producer links this immutable file exclusively on its first
    return failure. Keeping its exact bytes and pinned producer/hook identity
    lets the worker distinguish an ended interpretation from an uncertain Send.
    Only the worker's narrower stale-retirement validator grants any transition.
    """
    import os
    from pathlib import Path
    from .native_chart_followup import _directory,_private_file,pairs
    name='native-return-failure-'+payload['request_sha256']+'.json'
    directory=_directory(root)
    try:
        try:raw=_private_file(directory,name,65536)
        except FileNotFoundError:return None
    finally:os.close(directory)
    value=json.loads(raw,object_pairs_hook=pairs)
    need(type(value)is dict and value.get('schema_version')==1
        and type(value.get('schema_version'))is int
        and value.get('operation')==payload['operation']
        and value.get('request_sha256')==payload['request_sha256'],
        'SCREENING_RETURN_FAILURE_BINDING_UNVERIFIED')
    # These reviewed hooks retain the same no-further-send phase contract.
    # Refuse every other producer/hook pair; an unknown hook may reorder Send.
    source=Path(__file__).resolve().parent
    producer=hashlib.sha256((source/'native_turn_batch.py').read_bytes()).hexdigest()
    hook=hashlib.sha256((source/'native_browser_hook.py').read_bytes()).hexdigest()
    need((producer,hook)in RETURN_FAILURE_SOURCES,
        'SCREENING_RETURN_FAILURE_PRODUCER_CHANGED')
    canonical=json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    need(canonical==raw,'SCREENING_RETURN_FAILURE_BYTES_UNVERIFIED')
    return dict(kind=RETURN_FAILURE_KIND,name=name,sha256=hashlib.sha256(raw).hexdigest(),
        bytes=len(raw),producer_source_sha256=producer,hook_source_sha256=hook,value=value)


def review_identity_rows(root,payload,rows,witness,reviews,cached,record,page_url,observed_at,check):
    """Bind reloaded UUIDs to an existing complete private native observation.

    This witness never rewrites a review or aliases model operation IDs. It
    retains the old rows solely to check an already authored prior CLARIFY;
    current rows, IDs, room and text remain the live observation.
    """
    import os
    from . import native_received_analysis as observer
    from .native_chart_followup import _directory,_private_file,pairs
    initial=witness['initial_screening_user_rows']
    if len(initial)!=1 or witness.get('same_loaded_room_verified')is not True:return None
    current=rows[initial[0]:]
    if len(current)<4 or len(current)%2:return None
    ended=read_ended_return(root,payload)
    if ended is None:return None
    def semantic(row):
        return {key:value for key,value in row.items()if key!='id'}
    directory=_directory(root)
    key=observer.digest({name:payload[name]for name in('operation','request_sha256')})[:16]
    pattern='received-analysis-observation-'+key+'-'
    try:
        names=[]
        for name in os.listdir(directory):
            if not re.fullmatch(re.escape(pattern)+'[a-f0-9]{64}'+r'\.json',name):continue
            info=os.stat(name,dir_fd=directory,follow_symlinks=False)
            names.append((info.st_mtime_ns,name))
        # The earliest complete capture predates a restart. New failed reads
        # cannot push that evidence out of a fixed latest-N window.
        for _,name in sorted(names):
            check();raw=_private_file(directory,name,observer.MAX_CAPTURE)
            need(name==pattern+hashlib.sha256(raw).hexdigest()+'.json',
                'SCREENING_REVIEW_IDENTITY_SOURCE_HASH_CHANGED')
            source=json.loads(raw,object_pairs_hook=pairs)
            if not(type(source)is dict and source.get('kind')==KIND and source.get('schema_version')==2
                    and source.get('operation')==payload['operation']
                    and source.get('request_sha256')==payload['request_sha256']
                    and source.get('payload_sha256')==observer.native_digest(payload)
                    and source.get('native_source_sha256')=='30ea13cd51706b1db65620cdfb5f8db6dec1c9b3b8a20c9b7ca1d6c9db07f72e'
                    and source.get('status')=='CONNECTED'and source.get('errors')==[]
                    and source.get('stage')=='OBSERVED_WITHOUT_COMPLETION'
                    and source.get('operation_completed')is False
                    and type(source.get('finished_at'))in(int,float)
                    and 0<source['finished_at']<=observed_at
                    and source.get('stable_snapshot_reads')==4
                    and source.get('operation_scope',{}).get('verified')is True
                    and source['operation_scope'].get('reply_complete')is True
                    and source['operation_scope'].get('unmatched_intents')==[]
                    and source.get('screening_review_identity')is None):continue
            prior=observer._project_operation(source);old=prior.get('rows',[])
            if (len(old)!=len(current)or any(semantic(left)!=semantic(right)for left,right in zip(old,current))
                    or prior.get('rendered_prompt_receipt')!=cached or prior.get('page_url')!=page_url
                    or any(prior.get('room',{}).get(name)!=record.get(name)for name in('day','room_id','url'))
                    or prior.get('review_receipts')!=reviews):continue
            changed=[index for index,(left,right)in enumerate(zip(old,current))if left!=right]
            need(changed and all(index%2==1 and old[index].get('complete')is True
                and current[index].get('complete')is True and type(current[index].get('id'))is str
                and re.fullmatch('[A-Za-z0-9_.:-]{1,160}',current[index]['id'])for index in changed),
                'SCREENING_REVIEW_IDENTITY_CHANGE_UNVERIFIED')
            projection=observer.canonical(prior)
            return dict(kind=REVIEW_IDENTITY_KIND,source_capture_name=name,
                source_capture_sha256=hashlib.sha256(raw).hexdigest(),source_capture_bytes=len(raw),
                source_observation=prior,source_observation_sha256=hashlib.sha256(projection).hexdigest(),
                source_observation_bytes=len(projection),changed_assistant_rows=changed,
                ended_return_sha256=ended['sha256'])
    finally:os.close(directory)
    return None


def validate(value):
    from .neurobro_reply import screening_public_exclusions_valid, screening_research_pool_valid
    from .native_screening_recovery import canonical,digest,text_sha,_FIELDS
    fields={'action','payload'}
    need(type(value)is dict and value.get('action')in(OBSERVE,REVIEW))
    if value['action']==REVIEW:fields|={'source_capture_name','source_capture_sha256','source_capture_bytes','source_observation_sha256'}
    need(set(value)==fields);payload=value['payload'];need(type(payload)is dict and set(payload)==_FIELDS)
    match=re.fullmatch(r'(\d{4}-\d{2}-\d{2}):robot-v9:(0|[1-9]\d{0,11}):screening:(0|[1-9]\d{0,11}):([12])',payload['operation'])
    need(match is not None)
    from datetime import date
    date.fromisoformat(match[1]);count=int(match[4]);schema=payload['output_schema']
    need(payload['provider']=='NEUROBRO_WEB' and payload['contract_version']=='neurobro-browser-decision-v2'
        and payload['marker']=='HARUN_'+text_sha(payload['operation'])[:32]
        and type(payload['prompt'])is str and 0<len(payload['prompt'])<=16000
        and type(schema)is dict and schema.get('required')==['symbols'] and schema.get('additionalProperties')is False)
    limits=schema.get('properties',{}).get('symbols',{})
    need(limits.get('type')=='array' and limits.get('minItems')==count and limits.get('maxItems')==count
        and limits.get('uniqueItems')is True and limits.get('items',{}).get('type')=='string'
        and limits['items'].get('pattern')==r'^[A-Z0-9]{2,18}USDT$')
    context=payload['context']
    if int(match[3])==0:need(context is None)
    else:
        need(type(context)is dict and set(context)-{'public_excluded_symbols', 'research_pool'}=={'requested_count','excluded_symbols','replacement_instruction'}
            and type(context['requested_count'])is int and context['requested_count']==count
            and type(context['excluded_symbols'])is list
            and context['excluded_symbols']==sorted(set(context['excluded_symbols']))
            and all(type(symbol)is str and re.fullmatch('[A-Z0-9]{2,18}USDT',symbol)for symbol in context['excluded_symbols'])
            and context['replacement_instruction']in ('Choose different Binance USD-M USDT perpetual coins that are not in excluded_symbols.',
                'Choose final Binance USD-M USDT perpetual coins for per-symbol analysis; excluded_symbols are active exposures only.')
            and (context['replacement_instruction']!='Choose final Binance USD-M USDT perpetual coins for per-symbol analysis; excluded_symbols are active exposures only.'
                or 'public_excluded_symbols'in context)
            and screening_public_exclusions_valid(context) and screening_research_pool_valid(context))
    need(payload['request_sha256']==digest({key:item for key,item in payload.items()if key!='request_sha256'})
        and len(canonical(payload))<=393216)
    if value['action']==REVIEW:
        for key in ('source_capture_sha256','source_observation_sha256'):
            need(type(value[key])is str and re.fullmatch('[a-f0-9]{64}',value[key]))
        key=digest({key:payload[key]for key in('operation','request_sha256')})[:16]
        need(value['source_capture_name']=='received-analysis-observation-'+key+'-'+value['source_capture_sha256']+'.json'
            and type(value['source_capture_bytes'])is int and 0<value['source_capture_bytes']<=8*1024*1024)
    return payload


def _rendered_review_followups(value, rows, payload, room):
    """Render the exact variants that a bound screening review could have posted."""
    from .dialogue_service import (DialogueError, screening_model_operation,
        validate_conversation_context, validate_result, validate_web_question)
    from .native_data_files import final_json_prompt
    from .native_received_analysis import native_digest, text_sha
    from .native_screening_recovery import clarification
    from .neurobro_reply import (ReplyIncomplete, parse_reply_for_payload, screening_interpretation,
        screening_excluded_followup, screening_clarification_question)

    request, response, model = (value.get(key) for key in ('request', 'response', 'model_operation'))
    if not all(type(item) is dict for item in (request, response, model)):
        return None
    context = request.get('conversation_context')
    if not (type(context) is dict and type(context.get('turns')) is list and len(context['turns']) == len(rows)):
        return None
    try:
        sent_rows = validate_conversation_context(request)
        reply = rows[-1]['text']
        reply_sha = text_sha(reply)
        transcript = native_digest(sent_rows)
        identity = native_digest(dict(operation=payload['operation'],
            request_sha256=payload['request_sha256'], reply_sha256=reply_sha,
            phase='SCREENING', transcript_sha256=transcript))
        conversation = 'neurobro:' + room['day'] + ':' + room['room_id']
        if not (type(sent_rows) is list and same_historical_prefix(sent_rows, rows, len(rows))
                and all(row.get('attachments', []) == [] for row in sent_rows)
                and context['native_operation'] == payload['operation']
                and context['native_request_sha256'] == payload['request_sha256']
                and value['kind'] == 'NATIVE_SCREENING_MINI_REVIEW_V1'
                and value['operation'] == payload['operation']
                and value['request_sha256'] == payload['request_sha256']
                and value['payload_sha256'] == native_digest(payload)
                and value['context_sha256'] == native_digest(payload.get('context'))
                and value['transcript_sha256'] == transcript
                and request['request_id'] == value['request_id'] == identity
                and request['phase'] == value['phase'] == 'SCREENING'
                and request['reply'] == reply and request['reply_sha256'] == value['reply_sha256'] == reply_sha
                and request['conversation_id'] == value['conversation_id'] == conversation
                and request['gate'] == {'robot_on': True, 'native_dispatch_verified': True}
                and set(model) == {'operation_id', 'kind', 'request_hash', 'state', 'result', 'updated_at'}
                and model['kind'] == 'DELEGATED_MODEL_DIALOGUE' and model['state'] == 'DONE'
                and type(model['request_hash']) is str and re.fullmatch('[a-f0-9]{64}', model['request_hash'])
                and type(model['updated_at']) in (int, float) and math.isfinite(model['updated_at'])
                and type(value['observed_at']) in (int, float) and math.isfinite(value['observed_at'])
                and 0 < model['updated_at'] <= value['observed_at']
                and screening_model_operation(model['operation_id'], request['request_id'])
                and json.loads(model['result']) == response):
            return None
        validate_result(response, request)
        decision = response['decision']
        count = int(payload['operation'][-1])
        capacity = 'satu coin' if count == 1 else 'dua coin'
        policies = (True,) if 'public_excluded_symbols' in (payload['context'] or {}) else (True, False)
        if decision['action'] == 'SCREENING':
            try:
                screening_interpretation(reply, payload, request, response, sent_rows)
            except ReplyIncomplete as error:
                if str(error) == 'NEUROBRO_SCREENING_EXCLUDED_SYMBOL':
                    questions = [screening_excluded_followup(payload, decision['symbols'], count, live=live)
                        for live in policies]
                elif str(error) == 'NEUROBRO_SCREENING_COUNT_MISMATCH':
                    questions = [('Kapasitas saat ini meminta ' + capacity + '. Pertahankan pilihan yang sudah jelas '
                        'dan lengkapi jumlah coin yang belum terpenuhi, lalu nyatakan pilihan final. '
                        'Belum perlu memberikan level setup sebelum chart coin tersebut dikirim.')]
                else:
                    return None
            else:
                return None
        elif response['needs_followup'] is True and decision['action'] == 'CLARIFY':
            questions = []
            for live in policies:
                try:
                    question = validate_web_question(
                        screening_clarification_question(payload, decision['question'], live=live), request)
                except DialogueError:
                    question = ('Mohon ringkas coin pilihanmu sesuai kapasitas yang diminta '
                        'dalam bentuk COIN: simbol USDT Perpetual.')
                questions.append(question)
        elif response['needs_followup'] is False:
            try:
                parse_reply_for_payload(reply, payload)
            except ReplyIncomplete:
                questions = [clarification(count)]
            else:
                return None
        else:
            return None
        # Compare the expected public variant to the observed turn. Neither the
        # retained Mini request nor the actual WEB text is rewritten or sent.
        return {final_json_prompt(payload, question) for question in questions}
    except (DialogueError, KeyError, TypeError, ValueError):
        return None


def operation_scope(rows,witness,reviews,payload,*,identity_rows=None,room=None):
    from .native_received_analysis import native_digest,text_sha
    from .native_screening_recovery import clarification
    from .neurobro_reply import parse_reply_for_payload
    initial=witness['initial_screening_user_rows']
    if len(initial)!=1:return dict(verified=False,initial_user=None,latest_user=None,user_rows=[],reply_row=None,reply_complete=False,unmatched_intents=[],reason='INITIAL_PROMPT_NOT_FOUND' if not initial else 'INITIAL_PROMPT_NOT_UNIQUE')
    start=initial[0];users=[start];index=start
    while index+2<len(rows):
        prefix=rows[start:index+2];following=rows[index+2]
        review_prefix=identity_rows[:index-start+2]if identity_rows is not None else prefix
        if following.get('role')!='user':break
        questions=[]
        for entry in reviews:
            value=entry['value']
            questions.extend(_rendered_review_followups(value, prefix, payload, room) or ())
            if value.get('transcript_sha256')!=native_digest(review_prefix):continue
            response=value.get('response',{})
            if response.get('needs_followup')is True and response.get('decision',{}).get('action')=='CLARIFY':
                questions.append(response['decision'].get('question'))
            elif response.get('needs_followup')is False:
                questions.append(clarification(int(payload['operation'][-1])))
        # Keep the existing deterministic coin-summary recovery contract too.
        # It is independently checked against both actual authored selections.
        if index==start and index+3<len(rows) and following.get('text')==clarification(int(payload['operation'][-1])):
            try:
                if parse_reply_for_payload(rows[index+1]['text'],payload)==parse_reply_for_payload(rows[index+3]['text'],payload):
                    questions.append(following['text'])
            except (ValueError,KeyError):pass
        if following.get('text')not in questions:break
        index+=2;users.append(index)
    reply=index+1 if index+1<len(rows)else None
    complete=reply is not None and rows[reply].get('role')=='assistant' and rows[reply].get('complete')is True
    verified=bool(witness['same_loaded_room_verified'] and reply==len(rows)-1 and complete)
    pending = witness['same_loaded_room_verified'] and (reply is None or (
        reply == len(rows)-1 and rows[reply].get('role') in ('assistant', 'unknown') and not complete))
    return dict(verified=verified,initial_user=start,latest_user=index,user_rows=users,reply_row=reply,
        reply_complete=complete,unmatched_intents=[],reason=None if verified else (
            'SCREENING_REPLY_NOT_COMPLETE' if pending else 'SCREENING_TRANSCRIPT_UNVERIFIED'))


def review_received(actor,delegated,value):
    """Authenticated scheduler authorizes Mini only; WEB Send stays forbidden."""
    from . import native_received_analysis as observer
    from .native_received_continuation import _semantic
    from .native_chart_followup import _directory,_private_file,pairs
    from .native_daily_room import identities
    from .native_analysis_receipt import read_reviews
    import os
    payload=validate(value);observer._gate(actor);room=delegated.daily_room;need(room is not None)
    directory=_directory(room.store.root)
    try:raw_source=_private_file(directory,value['source_capture_name'],observer.MAX_CAPTURE)
    finally:os.close(directory)
    need(len(raw_source)==value['source_capture_bytes'] and hashlib.sha256(raw_source).hexdigest()==value['source_capture_sha256'])
    source=json.loads(raw_source,object_pairs_hook=pairs)
    need(observer.digest(observer._project_operation(source))==value['source_observation_sha256'])
    current_result=observer.observe(actor,delegated,dict(action=OBSERVE,payload=payload))
    need(current_result.get('retained_screening_end') is not True
        and current_result.get('retained_screening_mini_rejection') is None)
    directory=_directory(room.store.root)
    try:current=json.loads(_private_file(directory,current_result['capture_name'],observer.MAX_CAPTURE),object_pairs_hook=pairs)
    finally:os.close(directory)
    need(current_result['error_count']==0 and current['status']=='CONNECTED'
        and current['stage']=='OBSERVED_WITHOUT_COMPLETION' and current['stable_snapshot_reads']==4
        and _semantic(source)==_semantic(current) and current['operation_scope']['verified']is True)
    scope=current['operation_scope'];all_rows=current['rows'];rows=copy.deepcopy(all_rows[scope['initial_user']:])
    need(rows and len(rows)%2==0 and all(row.get('attachments',[])==[]for row in rows))
    def readonly_permission():
        observer._gate(actor)
        return delegated.bridge.status()=='CONNECTED' and delegated.bridge.page.url==current['page_url']
    def forbidden():raise ValueError('SCREENING_RECOVERY_REVIEW_ONLY_SEND_FORBIDDEN')
    seed=dict(rows=rows,turn_names=[[]for _ in range(len(rows)//2)],prompt=current['rendered_prompt_receipt']['rendered_prompt'],
        followup_intents=[],completed_intents=[],bound_charts=[],before_upload=forbidden,before_send=forbidden,review_only=True)
    raw=delegated.bridge;old=(raw.operation_deadline,raw._operation_contract)
    deadline=raw.clock()+90
    raw.operation_deadline=deadline;raw._operation_contract=raw._dom_contract
    try:
        if delegated.native_turn_batch is not None:delegated.native_turn_batch.begin(payload)
        with room.operation(payload):
            record=current['room'];selected=room._connection.execute('SELECT room_id,state,binding FROM daily_rooms WHERE day=?',(record['day'],)).fetchone()
            need(selected is not None and selected[0]==record['room_id'] and selected[1]=='BOUND')
            need(identities(room.full_turns())==identities(all_rows))
            room.day=record['day'];room.room_id=record['room_id'];room._binding=json.loads(selected[2])
            room.offset=scope['initial_user'];room.prefix=identities(all_rows[:room.offset]);room._prepared=False
            try:result=delegated._ask(payload,readonly_permission,deadline=deadline,_received=seed)
            except ValueError as error:
                if str(error)!='SCREENING_RECOVERY_RECEIVED_REPLY_INCOMPLETE':raise
                return dict(kind=INCOMPLETE,operation=payload['operation'],request_sha256=payload['request_sha256'],
                    operation_completed=False,review_receipts=read_reviews(room.store.root,payload))
        return dict(kind=REVIEW_KIND,operation=payload['operation'],request_sha256=payload['request_sha256'],
            native_result={**{key:payload[key]for key in('operation','marker','request_sha256')},**result},
            received_at=time.time(),review_receipts=read_reviews(room.store.root,payload))
    finally:raw.operation_deadline,raw._operation_contract=old
