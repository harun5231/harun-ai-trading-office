"""Observe an already sent analysis on the existing native page thread.

This bounded incident reader never sends, uploads, calls Mini, or completes a
research request. It can seal an uncertain SENT room only from its actual
complete stable native reply and exact prior journal prefix. All current text
is retained privately before a compact result leaves the actor; no old HOLD
becomes a new decision.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import stat
import threading
import time

from .native_daily_room import DailyRoom, DailyRoomUnavailable, identities
from .native_file_upload import FILE_WITNESS
from .neurobro_reply import advisory_analysis, analysis_prompt_bound, archived_analysis_prompt
from .native_chart_followup import _directory, _private_file, pairs

ACTION = 'ANALYSIS_HOLD_OBSERVE'
GENERIC_ACTION = 'ANALYSIS_RECEIVED_OBSERVE'
GENERIC_KIND = 'NATIVE_RECEIVED_ANALYSIS_OBSERVATION_V2'
KIND = 'NATIVE_RECEIVED_ANALYSIS_OBSERVATION_V1'
OPERATION = '2026-11-05:robot-v9:0:analysis-v9:RUNEUSDT'
REQUEST_SHA256 = 'f34e17915e4803937cae648e2fb9aa8d46c77e6ab794a9a27dc9e5dd85b8c50b'
MAX_CAPTURE = 8 * 1024 * 1024
_FIELDS = {'operation', 'marker', 'provider', 'contract_version', 'prompt', 'output_schema', 'context', 'request_sha256'}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode('utf-8')


def digest(value): return hashlib.sha256(canonical(value)).hexdigest()
def native_digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),
        ensure_ascii=True,allow_nan=False).encode('ascii')).hexdigest()
def text_sha(value): return hashlib.sha256(value.encode()).hexdigest()


def need(value, code='RECEIVED_ANALYSIS_OBSERVATION_UNVERIFIED'):
    if not value: raise ValueError(code)


def is_observation(value):
    return type(value) is dict and value.get('action') in (ACTION, GENERIC_ACTION,'SCREENING_RECEIVED_OBSERVE')


def validate(value):
    if type(value)is dict and value.get('action')=='SCREENING_RECEIVED_OBSERVE':
        from .native_received_screening import validate as screening_request
        return screening_request(value)
    need(type(value) is dict and set(value) == {'action', 'payload'}
         and value['action'] in (ACTION, GENERIC_ACTION))
    payload = value['payload']
    need(type(payload) is dict and set(payload) == _FIELDS)
    operation, request = payload['operation'], payload['request_sha256']
    match = re.fullmatch(r'(\d{4}-\d{2}-\d{2}):robot-v9:(?:0|[1-9]\d{0,11}):analysis-v9:([A-Z0-9]{1,18}USDT)', operation)
    need(match is not None)
    from datetime import date
    date.fromisoformat(match[1])
    need(type(request) is str and re.fullmatch('[a-f0-9]{64}',request)
         and payload['provider'] == 'NEUROBRO_WEB'
         and payload['contract_version'] == 'neurobro-browser-decision-v2'
         and payload['marker'] == 'HARUN_' + text_sha(operation)[:32]
         and type(payload['context']) is dict and payload['context'].get('symbol') == match[2]
         and type(payload['output_schema']) is dict
         and set(payload['output_schema'].get('required', [])) == {
             'symbol', 'side', 'limit_entry', 'take_profit', 'stop_loss', 'risk_reward'})
    body = {key: item for key, item in payload.items() if key != 'request_sha256'}
    need(len(canonical(body)) <= 393216 and digest(body) == request)
    if value['action'] == ACTION:
        need(operation == OPERATION and request == REQUEST_SHA256)
    else:
        need(payload['context'].get('source') == 'Binance Futures')
    return payload


def _gate(actor):
    need(actor.thread.ident == threading.get_ident() and actor.claim.locked(),
         'RECEIVED_ANALYSIS_ACTOR_OWNERSHIP_REQUIRED')
    need(not actor.stopping.is_set() and actor._mode() == 'AUTOMATION'
         and not actor.sessions.active(), 'RECEIVED_ANALYSIS_BROWSER_NOT_AUTOMATIC')


def _save(root, capture):
    raw = canonical(capture)
    need(0 < len(raw) <= MAX_CAPTURE, 'RECEIVED_ANALYSIS_CAPTURE_TOO_LARGE')
    key = digest({key:capture[key] for key in ('operation','request_sha256')})[:16]
    name = 'received-analysis-observation-' + key + '-' + hashlib.sha256(raw).hexdigest() + '.json'
    directory = _directory(root); temporary = '.received-analysis-' + os.urandom(16).hex() + '.tmp'
    try:
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600,
                     dir_fd=directory)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        try:
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory,
                    follow_symlinks=False)
            os.fsync(directory)
        except FileExistsError:
            pass
        os.unlink(temporary, dir_fd=directory)
        need(_private_file(directory, name, MAX_CAPTURE) == raw)
        return dict(capture_name=name, capture_sha256=hashlib.sha256(raw).hexdigest(),
                    capture_bytes=len(raw))
    finally:
        try: os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError: pass
        os.close(directory)


def _receipts(root, payload):
    # Fixed native receipt directory/key; the caller cannot select a path.
    key = hashlib.sha256(json.dumps({key:payload[key] for key in ('operation','request_sha256')},
        sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()).hexdigest()
    parent = _directory(root); directory = None
    try:
        try:
            directory = os.open('dialogue-200-followup', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=parent)
        except FileNotFoundError:
            return {}
        info = os.fstat(directory)
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
             and stat.S_IMODE(info.st_mode) == 0o700)
        pattern = re.compile(re.escape(key) + r'(?:\.(?:[2-9]|[1-9][0-9]+))?\.(?:intent|complete)\.json')
        names = sorted(name for name in os.listdir(directory) if pattern.fullmatch(name))
        result = {}; total = 0
        for name in names:
            raw = _private_file(directory, name, 262144)
            total += len(raw); need(total <= 4*1024*1024, 'RECEIVED_ANALYSIS_RECEIPT_BYTE_LIMIT')
            value = json.loads(raw, object_pairs_hook=pairs)
            need(value.get('operation') == payload['operation'] and value.get('request_sha256') == payload['request_sha256']
                 and value.get('marker') == payload['marker'])
            result[name] = dict(sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw), value=value)
        return result
    finally:
        if directory is not None: os.close(directory)
        os.close(parent)


def _image_observation(image):
    value = dict(alt=image.get_attribute('alt'), visible=image.is_visible(),
        decoded=image.evaluate('(image) => ({complete:image.complete, '
            'width:image.naturalWidth,height:image.naturalHeight})'))
    # Ordinary public loading attributes help explain a pending image. Never
    # retain src/currentSrc or signed image URLs in this observation.
    for name, allowed in (('loading', {'lazy', 'eager', 'auto'}),
            ('decoding', {'sync', 'async', 'auto'}), ('fetchpriority', {'high', 'low', 'auto'})):
        observed = image.get_attribute(name)
        value[name] = observed if observed is None or observed in allowed else 'OTHER'
    return value


def _file_tiles(room, raw, native, rows, receipt_files, *, prepared=(), indices=None):
    groups = []
    for entry in receipt_files.values():
        for key in ('initial_attachment_names', 'followup_attachment_names'):
            names = entry['value'].get(key)
            if type(names) is list and 2 <= len(names) <= 4 and all(type(n) is str and len(n) <= 240 for n in names):
                if names not in groups: groups.append(names)
    for entry in prepared:
        names=entry['value']['attachment_names']
        if names not in groups: groups.append(names)
    nodes = room.original_visible(native.MESSAGE)
    need(len(nodes) == len(rows), 'RECEIVED_ANALYSIS_MESSAGE_SNAPSHOT_CHANGED')
    output = []
    for index, (row, node) in enumerate(zip(rows, nodes)):
        if row.get('role') != 'user' or indices is not None and index not in indices: continue
        images = node.locator('img'); need(images.count() <= 8)
        actual = []
        for number in range(images.count()):
            image = images.nth(number)
            actual.append(_image_observation(image))
        witnesses = [dict(names=names, witness=node.evaluate(FILE_WITNESS,
            dict(names=names, bodySelector=native.USER_BODY))) for names in groups]
        output.append(dict(row=index, prompt_sha256=text_sha(row['text']), images=actual,
                           file_tile_witnesses=witnesses))
    return output


def _materialize_images(actor, room, raw, native, capture, selected):
    """Load only owned pending PNGs through ordinary visible UI scrolling.

    The full pre-action capture is immutable before the first scroll. A decoded
    image is accepted only after a real DOM read; text, IDs, footer completion,
    room and owner-thread authority must survive every action and wait.
    """
    from .native_analysis_material import attachment_shape
    rows = capture['rows']; expected = identities(rows); url = capture['page_url']
    pending = []
    for tile in capture['file_tiles']:
        if tile['row'] not in selected: continue
        images = tile['images']
        if len(images) != 2: continue
        actual_names = [image['alt'] for image in images]
        groups = [group for group in tile['file_tile_witnesses']
            if attachment_shape(group['names'])
            and set(actual_names) == set(group['names'][:2])
            and len(group['witness']) == len(group['names'])
            and all(item.get('name') == name and item.get('matches') == 1
                for item, name in zip(group['witness'], group['names']))]
        if len({tuple(group['names']) for group in groups}) != 1: continue
        for image in images:
            state = image['decoded']
            if (image['visible'] is True and state.get('complete') is False
                    and state.get('width') == 0 and state.get('height') == 0):
                pending.append((tile['row'], image['alt']))
    if not pending:
        return rows
    until = min(raw.operation_deadline, raw.clock() + 8)
    capture['image_materialization'] = dict(kind='OWNED_PNG_UI_MATERIALIZATION_V1',
        sends=0, uploads=0, requested=len(pending), actions=[])

    def check():
        _gate(actor)
        need(raw.clock() < until, 'RECEIVED_ANALYSIS_IMAGE_DECODE_PENDING')
        need(raw.page.url == url, 'RECEIVED_ANALYSIS_MESSAGE_SNAPSHOT_CHANGED')
        status = raw.status(maintenance_allowed=lambda: False)
        capture['status'] = status
        capture['session_observation'] = copy.deepcopy(raw.session_observation())
        need(status == 'CONNECTED', 'RECEIVED_ANALYSIS_BROWSER_NOT_READY')
        need(raw.clock() < until, 'RECEIVED_ANALYSIS_IMAGE_DECODE_PENDING')
        observed = room.full_turns()
        need(identities(observed) == expected and raw.page.url == url,
            'RECEIVED_ANALYSIS_MESSAGE_SNAPSHOT_CHANGED')
        need(raw.clock() < until, 'RECEIVED_ANALYSIS_IMAGE_DECODE_PENDING')
        return observed

    def locate(index, name):
        nodes = room.original_visible(native.MESSAGE)
        need(len(nodes) == len(rows), 'RECEIVED_ANALYSIS_MESSAGE_SNAPSHOT_CHANGED')
        images = nodes[index].locator('img')
        need(images.count() == 2, 'RECEIVED_ANALYSIS_IMAGE_IDENTITY_CHANGED')
        matched = [images.nth(i) for i in range(2) if images.nth(i).get_attribute('alt') == name]
        need(len(matched) == 1 and matched[0].is_visible(), 'RECEIVED_ANALYSIS_IMAGE_IDENTITY_CHANGED')
        return matched[0]

    capture['stage'] = 'BEFORE_IMAGE_MATERIALIZATION'
    check(); _save(room.store.root, capture)
    for index, name in pending:
        check(); image = locate(index, name)
        event = dict(global_row=index, name=name, scroll_attempted=True, decoded=False)
        capture['image_materialization']['actions'].append(event)
        # Persist the exact intended UI action too, before it can happen.
        _save(room.store.root, capture)
        check()
        image.scroll_into_view_if_needed(timeout=max(1, min(1500, int((until-raw.clock())*1000))))
        event['scroll_dispatched'] = True
        check()
        image_until = min(until, raw.clock() + 2)
        while True:
            check(); image = locate(index, name)
            event['last_observation'] = _image_observation(image)
            decoded = event['last_observation']['decoded']
            need(raw.clock() <= image_until, 'RECEIVED_ANALYSIS_IMAGE_DECODE_PENDING')
            need(type(decoded) is dict and type(decoded.get('width')) is int
                and type(decoded.get('height')) is int, 'RECEIVED_ANALYSIS_IMAGE_IDENTITY_CHANGED')
            if decoded.get('complete') is True and decoded['width'] > 0 and decoded['height'] > 0:
                event.update(decoded=True, dimensions=[decoded['width'], decoded['height']])
                break
            need(decoded.get('complete') is False and decoded['width'] == decoded['height'] == 0,
                'RECEIVED_ANALYSIS_IMAGE_DECODE_FAILED')
            need(raw.clock() < image_until, 'RECEIVED_ANALYSIS_IMAGE_DECODE_PENDING')
            raw.page.wait_for_timeout(min(100, max(1, int((image_until-raw.clock())*1000))))
            check()
    observed = check()
    capture['rows'] = observed
    capture['stage'] = 'AFTER_IMAGE_MATERIALIZATION'
    capture['file_tiles'] = _file_tiles(room, raw, native, observed, capture['receipt_files'],
        prepared=capture.get('prepared_materials', ()), indices=selected)
    _save(room.store.root, capture)
    return observed


def _room_witness(record, rows, raw, root, cached, receipts, *, payload=None, generic=False):
    binding = {key: record[key] for key in ('first_prompt_sha256', 'marker', 'history_titles')}
    if record['identifier_reconciliation'] is not None:
        binding['identifier_reconciliation'] = record['identifier_reconciliation']
    native_room = DailyRoom.matches(rows, record['anchors'], binding, 'BOUND', archive_root=root,
        prefix_identity=(record['day'],record['room_id']))
    initial = [i for i, row in enumerate(rows) if row.get('role') == 'user'
               and text_sha(row.get('text', '')) == cached['rendered_sha256']]
    followup = []
    for item in receipts.values():
        value = item['value']
        expected = value.get('followup_prompt_sha256')
        if expected is None: continue
        for index, row in enumerate(rows):
            if row.get('role') == 'user' and text_sha(row.get('text', '')) == expected:
                followup.append(index)
    followup = sorted(set(followup))
    operation = OPERATION if payload is None else payload['operation']
    matched = (native_room and raw.page.url.startswith('https://app.neurobro.ai/') and len(initial) == 1
        and analysis_prompt_bound(payload if payload is not None else {'marker': 'HARUN_' + text_sha(operation)[:32]},
            cached['rendered_prompt'])
        and (generic or len(followup) >= 1) and all(i > initial[0] for i in followup))
    return dict(native_room_matches=native_room, journal_url_matches=raw.page.url == record['url'],
                initial_analysis_user_rows=initial,
                followup_user_rows=followup, same_loaded_room_verified=bool(matched))


def _operation_scope(rows, witness, receipts, *, manual_contexts=(), payload=None):
    initial = witness['initial_analysis_user_rows']
    if len(initial) != 1:
        return dict(verified=False,initial_user=None,latest_user=None,user_rows=[],reply_row=None,
                    unmatched_intents=[],reason='INITIAL_PROMPT_NOT_UNIQUE')
    start=initial[0]; users=[start]; unmatched=[]; sequences=[]
    intents=sorted(((entry['value'].get('followup_sequence',1),name,entry['value'])
        for name,entry in receipts.items() if name.endswith('.intent.json')), key=lambda item:item[0])
    excluded=set()
    if manual_contexts:
        from .native_received_continuation import locate_manual_contexts
        contexts=locate_manual_contexts(rows,manual_contexts,payload)
        excluded={i for item in contexts for i in(item['global_row'],item['global_row']+1)}
    def previous_owned_reply(index, prior_sha):
        index-=1
        while index in excluded:index-=1
        return (index>start and type(prior_sha) is str and rows[index].get('role')=='assistant'
                and rows[index].get('complete') is True and type(rows[index].get('text')) is str
                and text_sha(rows[index]['text'])==prior_sha)
    repeated=set()
    for sequence,name,intent in intents:
        sequences.append(sequence)
        matches=[i for i,row in enumerate(rows) if i>start and row.get('role')=='user'
                 and text_sha(row.get('text',''))==intent.get('followup_prompt_sha256')]
        # An automatic refresh may post the exact same question twice.
        # Its immutable intent also binds the preceding complete answer.
        # Never choose by occurrence number or assign a turn twice.
        prior_sha = intent.get('initial_reply_sha256')
        if len(matches)>1:
            repeated.update(matches)
            matches=[i for i in matches if previous_owned_reply(i,prior_sha)]
        if len(matches)!=1 or matches[0]<=users[-1]: unmatched.append(name)
        else: users.append(matches[0])
    latest=users[-1]
    consecutive=users==[i for i in range(start,latest+1,2)if i not in excluded]
    reply=latest+1 if latest+1<len(rows) else None
    complete=reply is not None and rows[reply].get('role')=='assistant' and rows[reply].get('complete')is True
    chain_complete=sequences==list(range(1,len(sequences)+1))
    verified=bool(witness['same_loaded_room_verified'] and not unmatched and consecutive and chain_complete
                  and repeated.issubset(users))
    return dict(verified=verified,initial_user=start,latest_user=latest,user_rows=users,
        reply_row=reply,reply_complete=complete,unmatched_intents=unmatched,
        reason=None if verified else 'OPERATION_TRANSCRIPT_UNVERIFIED')


def _project_operation(capture):
    result=copy.deepcopy(capture);rows=capture.get('rows',[]);scope=capture.get('operation_scope',{})
    if capture.get('kind')==GENERIC_KIND and result.get('review_receipts'):
        reviews=result['review_receipts']
        need(type(reviews)is list and all(type(entry)is dict and type(entry.get('value'))is dict
            and type(entry['value'].get('observed_at'))in(int,float)
            and math.isfinite(entry['value']['observed_at']) and entry['value']['observed_at']>0
            for entry in reviews),'RECEIVED_ANALYSIS_REVIEW_TIME_UNVERIFIED')
        # Full immutable reviews remain in the private capture/archive. Only
        # the newest actual decision is needed for current-turn approval.
        result['review_receipts']=[max(reviews,key=lambda entry:entry['value']['observed_at'])]
    start=scope.get('initial_user');end=scope.get('reply_row')
    if start is None:
        # Keep the normal unique-message guard closed.  A stale screening can
        # nevertheless have a genuine, already reviewed prefix followed by an
        # identical initial prompt.  Expose those actual rows separately so
        # the worker can prove custody and retire it without executing either
        # answer; never relabel the duplicate as a follow-up or chosen reply.
        if (capture.get('kind')=='NATIVE_RECEIVED_SCREENING_OBSERVATION_V1'
                and scope.get('reason')=='INITIAL_PROMPT_NOT_UNIQUE'
                and capture.get('room_witness',{}).get('initial_screening_user_rows')==[0,2]
                and len(rows)==4
                and [row.get('role')for row in rows]==['user','assistant','user','assistant']
                and rows[0].get('text')==rows[2].get('text')):
            result['duplicate_screening_rows']=copy.deepcopy(rows)
        result['rows']=[];result['file_tiles']=[];result['row_offset']=None
        return result
    stop=(end+1)if end is not None else scope['latest_user']+1
    excluded=set();contexts=[]
    if capture.get('manual_context_receipts'):
        from .native_received_continuation import locate_manual_contexts
        payload=dict(operation=capture['operation'],request_sha256=capture['request_sha256'],
            context={'symbol':capture['operation'].rsplit(':',1)[-1]})
        contexts=locate_manual_contexts(rows,capture['manual_context_receipts'],payload)
        excluded={i for item in contexts for i in(item['global_row'],item['global_row']+1)}
        result['manual_context_observations']=[dict(receipt_sha256=item['receipt']['sha256'],
            after_owned_pairs=sum(1 for i in range(start,item['global_row'])if i not in excluded)//2,
            rows=copy.deepcopy(item['rows']))for item in contexts]
    selected=[i for i in range(start,stop)if i not in excluded];remap={old:new for new,old in enumerate(selected)}
    result['rows']=copy.deepcopy([rows[i]for i in selected]);result['row_offset']=start
    result['native_history_prefix_sha256']=digest([text_sha(row.get('text',''))for row in rows[:start]])
    result['file_tiles']=[dict(copy.deepcopy(item),row=remap[item['row']],global_row=item['row'])
        for item in capture.get('file_tiles',[]) if item['row']in remap]
    initial_key=('initial_screening_user_rows'if 'initial_screening_user_rows'in result['room_witness']else'initial_analysis_user_rows')
    result['room_witness'][initial_key]=[remap[i]for i in result['room_witness'][initial_key]]
    result['room_witness']['followup_user_rows']=[remap[i]for i in result['room_witness']['followup_user_rows']
        if i in remap or scope.get('verified') is True]
    result['operation_scope']={**copy.deepcopy(scope),'initial_user':0,
        'latest_user':remap[scope['latest_user']],'user_rows':[remap[i]for i in scope['user_rows']],
        'reply_row':None if end is None else remap[end]}
    return result


def _prior_review_user(root, rows, assistant, review, cache, receipts):
    """Bind a retained author's answer to its exact initial/followup user."""
    value=review['value'];operation=value['operation'];marker='HARUN_'+text_sha(operation)[:32]
    user=assistant-1
    initial=[i for i,row in enumerate(rows[:assistant])if row.get('role')=='user'
        and row.get('text')==cache['rendered_prompt']]
    need(len(initial)==1,'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
    start=initial[0]
    files=receipts(root,dict(operation=operation,request_sha256=value['request_sha256'],marker=marker))
    if start==user:
        first=[(name,entry)for name,entry in files.items()if name.endswith('.intent.json')
            and entry['value'].get('followup_sequence',1)==1]
        if not first:return dict(initial_user=start,followup_receipts=[])
        need(len(first)==1,'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
        name,entry=first[0];intent=entry['value']
        need(intent.get('original_payload_sha256')==value['payload_sha256']
            and intent.get('initial_prompt_sha256')==text_sha(rows[start]['text'])
            and intent.get('initial_reply_sha256')==text_sha(rows[assistant]['text'])
            and intent.get('initial_turns_sha256')==value['transcript_sha256'],
            'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
        return dict(initial_user=start,followup_receipts=[dict(name=name,sha256=entry['sha256'],bytes=entry['bytes'])])
    need(start<user and (user-start)%2==0,'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
    previous=None;witness=[]
    for sequence,index in enumerate(range(start+2,user+1,2),1):
        matches=[(name,entry)for name,entry in files.items()if name.endswith('.intent.json')
            and entry['value'].get('followup_sequence',1)==sequence]
        need(len(matches)==1,'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
        name,entry=matches[0];intent=entry['value']
        need(intent.get('kind')=='NATIVE_200_CHART_FOLLOWUP' and intent.get('schema_version')==1
            and intent.get('original_payload_sha256')==value['payload_sha256']
            and intent.get('initial_prompt_sha256')==text_sha(rows[start]['text'])
            and intent.get('followup_prompt_sha256')==text_sha(rows[index]['text'])
            and intent.get('initial_reply_sha256')==text_sha(rows[index-1]['text'])
            and intent.get('previous_followup_intent_sha256')==previous,
            'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
        previous=native_digest(intent)
        witness.append(dict(name=name,sha256=entry['sha256'],bytes=entry['bytes']))
    complete=[(name,entry)for name,entry in files.items()if name.endswith('.complete.json')
        and entry['value'].get('intent_sha256')==previous]
    need(len(complete)==1,'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
    name,entry=complete[0];closed=entry['value']
    need({key:item for key,item in closed.items()if key not in('intent_sha256','response_id','final_reply_sha256')}==intent
        and closed.get('final_reply_sha256')==text_sha(rows[assistant]['text'])
        and type(closed.get('response_id'))is str and re.fullmatch('[A-Za-z0-9_.:-]{1,160}',closed['response_id']),
        'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
    witness.append(dict(name=name,sha256=entry['sha256'],bytes=entry['bytes']))
    return dict(initial_user=start,followup_receipts=witness)


def _sent_prefix_authority(room, capture, snapshot, prefix_count):
    """Verify archived rendering or assistant-ID changes before sealing."""
    from .native_daily_room import read_prefix_snapshot,prefix_snapshot_matches
    from .dialogue_service import validate_result
    record=capture['room'];rows=capture['rows'];anchors=record['anchors'];actual=identities(rows)
    changed=[i for i in range(prefix_count)if actual[i]!=anchors[i]]
    if not changed:return None
    if any(rows[index].get('role')=='user'for index in changed):
        # Cached legacy screening examples can lose only their literal HTML
        # placeholder tags on reload. Reuse the complete archived room proof;
        # never normalize the active request or accept an unverified user edit.
        need(all(key in record for key in('first_prompt_sha256','marker','history_titles')),
            'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
        binding={key:record[key]for key in('first_prompt_sha256','marker','history_titles')}
        need(record.get('identifier_reconciliation')is None and prefix_count==len(anchors)and prefix_snapshot_matches(room.store.root,
            record['day'],record['room_id'],anchors,rows[:prefix_count],binding=binding,allow_window=False),
            'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
        retained=read_prefix_snapshot(room.store.root,record['day'],record['room_id'],anchors)
        need(retained is not None,'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
        return dict(kind='EXACT_NATIVE_PREFIX_SNAPSHOT_RENDERED_SCREENING',changed_prefix_rows=changed,
            snapshot={key:retained[key]for key in('name','sha256','bytes')})
    need(all(i%2==1 and rows[i].get('role')=='assistant'and rows[i].get('complete')is True
        and type(rows[i].get('id'))is str and re.fullmatch('[A-Za-z0-9_.:-]{1,160}',rows[i]['id'])for i in changed),
        'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
    retained=read_prefix_snapshot(room.store.root,record['day'],record['room_id'],anchors)
    if retained is not None:
        old=retained['value']['rows']
        semantic=lambda row:{key:value for key,value in row.items()if key not in('id','attachments')}
        need(all(semantic(old[i])==semantic(rows[i])for i in range(prefix_count)),
            'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
        return dict(kind='EXACT_NATIVE_PREFIX_SNAPSHOT',changed_assistant_rows=changed,
            snapshot={key:retained[key]for key in('name','sha256','bytes')})
    # Older releases kept immutable native Mini reviews but not full row IDs.
    # Those independently bind exact reply text, paired users and this room.
    directory=_directory(room.store.root);available=[];prior_answers={};wanted={text_sha(rows[i]['text'])for i in changed}
    try:
        for name in sorted(os.listdir(directory)):
            if not re.fullmatch(r'(?:screening|analysis)-review-[a-f0-9]{64}-[a-f0-9]{64}\.json',name):continue
            try:
                raw=_private_file(directory,name,512*1024);value=json.loads(raw,object_pairs_hook=pairs)
            except (OSError,ValueError):continue
            if type(value)is dict and type(value.get('operation'))is str and type(value.get('reply_sha256'))is str:
                if (value.get('conversation_id')=='neurobro:'+record['day']+':'+record['room_id']
                        and type(value.get('observed_at'))in(int,float)and 0<value['observed_at']<=snapshot['updated_at']):
                    prior_answers.setdefault(value.get('operation'),set()).add(value.get('reply_sha256'))
                if value.get('reply_sha256')in wanted:
                    available.append(dict(name=name,sha256=hashlib.sha256(raw).hexdigest(),bytes=len(raw),value=value))
        authority=[]
        for index in changed:
            choices=[]
            for entry in available:
                value=entry['value']
                if value.get('reply_sha256')!=text_sha(rows[index]['text']):continue
                try:
                    phase=value['phase'];operation=value['operation'];request=value['request'];response=value['response']
                    need(phase in('SCREENING','ANALYSIS')and value['kind']==('NATIVE_SCREENING_MINI_REVIEW_V1'if phase=='SCREENING'else'NATIVE_ANALYSIS_MINI_REVIEW_V1')
                        and value['schema_version']==1 and operation.startswith(record['day']+':robot-v9:')
                        and value['conversation_id']=='neurobro:'+record['day']+':'+record['room_id']
                        and type(value['observed_at'])in(int,float)and 0<value['observed_at']<=snapshot['updated_at']
                        and all(type(value[key])is str and re.fullmatch('[a-f0-9]{64}',value[key])for key in
                            ('request_sha256','payload_sha256','context_sha256','reply_sha256','transcript_sha256','request_id')),
                        'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
                    request_id=native_digest(dict(operation=operation,request_sha256=value['request_sha256'],
                        reply_sha256=value['reply_sha256'],phase=phase,transcript_sha256=value['transcript_sha256']))
                    prefix=('screening'if phase=='SCREENING'else'analysis')+'-review-'+native_digest(
                        dict(operation=operation,request_sha256=value['request_sha256']))+'-'
                    need(entry['name']==prefix+request_id+'.json'and value['request_id']==request_id
                        and request['request_id']==request_id and request['phase']==phase
                        and request['conversation_id']==value['conversation_id']
                        and request['reply']==rows[index]['text'] and request['reply_sha256']==value['reply_sha256']
                        and request['gate']==dict(robot_on=True,native_dispatch_verified=True)
                        and response['reason']=='DIALOGUE_DECISION','RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
                    validate_result(response,request)
                    if phase=='SCREENING':
                        need(re.fullmatch(re.escape(record['day'])+r':robot-v9:(?:0|[1-9]\d{0,11}):screening:(?:0|[1-9]\d{0,11}):[12]',operation)
                            and request['market_context']is None,'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
                        done=value['model_operation']
                        from .dialogue_service import screening_model_operation
                        need(done['state']=='DONE'and done['kind']=='DELEGATED_MODEL_DIALOGUE'
                            and screening_model_operation(done['operation_id'],request_id)
                            and re.fullmatch('[a-f0-9]{64}',done['request_hash'])
                            and json.loads(done['result'])==response and 0<done['updated_at']<=value['observed_at'],
                            'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
                    else:
                        selected=re.fullmatch(re.escape(record['day'])+r':robot-v9:(?:0|[1-9]\d{0,11}):analysis-v9:([A-Z0-9]{1,18}USDT)',operation)
                        need(selected is not None and type(request['market_context'])is dict
                            and request['market_context'].get('symbol')==selected[1],'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
                    cache_name='mini-prompt-'+value['payload_sha256']+'.json'
                    cache_raw=_private_file(directory,cache_name,384*1024);cache=json.loads(cache_raw,object_pairs_hook=pairs)
                    marker='HARUN_'+text_sha(operation)[:32]
                    need(type(cache)is dict and set(cache)=={'schema_version','operation','payload_sha256','model_request_id','rendered_prompt','rendered_sha256'}
                        and cache['schema_version']==1 and cache['operation']==operation and cache['payload_sha256']==value['payload_sha256']
                        and cache['rendered_sha256']==text_sha(cache['rendered_prompt'])
                        and type(cache['model_request_id'])is str and re.fullmatch('[a-f0-9]{64}',cache['model_request_id'])
                        and (cache['rendered_prompt'].count(marker)==1 or
                            (phase=='ANALYSIS' and archived_analysis_prompt(cache['rendered_prompt'], operation=operation))),
                        'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
                    association=_prior_review_user(room.store.root,rows,index,entry,cache,_receipts)
                    need(association['followup_receipts']or len(prior_answers.get(operation,()))==1,
                        'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
                    choices.append(dict(index=index,old_anchor=anchors[index],current_anchor=actual[index],
                        review={key:entry[key]for key in('name','sha256','bytes')},
                        cache=dict(name=cache_name,sha256=hashlib.sha256(cache_raw).hexdigest(),bytes=len(cache_raw)),
                        operation=operation,request_sha256=value['request_sha256'],reply_sha256=value['reply_sha256'],
                        transcript_sha256=value['transcript_sha256'],**association))
                except (OSError,ValueError,KeyError,TypeError):continue
            need(choices,'RECEIVED_ANALYSIS_SENT_PREFIX_UNVERIFIED')
            authority.append(choices[0])
        return dict(kind='PRIOR_NATIVE_REVIEWS_AND_USER_ANCHORS',changed_assistant_rows=changed,rows=authority)
    finally:os.close(directory)


def _sent_window_alignment(room,capture):
    """Preserve only omitted rows from an exact old snapshot, never invent DOM."""
    from .native_daily_room import read_prefix_snapshot,prefix_snapshot_matches
    record=capture['room'];rows=capture['rows'];offset=capture['operation_scope']['latest_user']
    if type(offset)is not int or offset<2 or offset>=len(record['anchors'])or len(rows)!=offset+2:return None
    retained=read_prefix_snapshot(room.store.root,record['day'],record['room_id'],record['anchors'])
    if retained is None:return None
    old=retained['value']['rows'];omitted=len(old)-offset
    if omitted<=0 or omitted%2:return None
    # Check the historical suffix alone: the current operation's pair is
    # independently bound by cache, attachments and four stable native reads.
    prior=old[:omitted]+rows[:offset]
    if not prefix_snapshot_matches(room.store.root,record['day'],record['room_id'],record['anchors'],prior,
            binding=record,allow_window=False):return None
    return dict(omitted=omitted,rows=old[:omitted]+rows,
        authority=dict(kind='EXACT_NATIVE_PREFIX_SNAPSHOT_WINDOW',visible_row_offset=omitted,
            visible_prior_rows=offset,snapshot={key:retained[key]for key in('name','sha256','bytes')}))


def _sent_chart_tiles(capture, offset, names):
    from .native_analysis_material import attachment_shape
    rows = capture['rows']
    need(attachment_shape(names),
        'RECEIVED_ANALYSIS_SENT_MATERIAL_UNVERIFIED')
    tiles=[tile for tile in capture['file_tiles'] if tile['row']==offset]
    need(len(tiles)==1 and tiles[0]['prompt_sha256']==text_sha(rows[offset]['text']),
        'RECEIVED_ANALYSIS_SENT_MATERIAL_UNVERIFIED')
    tile=tiles[0]
    witnesses=[group for group in tile['file_tile_witnesses'] if group['names']==names]
    need(len(witnesses)==1 and len(witnesses[0]['witness'])==len(names)
        and all(item.get('name')==name and item.get('ready')is True and item.get('matches')==1
            for item,name in zip(witnesses[0]['witness'],names))
        and len(tile['images'])==2 and {image['alt']for image in tile['images']}==set(names[:2])
        and all(image['visible']is True and image['decoded'].get('complete')is True
            and type(image['decoded'].get('width'))is int and image['decoded']['width']>0
            and type(image['decoded'].get('height'))is int and image['decoded']['height']>0
            for image in tile['images']),'RECEIVED_ANALYSIS_SENT_MATERIAL_UNVERIFIED')


def _sent_review_transcript(capture, payload, transcript, intent, context, *, require_review=False):
    """Prove only a changed assistant UUID from the original private review.

    The original request and the pre-click intent independently commit to
    the same old transcript. Never rewrite either identity, substitute an
    answer or apply the historical review to the newest turn.
    """
    from .dialogue_service import validate_request, validate_result
    from .native_analysis_receipt import KIND, canonical as review_bytes, prefix
    from .native_market_context import convert_native_market_context
    error = 'RECEIVED_ANALYSIS_SENT_REVIEW_UNVERIFIED'
    digest_before = intent['initial_turns_sha256']
    if not require_review and digest_before == native_digest(transcript):
        return
    identity = native_digest(dict(operation=payload['operation'], request_sha256=payload['request_sha256'],
        reply_sha256=intent['initial_reply_sha256'], phase='ANALYSIS', transcript_sha256=digest_before))
    matches = [r for r in capture['review_receipts'] if r['name'] == prefix(payload)+identity+'.json']
    need(len(matches) == 1, error)
    entry = matches[0]
    review = entry['value']
    request, response = review['request'], review['response']
    room = capture['room']
    need(entry['sha256'] == native_digest(review) and entry['bytes'] == len(review_bytes(review))
         and review['schema_version'] == 1 and review['kind'] == KIND
         and review['operation'] == payload['operation'] and review['request_sha256'] == payload['request_sha256']
         and review['payload_sha256'] == native_digest(payload) and review['context_sha256'] == native_digest(context)
         and review['request_id'] == request['request_id'] == identity
         and review['reply_sha256'] == request['reply_sha256'] == intent['initial_reply_sha256']
         and review['phase'] == request['phase'] == 'ANALYSIS' and request.get('analysis_snapshot') is True
         and review['conversation_id'] == request['conversation_id'] == 'neurobro:'+room['day']+':'+room['room_id']
         and review['transcript_sha256'] == digest_before
         and type(review['observed_at']) in (int,float)
         and 0 < review['observed_at'] <= intent['material_send_check']['send_checked_at']
         and context['symbol'] == payload['context']['symbol']
         and request['market_context'] == convert_native_market_context(context, now=context['fetched_at']), error)
    # Validate the sealed request at its own historical time. This grants no
    # current freshness or authority to issue another request.
    validate_request(request, now=review['observed_at'])
    validate_result(response, request)
    evidence = request['conversation_context']
    old = evidence['turns']
    need(response['reason'] == 'DIALOGUE_DECISION' and response['needs_followup'] is True
         and response['decision']['action'] == 'CLARIFY'
         and evidence['native_operation'] == payload['operation']
         and evidence['native_request_sha256'] == payload['request_sha256']
         and native_digest(old) == digest_before and len(old) == len(transcript), error)
    uuid = re.compile('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
    live_ids = {row.get('id') for row in capture['rows'] if row['role'] == 'assistant'}
    seen = set()
    for index, (original, current) in enumerate(zip(old, transcript)):
        if index % 2 == 0:
            need(original == current and 'id' not in original, error)
            continue
        identifier = original['id']
        need(type(identifier) is str and identifier not in seen
             and dict(original, id=current['id']) == current, error)
        seen.add(identifier)
        if identifier != current['id']:
            need(uuid.fullmatch(identifier) and uuid.fullmatch(current['id']) and identifier not in live_ids, error)


def _sent_analysis_tail(capture, payload, *, require_review=False):
    """Prove every pair since the pre-ask checkpoint, including followups.

    DailyRoom.before_send changes state only. When the original ask exits
    without checkpointing, the saved anchors still end *before* the initial
    user, even though later turns have their own durable pre-click intents.
    Never infer any intermediate row from an intent or a preview.
    """
    from .native_analysis_material import validate_prepared
    from .native_chart_followup import validate_material_send_check
    error = 'RECEIVED_ANALYSIS_SENT_CHAIN_UNVERIFIED'
    rows, scope = capture['rows'], capture['operation_scope']
    start = scope['initial_user']
    users = list(range(start, len(rows), 2))
    need(scope['user_rows'] == users and scope['reply_row'] == len(rows)-1
         and not scope['unmatched_intents'] and not capture.get('manual_context_receipts')
         and len(capture['file_tiles']) == len(users), error)
    ids = [row.get('id') for row in rows if row.get('role') == 'assistant']
    transcript = []
    initial = [entry['value'] for entry in capture['prepared_materials']
               if entry['value']['original_request_matches_material'] is True]
    need(len(initial) == 1, error)
    prepared = validate_prepared(initial[0], payload)
    names = prepared['attachment_names']
    need(len(names) == 2 and prepared['rendered_prompt_sha256'] == text_sha(rows[start]['text']), error)
    original_charts = [{k:v for k,v in chart.items() if k != 'attachment_id'}
                       for chart in prepared['chart_evidence']]
    receipts = capture['receipt_files']
    base = native_digest({key:payload[key] for key in ('operation','request_sha256')})
    previous = None
    review_context = payload['context']
    used = set()
    for number, index in enumerate(users):
        user, answer = rows[index:index+2]
        need(user.get('role') == 'user' and type(user.get('text')) is str and user['text']
             and answer.get('role') == 'assistant' and answer.get('complete') is True
             and type(answer.get('text')) is str and answer['text']
             and type(answer.get('id')) is str and re.fullmatch('[A-Za-z0-9_.:-]{1,160}',answer['id'])
             and ids.count(answer['id']) == 1, error)
        if number:
            key = base if number == 1 else base+'.'+str(number)
            path = key+'.intent.json'
            need(path in receipts, error)
            used.add(path)
            entry = receipts[path]
            intent = entry['value']
            need(entry['sha256'] == native_digest(intent)
                 and intent.get('schema_version') == 1 and intent.get('kind') == 'NATIVE_200_CHART_FOLLOWUP'
                 and type(intent.get('followup_sequence')) is int and intent['followup_sequence'] == number
                 and intent['previous_followup_intent_sha256'] == previous
                 and intent['original_payload_sha256'] == native_digest(payload)
                 and intent['initial_context_sha256'] == native_digest(payload['context'])
                 and intent['initial_prompt_sha256'] == prepared['rendered_prompt_sha256']
                 and intent['initial_attachment_names'] == prepared['attachment_names']
                 and intent['initial_chart_evidence'] == original_charts
                 and intent['conversation_url_sha256'] == text_sha(capture['page_url'])
                 and intent['initial_reply_sha256'] == text_sha(transcript[-1]['text'])
                 and intent['followup_prompt_sha256'] == text_sha(user['text'])
                 and intent['closed_candles_per_timeframe'] == 200 and intent['closed_candles_total'] == 400, error)
            _sent_review_transcript(capture, payload, transcript, intent, review_context, require_review=require_review)
            facts = validate_material_send_check(intent, now=None, check_freshness=False)
            names = intent['followup_attachment_names']
            charts = intent['followup_chart_evidence']
            materials = [validate_prepared(e['value'],payload) for e in capture['prepared_materials']
                         if e['value']['original_request_matches_material'] is False
                         and e['value']['attachment_names'] == names
                         and e['value']['context_sha256'] == intent['followup_context_sha256']
                         and e['value']['chart_evidence'] == charts]
            need(len(materials) == 1 and 'review_native_context' in materials[0]
                 and facts['symbol'] == payload['context']['symbol'] and len(names) == 2
                 and all(chart['source'] == 'BINANCE_USDM_FUTURES_WEBSITE_SCREENSHOT'
                         and chart['timeframe'] == tf and re.fullmatch('[a-f0-9]{64}',chart['sha256'])
                         and name == payload['marker']+'-'+tf+'-'+chart['sha256'][:12]+'.png'
                         for chart, tf, name in zip(charts, ('15m','1h'), names)), error)
            previous = entry['sha256']
            complete = key+'.complete.json'
            if complete in receipts:
                used.add(complete)
                response_id = 'dom-'+text_sha(capture['page_url']+'\n'+payload['marker']+'\n'+rows[-1]['text'])
                expected = dict(intent, intent_sha256=previous, response_id=response_id,
                                final_reply_sha256=text_sha(rows[-1]['text']))
                need(receipts[complete]['value'] == expected and receipts[complete]['sha256'] == native_digest(expected), error)
            review_context = materials[0]['review_native_context']
        _sent_chart_tiles(capture, index, names)
        # Match the original native projection only after decoding the actual
        # images on this exact prompt. Do not alter the retained DOM rows.
        transcript.extend((dict(user, attachments=names), answer))
    need(used == set(receipts), error)


def _seal_sent_room(actor, room, raw, payload, capture, snapshot, *, screening):
    """Append only observed, completed turns. Never infer a Send."""
    from .native_daily_room import canonical as room_canonical,retain_prefix_snapshot
    from .native_screening_recovery import _room_record
    from .native_analysis_material import validate_prepared
    record=capture['room'];rows=capture['rows'];scope=capture['operation_scope']
    anchors=record['anchors'];offset=scope['latest_user'];cached=capture['rendered_prompt_receipt']
    start=scope['initial_user']
    # A missing checkpoint can span several pairs in one native ask. This
    # path requires the full original prefix, never an inferred window.
    uncheckpointed = (not screening and type(start) is int and type(offset) is int
                      and len(anchors) == start < offset)
    alignment=_sent_window_alignment(room,capture)
    from .native_analysis_terminal import terminal_in_prefix
    verified_prefix_size = (type(anchors) is list and
        (len(anchors) % 2 == 0 or terminal_in_prefix(room.store, record, rows, anchors)))
    _gate(actor)
    capture['status']=raw.status(maintenance_allowed=lambda:False)
    capture['session_observation']=copy.deepcopy(raw.session_observation())
    need(capture['status']=='CONNECTED','RECEIVED_ANALYSIS_BROWSER_NOT_READY')
    need(snapshot['state']=='SENT' and capture['stable_snapshot_reads']==4
        and scope['verified'] is True and scope['reply_complete'] is True
        and capture['room_witness']['same_loaded_room_verified'] is True
        and verified_prefix_size
        and all(type(anchor)is str and re.fullmatch('[a-f0-9]{64}',anchor)for anchor in anchors)
        and type(offset)is int and offset>=0 and (len(anchors)in(offset,offset+2)or alignment is not None or uncheckpointed)
        and len(rows)==offset+2
        and rows[offset]['role']=='user' and rows[-1]['role']=='assistant' and rows[-1]['complete']is True
        and type(rows[-1].get('text'))is str and bool(rows[-1]['text'])
        and type(rows[-1].get('id'))is str and re.fullmatch('[A-Za-z0-9_.:-]{1,160}',rows[-1]['id'])
        and raw.page.url==record['url']==capture['page_url']
        and room.full_turns()==rows,'RECEIVED_ANALYSIS_SENT_ROOM_UNVERIFIED')
    # SENT can retain the current user and a last assistant snapshot taken
    # before its final text settled. Preserve every earlier identity, including
    # that user; only this operation's last assistant may finish changing.
    prefix_count=offset+1 if len(anchors)==offset+2 and alignment is None else offset
    if uncheckpointed:prefix_count=start
    prefix_authority=alignment['authority']if alignment is not None else _sent_prefix_authority(room,capture,snapshot,prefix_count)
    need(cached['operation']==payload['operation'] and cached['payload_sha256']==native_digest(payload)
        and cached['rendered_sha256']==text_sha(cached['rendered_prompt'])==text_sha(rows[start]['text'])
        and analysis_prompt_bound(payload, cached['rendered_prompt'])
        and sum(row.get('role')=='user' and row.get('text')==cached['rendered_prompt'] for row in rows)==1,
        'RECEIVED_ANALYSIS_SENT_ROOM_UNVERIFIED')
    if not anchors:
        need(record['first_prompt_sha256']==text_sha(cached['rendered_prompt'].replace('\r\n','\n').strip())
            and record['marker']==payload['marker'],'RECEIVED_ANALYSIS_SENT_ROOM_UNVERIFIED')
    if screening:
        need(rows[offset].get('attachments',[])==[] and capture['file_tiles']==[],
            'RECEIVED_ANALYSIS_SENT_ROOM_UNVERIFIED')
    elif uncheckpointed:
        _sent_analysis_tail(capture,payload)
    else:
        materials=[]
        if offset==start:
            for entry in capture.get('prepared_materials',[]):
                value=entry['value'];validate_prepared(value,payload)
                if value['rendered_prompt_sha256']==text_sha(rows[offset]['text']) and value['original_request_matches_material']is True:
                    materials.append(value['attachment_names'])
        else:
            for name,entry in capture['receipt_files'].items():
                value=entry['value']
                if (name.endswith('.intent.json') and value.get('kind')=='NATIVE_200_CHART_FOLLOWUP'
                        and value.get('original_payload_sha256')==native_digest(payload)
                        and value.get('initial_prompt_sha256')==text_sha(rows[start]['text'])
                        and value.get('followup_prompt_sha256')==text_sha(rows[offset]['text'])
                        and value.get('followup_sequence',1)==len(scope['user_rows'])-1):
                    materials.append(value['followup_attachment_names'])
        need(len(materials)==1,'RECEIVED_ANALYSIS_SENT_MATERIAL_UNVERIFIED')
        names=materials[0]
        _sent_chart_tiles(capture,offset,names)
    bound_rows=rows if alignment is None else alignment['rows']
    updated=room.wall_clock();bound_anchors=room_canonical(identities(bound_rows))
    capture['room_recovery']=dict(kind='NATIVE_SENT_ROOM_COMPLETION_SEAL_V1',state='PREPARED',
        operation=payload['operation'],request_sha256=payload['request_sha256'],
        prior_record=copy.deepcopy(snapshot),preserved_prefix_count=prefix_count,
        prior_assistant_anchor=anchors[-1]if len(anchors)==offset+2 and alignment is None else None,
        completed_anchors_sha256=text_sha(bound_anchors),updated_at=updated)
    capture['room_recovery']['prefix_authority']=prefix_authority
    capture['room_recovery']['completed_prefix_snapshot']=retain_prefix_snapshot(room.store.root,record['day'],record['room_id'],bound_rows)
    capture['stage']='SENT_ROOM_SEAL_PREPARED';_save(room.store.root,capture)
    with room.store.open()as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            current=db.execute('SELECT * FROM daily_rooms WHERE day=?',(record['day'],)).fetchone()
            need(current is not None and dict(zip(('day','room_id','state','url','anchors','binding','updated_at'),current))==snapshot,
                'RECEIVED_ANALYSIS_SENT_ROOM_CHANGED')
            _gate(actor)
            capture['status']=raw.status(maintenance_allowed=lambda:False)
            capture['session_observation']=copy.deepcopy(raw.session_observation())
            need(capture['status']=='CONNECTED','RECEIVED_ANALYSIS_BROWSER_NOT_READY')
            need(raw.page.url==record['url'] and room.full_turns()==rows,
                'RECEIVED_ANALYSIS_MESSAGE_SNAPSHOT_CHANGED')
            if uncheckpointed:
                from .native_analysis_material import read_prepared
                from .native_analysis_receipt import read_reviews
                need(_receipts(room.store.root,payload)==capture['receipt_files']
                     and read_prepared(room.store.root,payload)==capture['prepared_materials']
                     and read_reviews(room.store.root,payload)==capture['review_receipts'],
                     'RECEIVED_ANALYSIS_SENT_CHAIN_CHANGED')
            changed=db.execute('UPDATE daily_rooms SET state=\'BOUND\',anchors=?,updated_at=? '
                'WHERE day=? AND room_id=? AND state=\'SENT\' AND url IS ? AND anchors=? AND binding=? AND updated_at=?',
                (bound_anchors,updated,snapshot['day'],snapshot['room_id'],snapshot['url'],snapshot['anchors'],
                    snapshot['binding'],snapshot['updated_at'])).rowcount
            need(changed==1,'RECEIVED_ANALYSIS_SENT_ROOM_CHANGED')
            db.execute('COMMIT')
        except BaseException:
            db.execute('ROLLBACK');raise
    capture['room']=_room_record(room.store.root,record['day'])
    capture['room_recovery']['state']='SEALED'


def _has_analysis_continuation_admission(root, payload):
    """Every native continuation writes an admission before it can start."""
    directory = _directory(root)
    try:
        names = [name for name in os.listdir(directory) if re.fullmatch(
            r'analysis-continuation-[a-f0-9]{64}(?:\.(?:[2-9]|[1-9][0-9]+))?\.admitted\.json', name)]
        if len(names) > 512:
            return True
        for name in names:
            raw = _private_file(directory, name, 262144)
            grant = json.loads(raw, object_pairs_hook=pairs)['grant']
            if grant['operation'] == payload['operation']:
                return True
        return False
    finally:
        os.close(directory)


def _prior_sent_capture(root, payload):
    """Find the last failed seal for this one operation, even after many empty restores."""
    from .native_screening_recovery import _room_record
    record = _room_record(root, payload['operation'][:10], allow_sent=True)
    need(record.pop('_journal_snapshot')['state'] == 'SENT', 'EXPIRED_SENT_ROOM_CHANGED')
    end = len(record['anchors']) + 4
    newer = ()
    directory = _directory(root)
    try:
        deadline = time.monotonic() + 4
        key = digest({k: payload[k] for k in ('operation', 'request_sha256')})[:16]
        pattern = re.compile('received-analysis-observation-' + key + r'-([a-f0-9]{64})\.json')
        candidates = []
        with os.scandir(directory) as entries:
            for entry in entries:
                if time.monotonic() >= deadline:
                    return None
                if pattern.fullmatch(entry.name):
                    info = entry.stat(follow_symlinks=False)
                    candidates.append((info.st_mtime_ns, entry.name, info.st_size))
        candidates.sort()
        while candidates:
            _, name, _ = candidates.pop()
            if time.monotonic() >= deadline:
                return None
            # Canonical captures start with the disposition and errors. Read
            # only that hint on misses, then authenticate the entire file.
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            try:
                info = os.fstat(fd)
                need(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                     and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                     and 0 < info.st_size <= MAX_CAPTURE, 'EXPIRED_SENT_FILE_UNVERIFIED')
                if b'"reason":"RECEIVED_ANALYSIS_SENT_ROOM_UNVERIFIED"' not in os.read(fd, 512):
                    continue
            finally:
                os.close(fd)
            raw = _private_file(directory, name, MAX_CAPTURE)
            pin = hashlib.sha256(raw).hexdigest()
            prior = json.loads(raw, object_pairs_hook=pairs)
            need(pattern.fullmatch(name)[1] == pin and canonical(prior) == raw, 'EXPIRED_SENT_HASH_CHANGED')
            ref = dict(capture_name=name, capture_bytes=len(raw), capture_sha256=pin)
            need(prior['room'] == record and prior['operation'] == payload['operation']
                 and prior['request_sha256'] == payload['request_sha256']
                 and prior['payload_sha256'] == native_digest(payload), 'EXPIRED_SENT_ROOM_CHANGED')
            if len(prior['rows']) == end:
                return prior, ref, *newer
            # A later capture can include one unowned pair. Never trim it,
            # relabel it, or select a different reply from it. Verify this
            # latest view against an independent full pre-extension capture.
            need(len(prior['rows']) == end + 2, 'EXPIRED_SENT_HISTORY_UNVERIFIED')
            if not newer:
                newer = (prior, ref)
                # Identical repeated restores can dominate the archive. Try
                # shorter captures first as a hint only. Both sizes still
                # require the full private digest and transcript checks.
                candidates.sort(key=lambda item: (item[2] + 64 < len(raw), item[0]))
    finally:
        os.close(directory)


def _expired_sent_lookup(actor, room, payload, current, saved, snapshot):
    """A missing old room can prove only non-execution, never a live reply or Send."""
    if (current.get('stage') != 'SENT_ROOM_RESTORE' or current.get('status') != 'CONNECTED'
            or current.get('rows') != [] or len(current.get('review_receipts', [])) != 1
            or len(current.get('receipt_files', {})) != 1):
        return None
    _gate(actor)
    found = _prior_sent_capture(room.store.root, payload)
    if found is None:
        return None
    result = _validate_expired_sent_lookup(room, payload, current, saved, snapshot, *found)
    _gate(actor)
    return result


def _validate_expired_sent_lookup(room, payload, current, saved, snapshot, prior, archived, *later):
    """Recheck the two private captures without invoking the browser."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from .native_screening_recovery import _room_record
    from .native_analysis_material import read_prepared
    from .native_analysis_receipt import read_reviews

    root = room.store.root
    if (current['kind'] != GENERIC_KIND or current.get('room_initial_state') != 'SENT'
            or current['status'] != 'CONNECTED' or current.get('rows') != []
            or not current['history_restore_attempted'] or current['history_restored']
            or current['errors'] != [dict(exception_class='DailyRoomUnavailable',
                reason='NEUROBRO_DAILY_ROOM_NOT_FOUND', stage='SENT_ROOM_RESTORE')]
            or payload['operation'][:10] >= datetime.fromtimestamp(
                current['observed_at'], ZoneInfo('Asia/Jakarta')).date().isoformat()):
        return None
    need(len(later) in (0, 2), 'EXPIRED_SENT_HISTORY_UNVERIFIED')
    captures = [(current, saved), (prior, archived)]
    if later:
        captures.append(later)
    for doc, ref in captures:
        raw = canonical(doc)
        pin = hashlib.sha256(raw).hexdigest()
        key = digest({k: payload[k] for k in ('operation', 'request_sha256')})[:16]
        need(ref == dict(capture_name=f'received-analysis-observation-{key}-{pin}.json',
                         capture_bytes=len(raw), capture_sha256=pin)
             and doc['operation'] == payload['operation'] and doc['request_sha256'] == payload['request_sha256']
             and doc['payload_sha256'] == native_digest(payload), 'EXPIRED_SENT_CAPTURE_UNVERIFIED')
    record = current['room']
    start = len(record['anchors'])
    witness = prior['room_witness']
    fields = ('operation', 'request_sha256', 'payload_sha256', 'room', 'rendered_prompt_receipt',
              'prepared_materials', 'review_receipts', 'receipt_files')
    need(all(current[k] == prior[k] for k in fields)
         and prior['kind'] == GENERIC_KIND and prior['schema_version'] == 2
         and prior['native_source_sha256'] == current['native_source_sha256']
         and prior['room_initial_state'] == snapshot['state'] == 'SENT'
         and prior['status'] == 'CONNECTED' and prior['page_url'] == record['url']
         and record['updated_at'] <= prior['observed_at'] <= prior['finished_at'] <= current['observed_at']
         and prior['stable_snapshot_reads'] == 4 and prior['operation_completed'] is False
         and prior['stage'] in ('CURRENT_ATTACHMENT_WITNESSES', 'AFTER_IMAGE_MATERIALIZATION')
         and prior['errors'] == [dict(exception_class='ValueError',
             reason='RECEIVED_ANALYSIS_SENT_ROOM_UNVERIFIED', stage=prior['stage'])]
         and all(prior[k] == current[k] == 0 for k in ('orders_sent','model_calls','provider_messages','uploads'))
         and not any(doc.get(k) for doc in (prior, current) for k in ('manual_context_receipts',
             'manual_context_tail', 'continuation_not_sent', 'continuation_not_sent_error', 'room_recovery'))
         and start > 0 and start % 2 == 0 and len(prior['rows']) == start + 4
         and len(prior['review_receipts']) == len(prior['receipt_files']) == 1
         and witness['same_loaded_room_verified'] is witness['native_room_matches'] is witness['journal_url_matches'] is True
         and witness['initial_analysis_user_rows'] == [start] and witness['followup_user_rows'] == [start+2],
         'EXPIRED_SENT_PAIR_UNVERIFIED')
    scope = _operation_scope(prior['rows'], witness, prior['receipt_files'], payload=payload)
    need(scope == prior['operation_scope'] and scope['verified'] is scope['reply_complete'] is True,
         'EXPIRED_SENT_SCOPE_UNVERIFIED')
    if later:
        from .native_received_screening import same_historical_prefix
        latest, latest_ref = later
        end = start + 4
        rows = latest['rows']
        need(len(rows) == end + 2 and all(latest[k] == prior[k] for k in fields)
             and all(latest[k] == prior[k] for k in ('kind', 'schema_version', 'native_source_sha256',
                 'status', 'page_url', 'room_initial_state', 'room_witness', 'operation_completed',
                 'stable_snapshot_reads', 'orders_sent', 'model_calls', 'provider_messages', 'uploads'))
             and prior['finished_at'] <= latest['observed_at'] <= latest['finished_at'] <= current['observed_at']
             and latest['errors'] == prior['errors'] and latest['stage'] == prior['stage']
             and not any(latest.get(k) for k in ('manual_context_receipts', 'continuation_not_sent',
                                               'continuation_not_sent_error', 'room_recovery'))
             and _operation_scope(rows, witness, latest['receipt_files'], payload=payload) == latest['operation_scope'] == scope
             and same_historical_prefix(prior['rows'], rows[:end], end),
             'EXPIRED_SENT_PREFIX_CHANGED')
        user, answer = rows[end:]
        identifiers = [r['id'] for r in rows if r['role'] == 'assistant']
        # _turns reports ['UNCONFIRMED'] for a bubble that cannot be
        # matched to the uploader's current list. This later, unowned row
        # supplies no attachment or decision evidence. The original chart
        # witnesses at start and start+2 remain mandatory and unchanged.
        need(user.get('role') == 'user' and user.get('attachments', []) in ([], ['UNCONFIRMED'])
             and type(user.get('text')) is str and user['text'].strip()
             and payload['marker'] not in user['text']
             and all(r['text'] not in user['text'] for r in prior['rows'][start::2])
             and answer.get('role') == 'assistant' and answer.get('complete') is True
             and type(answer.get('text')) is str and answer['text'].strip()
             and type(answer.get('id')) is str and re.fullmatch('[A-Za-z0-9_.:-]{1,160}', answer['id'])
             and len(set(identifiers)) == len(identifiers)
             and [tile['row'] for tile in latest['file_tiles']] == [start, start+2],
             'EXPIRED_SENT_UNOWNED_TAIL_UNVERIFIED')
    _sent_prefix_authority(room, prior, snapshot, start)
    _sent_analysis_tail(prior, payload, require_review=True)
    need(_room_record(root, record['day'], allow_sent=True) == dict(record, _journal_snapshot=snapshot)
         and _receipts(root, payload) == prior['receipt_files']
         and read_prepared(root, payload) == prior['prepared_materials']
         and read_reviews(root, payload) == prior['review_receipts']
         and not _has_analysis_continuation_admission(root, payload), 'EXPIRED_SENT_CUSTODY_CHANGED')
    # Preserve the actual failure, old capture hash and original timestamps.
    # The second receipt is evidence of a failed lookup, not a new observation
    # of the old answer. Only the worker's rollover fence may consume it.
    result = _observation_result(prior, archived, generic=True)
    result['expired_sent_lookup'] = dict(saved, kind='NATIVE_EXPIRED_SENT_LOOKUP_V1',
        historical_capture_sha256=archived['capture_sha256'],
        shared_sha256=native_digest({key: current[key] for key in fields}),
        **{k: current[k] for k in ('operation', 'request_sha256', 'observed_at', 'finished_at',
            'status', 'stage', 'errors', 'history_restore_attempted', 'history_restored',
            'room_initial_state', 'operation_completed', 'orders_sent', 'model_calls', 'provider_messages', 'uploads')})
    if later:
        result['expired_sent_history'] = dict(latest_ref, historical_capture_sha256=archived['capture_sha256'],
            owned_end=end, rows=len(latest['rows']), finished_at=latest['finished_at'])
    need(len(canonical(result)) <= 690000)
    return result


class _FirstAnalysisHistory:
    """Continue the bounded search for a first, unanchored SENT analysis.

    A cursor only changes search order. An expiry witness additionally needs
    every distinct, settled foreign conversation in the unchanged sidebar.
    """
    def __init__(self, room, payload, record, capture):
        from .native_received_screening import read_ended_return
        self.room, self.payload, self.record = room, payload, record
        self.root = room.store.root
        self.observed_at = capture['observed_at']
        self.key = native_digest([payload['request_sha256'], record])
        self.name = 'initial-analysis-history-' + self.key + '.json'
        self.prompt = capture['rendered_prompt_receipt']['rendered_prompt']
        self.stamps = re.findall(r'Waktu data: (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d{3} UTC\.', self.prompt)
        self.ended = read_ended_return(self.root, payload)
        self.complete = False
        self.suspect = False
        self.normalized = ' '.join(self.prompt.split())
        self.check(capture['rows'])

    def check(self, rows):
        # A partial echo prevents retirement even though it cannot authenticate
        # the turn. Continue trying to find the full prompt in this case.
        for row in rows:
            text = row.get('text') or ''
            if (self.payload['marker'] in text or any(stamp in text for stamp in self.stamps)
                    or ' '.join(text.split()) == self.normalized):
                self.suspect = True

    def order(self, ordered):
        from .native_analysis_terminal import ended_initial_wait
        self.titles = native_digest([[row['text'], row['label']] for row, _ in ordered])
        self.count = len(ordered)
        now = time.time()
        self.allowed = (0 < self.count <= 512 and len(self.stamps) == 1
                        and ended_initial_wait(self.ended) and now >= self.ended['value']['at'] + 45)
        self.seen, self.started, self.index = {}, now, 0
        folder = _directory(self.root)
        try:
            try:
                old = json.loads(_private_file(folder, self.name, 65536), object_pairs_hook=pairs)
            except FileNotFoundError:
                return ordered
        finally:
            os.close(folder)
        need(old['key'] == self.key and type(old['suspect']) is bool)
        self.suspect |= old['suspect']
        if old['titles'] == self.titles and self.count and 0 <= now - old['started'] <= 3500:
            self.index = old['next'] % self.count
            if not self.allowed or old['started'] < self.ended['value']['at'] + 45:
                return ordered[self.index:] + ordered[:self.index]
            self.seen, self.started = old['seen'], old['started']
            keys = {str(i) for i in range(self.count)}
            need(all(k in keys and re.fullmatch('[0-9a-f]{64}', v)
                     for k,v in self.seen.items()))
            # Give an unfinished selection a full window on the next tick.
            # Keep the rotation among gaps so a slow one cannot starve others.
            if len(self.seen) < self.count:
                for step in range(self.count):
                    candidate = (self.index + step) % self.count
                    if str(candidate) not in self.seen:
                        self.index = candidate
                        break
        return ordered[self.index:] + ordered[:self.index]

    def save(self):
        from .native_turn_batch import _write
        _write(self.root, self.name, dict(key=self.key, titles=self.titles, seen=self.seen,
            started=self.started, next=self.index, suspect=self.suspect), replace=True)

    def advance(self):
        # Move past even a slow candidate next time. It remains unverified
        # until a later visit actually observes a stable change of room.
        self.current = str(self.index)
        self.index = (self.index + 1) % self.count
        self.save()

    def _older_singleton(self, rows, choice):
        """Classify a historical sidebar entry, never an answer to this request.

        Some older chats show only one assistant row. Require an explicit
        prior calendar date and the same stable native identity on separate
        visits, both reached by an actual change from another conversation.
        """
        from datetime import date
        from .native_analysis_terminal import _read_json
        from .native_turn_batch import _write
        if (len(rows) != 1 or rows[0].get('role') != 'assistant'
                or rows[0].get('complete') is not True or not rows[0].get('text', '').strip()
                or type(rows[0].get('id')) is not str or not rows[0]['id'].strip()
                or len(rows[0]['id']) > 256 or self.count < 2):
            return False
        # Do not infer a year or a timezone from a relative heading.
        parts = re.fullmatch(r'(\d{1,2}) ([A-Za-z]+) (\d{4})', choice['label'])
        if not parts:
            return False
        months = ('jan january januari', 'feb february februari', 'mar march maret',
                  'apr april', 'may mei', 'jun june juni', 'jul july juli',
                  'aug august agu agt agustus', 'sep sept september', 'oct october okt oktober',
                  'nov november', 'dec december des desember')
        month = next((n for n, names in enumerate(months, 1) if parts[2].lower() in names.split()), 0)
        try:
            previous = date(int(parts[3]), month, int(parts[1]))
        except ValueError:
            return False
        if (date.fromisoformat(self.record['day']) - previous).days < 2:
            return False
        # The title cannot establish authorship. Bind its position and the
        # whole menu to a content + ID fingerprint, never a DOM button number.
        witness = native_digest([self.key, self.titles, self.current, choice['label'],
                                 choice['text'], identities(rows)])
        name = 'analysis-prior-turn-' + self.key + '-' + self.current + '.json'
        saved = _read_json(self.root, name)
        if saved is None or saved.get('witness') != witness or saved['at'] < self.started:
            _write(self.root, name, dict(at=time.time(), witness=witness), replace=True)
            return False
        return self.started <= saved['at'] <= self.observed_at - 1

    def foreign(self, rows, choice):
        if not self.allowed or self.suspect or self.room.bridge.page.url != self.record['url']:
            return False
        pair = (len(rows) >= 2 and rows[-2].get('role') == 'user'
                and rows[-1].get('role') == 'assistant' and rows[-1].get('complete') is True
                and all(row.get('text') for row in rows[-2:]))
        if not pair and not self._older_singleton(rows, choice):
            return False
        # Ignore presentation-only ID changes. The same content seen under
        # two different sidebar buttons cannot account for two conversations.
        token = native_digest([[row.get('role'), row.get('text')] for row in rows])
        if self.seen.get(self.current, token) != token:
            self.seen.clear()
        self.seen[self.current] = token
        self.save()
        # The final bounds and stability check must still be made on a
        # complete user/assistant pair, also enforced by the worker.
        self.complete = pair and len(set(self.seen.values())) == self.count
        return self.complete

    def seal(self, actor, capture):
        from .native_screening_recovery import _room_record
        raw = self.room.bridge
        _gate(actor)
        current = _room_record(self.root, self.payload['operation'][:10], allow_sent=True)
        snapshot = current.pop('_journal_snapshot')
        need(snapshot['state'] == 'SENT' and current == self.record and not self.suspect
             and self.complete and capture['stable_snapshot_reads'] == 4
             and not capture['room_witness']['native_room_matches']
             and not capture['operation_scope']['verified'] and not capture['file_tiles']
             and not capture['receipt_files'] and not capture['review_receipts']
             and not capture.get('manual_context_receipts') and len(capture['prepared_materials']) == 1
             and not _has_analysis_continuation_admission(self.root, self.payload)
             and raw.page.url == self.record['url'] and raw.status(maintenance_allowed=lambda: False) == 'CONNECTED')
        capture['session_observation'] = copy.deepcopy(raw.session_observation())
        choices = self.room.history.rows()
        _gate(actor)
        need(capture['session_observation'].get('reason') == 'CONNECTED'
             and native_digest([[row['text'], row['label']] for row in choices]) == self.titles
             and self.room.full_turns() == capture['rows'] and raw.page.url == self.record['url'])
        capture['analysis_ended_return'] = self.ended
        capture['analysis_history_absence'] = dict(kind='NATIVE_INITIAL_ANALYSIS_EXHAUSTED_V1',
            started_at=self.started, finished_at=time.time(), choices_sha256=self.titles,
            choices_count=self.count, selected_count=self.count, stable_count=self.count,
            target_matches=0, marker_mentions=0, stamp_mentions=0, actor_owned=True, sidebar_unchanged=True,
            observations_sha256=native_digest(self.seen))


def observe(actor, delegated, value):
    payload = validate(value); _gate(actor)
    screening = value['action']=='SCREENING_RECEIVED_OBSERVE'
    generic = value['action'] == GENERIC_ACTION or screening
    operation, request = payload['operation'], payload['request_sha256']
    kind = ('NATIVE_RECEIVED_SCREENING_OBSERVATION_V1'if screening else GENERIC_KIND) if generic else KIND
    from .native_screening_recovery import _native_source_digest, NATIVE_DOM_SHA256, _room_record
    room, raw, native = delegated.daily_room, delegated.bridge, delegated.native
    need(room is not None and room.bridge is raw and room.native is native
         and _native_source_digest(native) == NATIVE_DOM_SHA256)
    capture = dict(schema_version=2 if generic else 1, kind=kind, operation=operation,
        request_sha256=request, payload_sha256=native_digest(payload) if generic else digest(payload), observed_at=time.time(),
        native_source_sha256=NATIVE_DOM_SHA256, operation_completed=False,
        orders_sent=0, model_calls=0, provider_messages=0, uploads=0,
        history_restore_attempted=False, history_restored=False, status=None,
        stage='BOUND_ROOM_READ', errors=[])
    old_deadline, old_visible = raw.operation_deadline, raw._visible
    missing_names=object();old_names=getattr(raw,'uploaded_names',missing_names);names_changed=False
    terminal_ui=None
    analysis_terminal_ui=None
    posted_history = False
    observed_technical_idle = None
    observed_legacy_idle = None
    technical_result = None
    failure_observed = False
    with room.lock:
        try:
            raw.operation_deadline = raw.clock() + 25
            raw._visible = room.original_visible
            _gate(actor)
            # uploaded_names is the previous Send's attachment projection hint,
            # not evidence that a plain manual message contains those files.
            # The actor owns this read; actual owned uploads remain proven by
            # positive per-turn DOM file tiles below. Never change the hint
            # before ownership validation, and restore the exact prior object.
            raw.uploaded_names=[];names_changed=True
            record = _room_record(room.store.root, operation[:10],allow_sent=generic)
            snapshot=record.pop('_journal_snapshot',None)
            capture['room'] = record
            if snapshot is not None:capture['room_initial_state']=snapshot['state']
            capture['stage'] = 'CURRENT_NATIVE_STATUS'
            # Native maintenance helper cannot click when its predicate is false.
            capture['status'] = raw.status(maintenance_allowed=lambda: False)
            capture['session_observation'] = copy.deepcopy(raw.session_observation())
            capture['initial_page_url'] = raw.page.url
            capture['page_url'] = raw.page.url
            cached = delegated.prompt_cache.read(payload)
            need(cached is not None, 'RECEIVED_ANALYSIS_PROMPT_CACHE_MISSING')
            capture['rendered_prompt_receipt'] = cached
            capture['receipt_files'] = _receipts(room.store.root, payload)
            if generic and not screening:
                from .native_received_continuation import read_manual_contexts
                context_receipts=read_manual_contexts(room.store.root,payload)
                if context_receipts:capture['manual_context_receipts']=context_receipts
            if generic:
                from .native_analysis_material import read_prepared
                capture['prepared_materials'] = [] if screening else read_prepared(room.store.root,payload)
                try:
                    from .native_analysis_receipt import read_reviews
                except ImportError:
                    capture['review_receipts'] = []
                else:
                    capture['review_receipts'] = read_reviews(room.store.root,payload)
            capture['stage'] = 'INITIAL_NATIVE_ROWS'
            rows = room.full_turns(); capture['rows'] = rows
            _save(room.store.root, capture)
            restore_state='BOUND'if snapshot is None else snapshot['state']
            # History ownership is a read-only BOUND view, as in _room_witness.
            # Preserve real SENT and require its unchanged strict seal/CAS below.
            history_state='BOUND'if restore_state=='SENT'else restore_state
            capture['history_match_state']=history_state
            binding = {key: record[key] for key in ('first_prompt_sha256', 'marker', 'history_titles')}
            if record['identifier_reconciliation'] is not None:
                binding['identifier_reconciliation'] = record['identifier_reconciliation']
            prefix_identity = (record['day'], record['room_id'])
            restore_needed = not DailyRoom.matches(rows, record['anchors'], binding,
                history_state, archive_root=room.store.root, prefix_identity=prefix_identity)
            restore_options = {'prefix_identity': prefix_identity}
            search = None
            analysis_search = False
            analysis_marker_seen = False
            first_search = None
            initial_search_exhausted = False
            if (generic and not screening and history_state == 'BOUND'
                    and capture['status'] == 'CONNECTED' and not restore_needed
                    and raw.page.url == record['url']
                    and not any(row.get('role') == 'user' and row.get('text') == cached['rendered_prompt']
                        for row in rows)):
                # A retained room prefix can load without the newer owned
                # analysis turn. Reopen history only for the exact saved
                # prompt, and leave the send outcome unchanged if absent.
                from .native_received_screening import claim_history_search

                # A partial echo of the data time also precludes an absence
                # witness. Only the exact full question can prove presence.
                stamp = None
                if advisory_analysis(payload) and analysis_prompt_bound(payload, cached['rendered_prompt']):
                    stamp = cached['rendered_prompt'].split('Waktu data: ', 1)[1].split(' UTC.', 1)[0]

                def analysis_target(candidate):
                    nonlocal analysis_marker_seen
                    _gate(actor)
                    users = [row['text'] for row in candidate if row.get('role') == 'user']
                    analysis_marker_seen = analysis_marker_seen or any(
                        payload['marker'] in row.get('text', '') or (stamp and stamp in row.get('text', ''))
                        for row in candidate)
                    if (raw.page.url == record['url'] and users.count(cached['rendered_prompt']) == 1
                            and analysis_prompt_bound(payload, cached['rendered_prompt'])):
                        return True
                    if (restore_state == 'SENT' and not analysis_marker_seen
                            and analysis_prompt_bound(payload, cached['rendered_prompt'])
                            and raw.page.url == record['url'] and record['anchors']
                            and len(candidate) >= len(record['anchors'])
                            and candidate[-1].get('role') == 'assistant'
                            and candidate[-1].get('complete') is True
                            and DailyRoom.matches(candidate, record['anchors'], binding,
                                history_state, archive_root=room.store.root, prefix_identity=prefix_identity)):
                        # Give restore() its full selected-room settling
                        # window. This is only a bounded observation.
                        return False
                    return None

                def analysis_status():
                    _gate(actor)
                    return raw.status(maintenance_allowed=lambda: False)

                if claim_history_search(room.store.root, payload, time.time()):
                    restore_needed = True
                    analysis_search = True
                    analysis_target(rows)
                    restore_options.update(target=analysis_target, check_status=analysis_status)
            if (generic and not screening and restore_state == 'SENT' and not restore_needed
                    and capture['status'] == 'CONNECTED' and raw.page.url == record['url']
                    and rows and rows[-1].get('role') == 'user'
                    and rows[-1].get('text') == cached['rendered_prompt']):
                from .native_analysis_terminal import claim_history_read, ended_initial_wait, read_terminal_ui
                from .native_received_screening import read_ended_return
                ended = read_ended_return(room.store.root, payload)
                if (ended_initial_wait(ended)
                        and read_terminal_ui(raw, native, cached['rendered_prompt']) is None
                        and claim_history_read(room.store.root, payload)):
                    def posted_target(candidate):
                        _gate(actor)
                        if raw.page.url != record['url']:
                            return None
                        offsets = [index for index, row in enumerate(candidate)
                            if row.get('role') == 'user' and row.get('text') == cached['rendered_prompt']]
                        if len(offsets) != 1 or offsets[0] < len(candidate) - 2:
                            return None
                        return (offsets[0] == len(candidate) - 2 and candidate[-1].get('role') == 'assistant'
                                and candidate[-1].get('complete') is True)

                    restore_needed = True
                    posted_history = True
                    restore_options.update(target=posted_target,
                        check_status=lambda: raw.status(maintenance_allowed=lambda: False))
            if screening:
                from .native_received_screening import (HISTORY_SEARCH_KIND, TERMINAL_ANCESTOR_ABSENT, claim_history_search,
                    history_target, retained_reviewed_observation)

                marker_seen = False

                def screening_target(candidate):
                    nonlocal marker_seen
                    _gate(actor)
                    sample = history_target(candidate, record, cached, payload, room.store.root,
                        raw.page.url, restore_state)
                    marker_seen = marker_seen or sample['marker_mentions'] > 0
                    return sample

                def screening_status():
                    _gate(actor)
                    return raw.status(maintenance_allowed=lambda: False)

                initial_target = screening_target(rows)['target']
                restore_needed = restore_needed or initial_target is not True
                started = time.time()
                reviews = capture.get('review_receipts', [])
                if capture['status'] == 'CONNECTED' and (restore_needed or not reviews):
                    retained = retained_reviewed_observation(room.store.root, payload, record,
                        cached, reviews, started, raw.clock, live_rows=rows,
                        live_url=raw.page.url, marker_seen=marker_seen, receipt_files=capture['receipt_files'])
                    if retained is not None:
                        _gate(actor)
                        result = _observation_result(*retained, generic=True)
                        if started - retained[0]['finished_at'] > 120:
                            result['retained_screening_end'] = True
                        return result
                if restore_needed and capture['status'] == 'CONNECTED':
                    if claim_history_search(room.store.root, payload, started):
                        search = dict(kind=HISTORY_SEARCH_KIND, operation=operation, request_sha256=request,
                            day=record['day'], room_id=record['room_id'],
                            rendered_prompt_sha256=cached['rendered_sha256'], started_at=started,
                            history_reselected=False, actor_owned=True, stage='SCREENING')
                        restore_options['target'] = lambda candidate: screening_target(candidate)['target']
                        restore_options['check_status'] = screening_status
                    else:
                        restore_needed = False
                        capture['history_search_cooldown'] = True
            if capture['status'] == 'CONNECTED' and restore_needed:
                capture['history_restore_attempted'] = True; capture['stage'] = restore_state+'_ROOM_RESTORE'
                if screening:
                    capture['operation_scope'] = dict(verified=False, initial_user=None,
                        latest_user=None, user_rows=[], reply_row=None, reply_complete=False,
                        unmatched_intents=[], reason='SCREENING_HISTORY_ROOM_UNVERIFIED')
                _gate(actor)
                try:
                    # Leave time for the existing final source and session checks.
                    if screening:
                        raw.operation_deadline -= 2
                    if (generic and not screening and 'target' not in restore_options
                            and restore_state == 'SENT' and record['anchors'] == []
                            and record['marker'] == payload['marker']
                            and record['first_prompt_sha256'] == text_sha(cached['rendered_prompt'].replace('\r\n', '\n').strip())
                            and analysis_prompt_bound(payload, cached['rendered_prompt'])):
                        # Pre-Send titles describe earlier conversations. A long
                        # sidebar must not restart from the same button every tick.
                        first_search = _FirstAnalysisHistory(room, payload, record, capture)
                        restore_options['first_search'] = first_search
                        def passive_status():
                            _gate(actor)
                            return raw.status(maintenance_allowed=lambda: False)
                        restore_options['check_status'] = passive_status
                    rows = room.restore(record['anchors'], binding, history_state, **restore_options)
                    if first_search is not None and first_search.complete:
                        initial_search_exhausted = True
                except BaseException as error:
                    # A history load can expose a challenge or another room.
                    # Retain that actual observation without hiding the refusal.
                    failure_observed = False
                    try:
                        capture['status']=raw.status(maintenance_allowed=lambda:False)
                        capture['session_observation']=copy.deepcopy(raw.session_observation())
                        capture['rows']=room.full_turns();capture['page_url']=raw.page.url
                        failure_observed = True
                    except Exception:pass
                    # Without an archived prefix, the original first-send
                    # journal can bind only an exhausted UNKNOWN search. It
                    # cannot authorize another send in this day's room.
                    if (search is None or not failure_observed or not isinstance(error, DailyRoomUnavailable)
                            or str(error) != 'NEUROBRO_DAILY_ROOM_NOT_FOUND'
                            or restore_state != 'SENT' or record['anchors'] != []
                            or re.fullmatch(r'\d{4}-\d\d-\d\d:robot-v9:\d+:screening:0:[12]', operation) is None
                            or record['marker'] != payload['marker']
                            or record['first_prompt_sha256'] != text_sha(cached['rendered_prompt'].replace('\r\n', '\n').strip())
                            or capture['status'] != 'CONNECTED' or screening_target(capture['rows'])['marker_mentions']
                            or marker_seen):
                        raise
                    rows = capture['rows']
                    initial_search_exhausted = True
                finally:
                    if screening:
                        raw.operation_deadline += 2
                capture['rows'] = rows; capture['history_restored'] = not initial_search_exhausted
                capture['page_url'] = raw.page.url
                if search is not None:
                    search['history_reselected'] = not initial_search_exhausted
            _gate(actor); capture['stage'] = 'CURRENT_ATTACHMENT_WITNESSES'
            capture['room_witness'] = _room_witness(record,rows,raw,room.store.root,cached,
                capture['receipt_files'],payload=payload,generic=generic)
            if screening:
                from .native_received_screening import operation_scope,review_identity_rows
                witness=capture['room_witness'];witness['initial_screening_user_rows']=witness.pop('initial_analysis_user_rows')
                witness['same_loaded_room_verified'] = bool(witness['same_loaded_room_verified']
                    and screening_target(rows)['target'] is True)
                scope=operation_scope(rows,witness,capture.get('review_receipts',[]),payload,room=record)
                capture['operation_scope']=scope
                if scope.get('verified') is not True:
                    def identity_check():
                        _gate(actor)
                        need(raw.clock()<raw.operation_deadline,'SCREENING_REVIEW_IDENTITY_READ_DEADLINE')
                    identity=review_identity_rows(room.store.root,payload,rows,witness,
                        capture.get('review_receipts',[]),cached,record,capture['page_url'],
                        capture['observed_at'],identity_check)
                    if identity is not None:
                        capture['screening_review_identity']=identity
                        scope=operation_scope(rows,witness,capture.get('review_receipts',[]),payload,
                            identity_rows=identity['source_observation']['rows'],room=record)
                witness['followup_user_rows']=scope['user_rows'][1:]
            else:scope = _operation_scope(rows,capture['room_witness'],capture['receipt_files'],
                manual_contexts=capture.get('manual_context_receipts',()),payload=payload) if generic else None
            if generic: capture['operation_scope'] = scope
            if generic and not screening:
                from .native_received_continuation import manual_context_tail
                tail=manual_context_tail(capture,payload)
                if tail is not None:capture['manual_context_tail']=tail
            selected = scope['user_rows'] if scope is not None else None
            capture['file_tiles'] = [] if screening else _file_tiles(room, raw, native, rows, capture['receipt_files'],
                prepared=capture.get('prepared_materials',()),indices=selected)
            if (generic and capture['status'] == 'CONNECTED' and scope.get('verified') is True
                    and scope.get('reply_complete') is True):
                rows = _materialize_images(actor, room, raw, native, capture, selected)
            capture['in_process_data_file_deliveries'] = copy.deepcopy(getattr(raw, 'data_file_deliveries', []))
            if not generic:
                capture['room_witness'] = _room_witness(record, rows, raw, room.store.root, cached, capture['receipt_files'])
            def stable_rows():
                current = room.full_turns()
                if screening and current != rows:
                    from .native_received_screening import same_historical_prefix
                    start = scope['initial_user']
                    verified = same_historical_prefix(rows, current,
                        len(record['anchors']) if start is None else start)
                else:
                    verified = current == rows
                need(verified and raw.page.url == capture['page_url'],
                    'RECEIVED_ANALYSIS_MESSAGE_SNAPSHOT_CHANGED')
                capture['rows'] = current
                return current

            rows = stable_rows()
            if generic:
                terminal_ui=None
                if screening and rows and rows[-1].get('role')=='user':
                    from .native_received_screening import read_terminal_body
                    terminal_diagnostic={}
                    terminal_ui=read_terminal_body(raw,cached['rendered_prompt'],payload['marker'],
                        diagnostics=terminal_diagnostic)
                    if terminal_diagnostic:capture['terminal_ui_diagnostic']=terminal_diagnostic
                if (not screening and capture['status'] == 'CONNECTED' and restore_state == 'SENT'
                        and scope['verified'] and scope['initial_user'] == scope['latest_user'] == len(rows) - 1
                        and scope['reply_row'] is None and capture['receipt_files'] == {}
                        and capture.get('review_receipts') == [] and not capture.get('manual_context_receipts')
                        and len(capture['prepared_materials']) == 1):
                    from .native_analysis_terminal import read_terminal_ui, readback_observed
                    from .native_received_screening import read_ended_return
                    ended = read_ended_return(room.store.root, payload)
                    if ended is not None:
                        posted_history = posted_history and capture['history_restored']
                        allow_idle = posted_history or readback_observed(room.store.root, capture) is not None
                        analysis_terminal_ui = read_terminal_ui(raw, native, cached['rendered_prompt'], allow_idle=allow_idle)
                capture['stable_snapshot_reads'] = 1
                for _ in range(3):
                    _gate(actor); raw.page.wait_for_timeout(250)
                    rows = stable_rows()
                    if terminal_ui is not None:
                        from .native_received_screening import terminal_ui_authority
                        sampled_ui=read_terminal_body(raw,cached['rendered_prompt'],payload['marker'])
                        need(sampled_ui is not None and terminal_ui_authority(sampled_ui)==terminal_ui_authority(terminal_ui),
                             'SCREENING_TERMINAL_UI_CHANGED')
                    if analysis_terminal_ui is not None:
                        need(read_terminal_ui(raw, native, cached['rendered_prompt'], allow_idle=allow_idle) == analysis_terminal_ui,
                             'ANALYSIS_TERMINAL_UI_CHANGED')
                    capture['stable_snapshot_reads'] += 1
                if (posted_history and capture['history_restored'] and scope['verified']
                        and scope['initial_user'] == scope['latest_user'] == len(rows) - 1
                        and scope['reply_row'] is None):
                    from .native_analysis_terminal import readback_observed
                    readback_observed(room.store.root, capture, retain=True)
                if analysis_terminal_ui is not None:
                    from .native_analysis_terminal import IDLE_UI, confirm_idle, retain_terminal, seal_terminal
                    if analysis_terminal_ui['kind'] == IDLE_UI:
                        analysis_terminal_ui = confirm_idle(room.store.root, capture, analysis_terminal_ui)
                    if analysis_terminal_ui is not None:
                        capture['analysis_ended_return'] = ended
                        capture['analysis_posted_terminal'] = seal_terminal(capture, payload, analysis_terminal_ui)
                        retain_terminal(room.store.root, capture['analysis_posted_terminal'])
                if search is not None:
                    capture['status'] = raw.status(maintenance_allowed=lambda: False)
                    capture['session_observation'] = copy.deepcopy(raw.session_observation())
                    rows = stable_rows()
                    sampled = screening_target(rows)
                    target = sampled.pop('target')
                    outcome = 'INCONCLUSIVE'
                    if capture['status'] == 'CONNECTED':
                        if target is True:
                            outcome = 'TARGET_OBSERVED'
                        elif (capture['session_observation'].get('reason') == 'CONNECTED'
                                and not marker_seen and target is False):
                            outcome = TERMINAL_ANCESTOR_ABSENT if 'terminal_ancestor' in sampled else 'TARGET_ABSENT'
                        elif (capture['session_observation'].get('reason') == 'CONNECTED'
                                and not marker_seen and initial_search_exhausted):
                            outcome = 'UNBOUND_INITIAL_EXHAUSTED'
                    if outcome != TERMINAL_ANCESTOR_ABSENT:
                        sampled.pop('terminal_ancestor', None)
                    search.update(sampled, outcome=outcome, finished_at=time.time())
                    capture['screening_history_search'] = search
                if (analysis_search and capture['history_restore_attempted']
                        and capture['history_restored'] and capture.get('room_initial_state') == 'SENT'
                        and scope.get('reason') == 'INITIAL_PROMPT_NOT_UNIQUE'
                        and capture['room_witness']['initial_analysis_user_rows'] == []
                        and capture['room_witness']['native_room_matches'] is True
                        and capture['room_witness']['journal_url_matches'] is True
                        and not any(capture.get(key) for key in (
                            'receipt_files', 'review_receipts', 'manual_context_receipts', 'file_tiles'))
                        and len(capture['prepared_materials']) == 1):
                    prepared = capture['prepared_materials'][0]['value']
                    if (prepared.get('original_request_matches_material') is True
                            and prepared.get('rendered_prompt_sha256') == cached['rendered_sha256']
                            and not _has_analysis_continuation_admission(room.store.root, payload)):
                        capture['status'] = raw.status(maintenance_allowed=lambda: False)
                        capture['session_observation'] = copy.deepcopy(raw.session_observation())
                        rows = stable_rows()
                        if (capture['status'] == 'CONNECTED'
                                and capture['session_observation'].get('reason') == 'CONNECTED'
                                and analysis_target(rows) is False):
                            capture['analysis_history_absence'] = dict(
                                rows_count=len(rows), rows_sha256=digest(rows), marker_mentions=0)
                if first_search is not None and first_search.complete:
                    first_search.seal(actor, capture)
                if (snapshot['state']=='SENT' and capture['status']=='CONNECTED'
                        and scope.get('verified')is True and scope.get('reply_complete')is True):
                    _seal_sent_room(actor,room,raw,payload,capture,snapshot,screening=screening)
            _gate(actor); capture['stage'] = 'OBSERVED_WITHOUT_COMPLETION'
            if generic and not screening:
                from .native_analysis_technical import read_idle_custody
                try:
                    observed_technical_idle=read_idle_custody(actor,room,raw,native,_project_operation(capture),payload)
                except (KeyError,TypeError,ValueError,OSError):
                    observed_technical_idle=None
                if observed_technical_idle is None:
                    from .native_legacy_unknown import idle_candidate
                    try:
                        observed_legacy_idle=idle_candidate(actor,room,raw,capture,payload)
                    except (AttributeError,KeyError,TypeError,ValueError,OSError):
                        observed_legacy_idle=None
        except BaseException as error:
            reason = str(error)
            capture['errors'].append(dict(exception_class=type(error).__name__,
                reason=reason if re.fullmatch('[A-Z][A-Z0-9_]{0,119}', reason) else None,
                stage=capture['stage']))
        finally:
            raw.operation_deadline, raw._visible = old_deadline, old_visible
            if names_changed:
                if old_names is missing_names:del raw.uploaded_names
                else:raw.uploaded_names=old_names
        capture['finished_at'] = time.time()
        if screening:
            if (capture['errors']==[]and capture['stage']=='OBSERVED_WITHOUT_COMPLETION'
                    and terminal_ui is not None):
                from .native_received_screening import terminal_error_proof,retain_terminal_error
                try:
                    proof=terminal_error_proof(capture,payload,terminal_ui)
                    retain_terminal_error(room.store.root,proof,cached['rendered_prompt'])
                except (OSError,ValueError,KeyError,TypeError) as error:
                    code=str(error)
                    capture['screening_terminal_error_error']=dict(exception_class=type(error).__name__,
                        reason=code if re.fullmatch('[A-Z][A-Z0-9_]{0,119}',code)else None)
                else:capture['screening_terminal_error']=proof
            # Observe the native call's first retained return only. This does
            # not ask a model, authorize a new Send, or close any operation.
            capture['screening_ended_return'] = None
            try:
                from .native_received_screening import read_ended_return
                capture['screening_ended_return'] = read_ended_return(room.store.root,payload)
            except Exception as error:
                code=str(error)
                capture['screening_ended_return_error'] = dict(exception_class=type(error).__name__,
                    reason=code if re.fullmatch('[A-Z][A-Z0-9_]{0,119}',code) else None)
        if generic and not screening:
            # A lost HTTP return may hide a positive native NOT_SENT receipt.
            # Expose only the latest independently verified private custody;
            # this passive read cannot admit, replay or complete an operation.
            capture['continuation_not_sent'] = None
            try:
                from .native_received_continuation import read_not_sent
                capture['continuation_not_sent'] = read_not_sent(room.store.root,payload,capture)
            except Exception as error:
                code=str(error)
                capture['continuation_not_sent_error'] = dict(exception_class=type(error).__name__,
                    reason=code if re.fullmatch('[A-Z][A-Z0-9_]{0,119}',code) else None)
        saved = _save(room.store.root, capture)
        if (not capture['errors'] and not screening and first_search is not None and first_search.complete
                and capture.get('analysis_history_absence')):
            from .native_daily_room import retain_initial_absence
            retain_initial_absence(room.store.root, payload, record, capture)
        if failure_observed and value['action'] == GENERIC_ACTION:
            try:
                retained = _expired_sent_lookup(actor, room, payload, capture, saved, snapshot)
            except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
                retained = None  # Preserve the original unresolved failure.
            if retained is not None:
                return retained
        if observed_technical_idle is not None and not capture['errors']:
            from .native_analysis_technical import terminal_from_idle
            technical_result=_observation_result(capture,saved,generic=True)
            try:
                terminal=terminal_from_idle(actor,room,technical_result['observation'],technical_result,payload,observed_technical_idle)
            except (KeyError,TypeError,ValueError,OSError):
                terminal=None
            if terminal is not None:
                supported={**technical_result,'technical_terminal_receipt':terminal}
                if len(canonical(supported))<=690000:
                    technical_result=supported
        if observed_legacy_idle is not None and not capture['errors'] and technical_result is None:
            from .native_legacy_unknown import retain_idle_pair
            projected=_observation_result(capture, saved, generic=True)
            try:
                legacy_idle=retain_idle_pair(actor,room.store.root,observed_legacy_idle,projected)
            except (AttributeError,KeyError,TypeError,ValueError,OSError):
                legacy_idle=None
            if legacy_idle is not None:
                supported={**projected,'legacy_unknown_idle_pair':legacy_idle}
                if len(canonical(supported))<=690000:
                    technical_result=supported
        if screening:
            from .native_received_screening import retain_ended_capture
            try:
                retain_ended_capture(room.store.root, payload, capture, saved)
            except (OSError, ValueError):
                pass  # The original immutable capture was already committed.
        progress = capture.get('screening_history_search', {})
        if (screening and capture['errors'] == [] and progress.get('outcome') == 'TARGET_OBSERVED'
                and capture['operation_scope']['verified'] is True):
            try:
                claim_history_search(room.store.root, payload, progress['started_at'], target_observed=True)
            except (OSError, ValueError):
                pass  # The immutable observed result already exists.
    return technical_result if technical_result is not None else _observation_result(capture, saved, generic=generic)


def _observation_result(capture, saved, *, generic):
    rows = capture.get('rows', []); last = rows[-1] if rows else {}
    result = dict(kind=capture['kind'], operation=capture['operation'], request_sha256=capture['request_sha256'],
        observed_at=capture['observed_at'], status=capture['status'], stage=capture['stage'],
        operation_completed=False, row_count=len(rows),
        same_loaded_room_verified=capture.get('room_witness', {}).get('same_loaded_room_verified', False),
        last_loaded_row_role=last.get('role'), last_loaded_reply_complete=last.get('complete'),
        last_loaded_reply_sha256=text_sha(last['text']) if type(last.get('text')) is str else None,
        history_restore_attempted=capture['history_restore_attempted'], history_restored=capture['history_restored'],
        error_count=len(capture['errors']), **saved)
    if generic:
        result['observation'] = _project_operation(capture)
        projected = canonical(result['observation'])
        result['observation_sha256'] = hashlib.sha256(projected).hexdigest()
        result['observation_bytes'] = len(projected)
        need(len(canonical(result)) <= 690000, 'RECEIVED_ANALYSIS_PROJECTION_BYTE_LIMIT')
    return result
