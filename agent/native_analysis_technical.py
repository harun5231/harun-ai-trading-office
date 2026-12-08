"""Passive terminal-technical continuation evidence; no Send or trade operations.

Call only from the existing native observation path while the actor claim and
room lock are held. The caller supplies the *actual* native admission and first
Send file descriptors, not arbitrary paths or data supplied by a client.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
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
                     stopped, sample_idle, clock_load, clock_create, idle_observed_at=None):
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
    sampled_at=v['observed'] if idle_observed_at is None else idle_observed_at
    if not _time(sampled_at) or not v['observed']<=sampled_at<=v['finished']:
        return None
    clock_id = 'analysis-technical-idle-' + native_digest(v['context']) + '.json'
    first = clock_load(clock_id)
    if first is None:
        clock_create(clock_id, dict(kind=CLOCK, binding=v['context'], observed_at=sampled_at))
        return None
    first_at = first.get('observed_at')
    if (first != dict(kind=CLOCK, binding=v['context'], observed_at=first_at)
        or not _time(first_at) or not v['grant']['expires_at'] < first_at <= sampled_at - IDLE_RECHECK_SECONDS):
        return None
    if capture_entry['observation_sha256'] != _sha(canonical(capture)):
        return None
    base,ctx,grant=v['base'],v['context'],v['grant']
    value=dict(schema_version=1, kind=KIND, terminal_reason='NEUROBRO_INPUT_UNREADABLE',
        source_observation_sha256=grant['source_observation_sha256'],
        capture_name=capture_entry['capture_name'], capture_sha256=capture_entry['capture_sha256'],
        observation_sha256=capture_entry['observation_sha256'], readback_at=first_at,
        first_idle_at=first_at, idle_rechecked_at=sampled_at, exclusive_actor_read=True,
        activity='IDLE_NO_PENDING_SEND', admission=admission, first_send=first_send, stopped=stopped,
        **{k:ctx[k] for k in ('operation','request_sha256','grant_id','attempt',
            'reply_sha256','receipt_files_sha256','last_followup_sequence')})
    return _entry(base+'.'+capture_entry['capture_sha256']+'.technical-terminal.json',value)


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

def positive_idle(room, raw, native, capture):
    """One same-room, defined-composer sample; never click, navigate or type."""
    from .native_daily_room import identities
    offset=capture.get('row_offset')
    if type(offset)is not int or offset<0 or raw.page.url!=capture['page_url']:
        return None
    if raw.status(maintenance_allowed=lambda:False)!='CONNECTED':
        return None
    full=room.full_turns()
    if identities(full[offset:])!=identities(capture['rows']) or len(full)!=offset+len(capture['rows']):
        return None
    contract=raw._dom_contract
    result=raw.page.locator('body').evaluate("""(body,c)=>{
        const shown=e=>e.getClientRects().length>0 && getComputedStyle(e).visibility==='visible';
        const buttons=[...body.querySelectorAll('button')].filter(shown);
        if(buttons.some(e=>/^(Stop|Stop generating|Hentikan|Berhenti menghasilkan)$/i.test(
            (e.getAttribute('aria-label')||e.title||e.innerText||'').trim()) ||
            e.querySelector('svg.lucide-circle-stop, svg.lucide-square-stop')))return false;
        const inputs=[...body.querySelectorAll(c.composer)].filter(shown);
        const sends=[...body.querySelectorAll(c.send)].filter(e=>shown(e)&&e.matches('button')&&e.querySelector('svg.lucide-arrow-up'));
        return inputs.length===1 && inputs[0].value==='' && !inputs[0].disabled &&
            inputs[0].getAttribute('aria-disabled')!=='true' && sends.length===1 &&
            (sends[0].disabled || sends[0].getAttribute('aria-disabled')==='true')
    }""",dict(composer=contract.composer,send=contract.send),timeout=4000)
    return native_digest(capture['rows']) if result is True else None


def descriptor_file(root, name):
    """Verified private file descriptor; caller supplies only native generated names."""
    from .native_chart_followup import _directory,_private_file,pairs
    directory=_directory(root)
    try:
        try: raw=_private_file(directory,name,262144)
        except FileNotFoundError:return None
    finally: os.close(directory)
    entry=_entry(name,json.loads(raw,object_pairs_hook=pairs))
    if len(raw)!=entry['bytes'] or _sha(raw)!=entry['sha256']:
        raise ValueError('ANALYSIS_TECHNICAL_NATIVE_BYTES_CHANGED')
    return entry


def marked_attempt(root,payload,base):
    admission=descriptor_file(root,base+'.admitted.json')
    first_send=descriptor_file(root,base+'.send-attempted.json')
    if admission is None or first_send is None:
        return None
    a=admission['value']['grant'];f=first_send['value']
    if any(a.get(k)!=payload[k] or f.get(k)!=payload[k] for k in ('operation','request_sha256')):
        return None
    if any(descriptor_file(root,base+suffix) is not None for suffix in ('.completed.json','.closed-not-sent.json')):
        return None
    return admission,first_send


def record_stop_if_verified(actor, delegated, payload, base, error):
    """An explicit, caught no-progress stop can save evidence, never a result."""
    from . import native_received_analysis as reader
    from .native_received_continuation import _write
    from .neurobro_reply import ReplyIncomplete
    if not isinstance(error,ReplyIncomplete) or str(error)!='NEUROBRO_CLARIFICATION_NO_PROGRESS':
        return False
    _gate(actor)
    root=delegated.daily_room.store.root
    markers=marked_attempt(root,payload,base)
    if markers is None:
        return False
    observation=reader.observe(actor,delegated,dict(action=reader.GENERIC_ACTION,payload=payload))
    proof=observation.get('observation')
    if type(proof)is not dict:
        return False
    import time
    seal=stopped_receipt(actor,proof,payload,*markers,reason=str(error),stopped_at=time.time())
    if seal is None:
        return False
    _write(root,seal['name'],seal['value'])
    return True


def read_idle_custody(actor, room, raw, native, projected, payload):
    """Match the one original native stopped attempt, then sample idle only."""
    from .native_chart_followup import _directory
    import time
    _gate(actor)
    if (projected.get('operation_scope',{}).get('verified')is not True
        or projected.get('status')!='CONNECTED' or projected.get('errors')
        or not projected.get('room_witness',{}).get('same_loaded_room_verified')):
        return None
    root=room.store.root
    directory=_directory(root)
    pattern=re.compile(r'(analysis-continuation-[a-f0-9]{64}(?:\.[1-9][0-9]*)?)\.technical-stopped\.json')
    try:
        names=[name for name in os.listdir(directory)if pattern.fullmatch(name)]
    finally:os.close(directory)
    if len(names)>512:
        return None
    found=[]
    for name in names:
        stop=descriptor_file(root,name)
        if stop is None or any(stop['value'].get(k)!=payload[k]for k in ('operation','request_sha256')):
            continue
        markers=marked_attempt(root,payload,pattern.fullmatch(name)[1])
        if markers is None:
            return None
        found.append((*markers,stop))
    if len(found)!=1:
        return None
    admission,send,stop=found[0]
    t=admission['value']['grant']['expires_at']
    if projected['observed_at']<=t:
        return None
    samples=[]
    for i in range(4):
        if i:
            raw.page.wait_for_timeout(250)
        _gate(actor)
        witness=positive_idle(room,raw,native,projected)
        if witness is None:
            return None
        samples.append(witness)
    return admission,send,stop,tuple(samples),time.time()


def terminal_from_idle(actor, room, projected, envelope, payload, observed_idle):
    """Seal a current technical readback next to, not inside, its observation hash."""
    from .native_turn_batch import _write as create_once
    from .native_analysis_terminal import _read_json
    from .native_received_continuation import _write
    if observed_idle is None:
        return None
    admission,send,stop,samples,checked=observed_idle
    root=room.store.root
    stream=iter(samples)
    entry=terminal_receipt(actor,projected,payload,envelope,admission,send,stopped=stop,
        sample_idle=lambda:next(stream,None),clock_load=lambda n:_read_json(root,n),
        clock_create=lambda n,v:create_once(root,n,v),idle_observed_at=checked)
    if entry is None:
        return None
    try:
        _write(root,entry['name'],entry['value'])
    except FileExistsError:
        # This immutable file is for one capture; never replace it after a
        # conflicting run or synthesize a fresh observation from the old bytes.
        previous=descriptor_file(root,entry['name'])
        if previous!=entry:
            return None
    return entry
