"""Resume one uncertain native analysis from actual NO-SEND observations.

No trading or provider Send lives here. Native recording, current source/market
validation, and the existing cached coordinator path remain authoritative.
"""
from __future__ import annotations
from agent.neurobro_reply import analysis_prompt_bound
from agent.native_analysis_material import attachment_shape
import copy
from datetime import datetime
import hashlib
import json
import math
import re
import time
from zoneinfo import ZoneInfo
from .core import Review,D
from .neuroapi import SETUP_SCHEMA_V4, setup, canonical_output
from .owner_source_protocol import NEW_OPERATION_SECONDS, chart_windows_current

TERMINAL = 'RECEIVED_STALE_NOT_EXECUTED'
REASON = 'ANALYSIS_RECEIVED_MATERIAL_STALE'
UNKNOWN_TERMINAL = 'ANALYSIS_OUTCOME_UNKNOWN_NOEXEC'
UNKNOWN_REASON = 'NEUROBRO_BROWSER_OUTCOME_UNKNOWN'
KIND = 'NATIVE_RECEIVED_ANALYSIS_OBSERVATION_V2'
NATIVE_SOURCE = '30ea13cd51706b1db65620cdfb5f8db6dec1c9b3b8a20c9b7ca1d6c9db07f72e'
SCHEMA = '''CREATE TABLE IF NOT EXISTS analysis_response_recoveries(
 operation TEXT PRIMARY KEY,request_sha256 TEXT NOT NULL,proof_sha256 TEXT NOT NULL,
 proof TEXT NOT NULL,preimage TEXT NOT NULL,phase TEXT NOT NULL,created REAL NOT NULL,
 updated REAL NOT NULL);'''


def wire(value, *, ascii=False):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=ascii, allow_nan=False)


def sha(value): return hashlib.sha256(value.encode()).hexdigest()
def digest(value): return sha(wire(value, ascii=True))
def finite(value): return type(value) in (int,float) and math.isfinite(value)


def need(value, code='ANALYSIS_RESPONSE_RECOVERY_UNVERIFIED'):
    if not value: raise Review(code)


def _row(db, table, key, value):
    row=db.execute('SELECT * FROM '+table+' WHERE '+key+'=?',(value,)).fetchone()
    return dict(row) if row is not None else None


def _snapshot(db,operation,cycle):
    return {name:_row(db,name,key,value) for name,key,value in (
        ('api_requests','operation',operation),('robot_jobs','operation',operation),
        ('research_browser_requests','operation',operation),('research_browser_responses','operation',operation),
        ('robot_candidates','id',operation),('robot_cycles','id',cycle),('robot_settings','id',1))}


def _entry(entry):
    need(type(entry) is dict and type(entry.get('value')) is dict)
    value=entry['value']; raw=wire(value,ascii=True)
    need(entry.get('sha256')==sha(raw) and entry.get('bytes')==len(raw.encode()))
    return value


def _tiles(proof,index,names,charts):
    rows=[item for item in proof['file_tiles'] if item.get('row')==index]
    need(len(rows)==1)
    tile=rows[0]
    need(tile.get('prompt_sha256')==sha(proof['rows'][index]['text']))
    witnesses=[group for group in tile['file_tile_witnesses'] if group.get('names')==names]
    need(attachment_shape(names) and len(witnesses)==1 and len(witnesses[0]['witness'])==len(names))
    need(all(w.get('name')==name and w.get('ready') is True and w.get('matches')==1
        for w,name in zip(witnesses[0]['witness'],names)))
    images=tile.get('images'); need(type(images) is list and len(images)==2)
    for name,chart in zip(names[:2],charts):
        matches=[image for image in images if image.get('alt')==name]
        need(len(matches)==1 and matches[0].get('visible') is True)
        decoded=matches[0].get('decoded',{})
        need(decoded.get('complete') is True and type(decoded.get('width')) is int
            and type(decoded.get('height')) is int and decoded['width']>0 and decoded['height']>0)
        need(chart['source']=='BINANCE_USDM_FUTURES_WEBSITE_SCREENSHOT'
            and name.endswith('-'+chart['sha256'][:12]+'.png'))


def _names(names,charts,payload):
    symbol=payload['context']['symbol']
    need(attachment_shape(names)
        and type(charts) is list and len(charts)==2)
    for index,tf in enumerate(('15m','1h')):
        chart=charts[index]
        need(chart['source']=='BINANCE_USDM_FUTURES_WEBSITE_SCREENSHOT'
            and chart['symbol']==symbol and chart['timeframe']==tf
            and names[index]==payload['marker']+'-'+tf+'-'+chart['sha256'][:12]+'.png'
            and re.fullmatch('[a-f0-9]{64}',chart['sha256']))
        if len(names) == 4:
            need(re.fullmatch(re.escape(symbol+'_'+tf+'_200_closed_')+r'[a-f0-9]{8}\.csv',names[index+2]) is not None)


def _material(proof,payload,provider,created):
    """Every posted turn needs its actual matching material, never a preview alone."""
    from .research_provider import validate_chart_evidence
    rows=proof['rows']; receipts=proof['receipt_files']; chain=[]
    for name,entry in receipts.items():
        value=_entry(entry)
        need(value.get('operation')==payload['operation'] and value.get('request_sha256')==payload['request_sha256']
            and value.get('marker')==payload['marker'])
        if name.endswith('.intent.json'):
            chain.append(value)
        else:
            need(name.endswith('.complete.json'))
    chain.sort(key=lambda value:value.get('followup_sequence',1))
    need(len(rows)==2*(len(chain)+1))
    send_checked=created
    if chain:
        initial=chain[0]
        need(initial['initial_context_sha256']==digest(payload['context'])
            and initial['initial_prompt_sha256']==sha(rows[0]['text']))
        charts=initial['initial_chart_evidence'];names=initial['initial_attachment_names']
        _names(names,charts,payload);_tiles(proof,0,names,charts)
    else:
        from agent.native_analysis_material import validate_prepared
        materials=[]
        for entry in proof.get('prepared_materials',[]):
            value=_entry(entry);validate_prepared(value,payload)
            if value['rendered_prompt_sha256']==sha(rows[0]['text']):materials.append(value)
        need(len(materials)==1,'ANALYSIS_INITIAL_MATERIAL_RECEIPT_MISSING')
        value=materials[0]
        need(value['original_request_matches_material'] is True
            and value['context_sha256']==digest(payload['context']))
        charts=value['chart_evidence'];names=value['attachment_names'];checked=value['observed_at'];send_checked=checked
        _names(names,charts,payload);_tiles(proof,0,names,charts)
        validate_chart_evidence(charts,payload['output_schema'],payload['context'],created,checked,provider.chart_max_age)
    previous=None;context_sha=digest(payload['context'])
    for number,intent in enumerate(chain,1):
        index=number*2
        need(intent.get('schema_version')==1 and intent.get('kind')=='NATIVE_200_CHART_FOLLOWUP'
            and intent.get('followup_sequence',1)==number
            and intent.get('previous_followup_intent_sha256')==previous
            and intent['original_payload_sha256']==digest(payload)
            and intent['initial_prompt_sha256']==sha(rows[0]['text'])
            and intent['initial_reply_sha256']==sha(rows[index-1]['text'])
            and intent['followup_prompt_sha256']==sha(rows[index]['text'])
            and intent['conversation_url_sha256']==sha(proof['page_url'])
            and intent['closed_candles_per_timeframe']==200 and intent['closed_candles_total']==400)
        names=intent['followup_attachment_names'];charts=intent['followup_chart_evidence']
        _names(names,charts,payload);_tiles(proof,index,names,charts)
        check=intent['material_send_check'];send_checked=check['send_checked_at']
        need(check['symbol']==payload['context']['symbol'] and check['running_candles_separate'] is True
            and check['closed_candles_per_timeframe']==200 and check['closed_candles_total']==400
            and finite(send_checked) and created<=send_checked<=proof['finished_at']
            and finite(check['data_age_at_send_check_seconds'])
            and 0<=check['data_age_at_send_check_seconds']
            and finite(check.get('data_observed_at'))
            and check['data_age_at_send_check_seconds']==send_checked-check['data_observed_at']
            and all(int(send_checked*1000)//interval==int(check['data_observed_at']*1000)//interval
                for interval in (900000,3600000))
            and chart_windows_current(charts,int(send_checked*1000)))
        validate_chart_evidence(charts,payload['output_schema'],payload['context'],created,send_checked,provider.chart_max_age)
        previous=digest(intent);context_sha=intent['followup_context_sha256']
    # Completion files may only attest their own existing intent and this answer.
    for name,entry in receipts.items():
        if not name.endswith('.complete.json'):continue
        value=_entry(entry)
        bare={k:v for k,v in value.items() if k not in ('intent_sha256','response_id','final_reply_sha256')}
        need(any(digest(intent)==value.get('intent_sha256')==digest(bare) for intent in chain))
    stale=False
    try:
        validate_chart_evidence(charts,payload['output_schema'],payload['context'],created,proof['finished_at'],provider.chart_max_age)
    except Review as error:
        need(str(error)=='NEUROBRO_CHART_EVIDENCE_INVALID')
        # A metadata mismatch must not masquerade as simple age. Re-run the
        # exact validator at the recorded last Send observation above.
        validate_chart_evidence(charts,payload['output_schema'],payload['context'],created,send_checked,provider.chart_max_age)
        times=[datetime.fromisoformat(row['captured_at'].replace('Z','+00:00')).timestamp() for row in charts]
        need(all(proof['finished_at']-instant>provider.chart_max_age for instant in times))
        stale=True
    stale=stale or not chart_windows_current(charts,int(proof['finished_at']*1000))
    return charts,context_sha,stale


def _top50_mini_review(payload):
    # The installed worker and browser have separate layers; use the worker's
    # already installed exact owner prompt, not a browser-only helper.
    from .top50_screening import ADVISORY_CSV_PROMPT, ENTRY_SL_PROMPT, LEGACY_PROMPT, prompt
    symbol = (payload.get('context') or {}).get('symbol')
    return (isinstance(symbol, str) and re.fullmatch(r'[A-Z0-9]{1,24}USDT', symbol)
        and (payload.get('operation') or '').endswith(':analysis-v9:' + symbol)
        and payload.get('prompt') in (prompt(symbol), ADVISORY_CSV_PROMPT.replace('[COIN]', symbol),
                                      ENTRY_SL_PROMPT.replace('[COIN]', symbol),
                                      LEGACY_PROMPT.replace('[COIN]', symbol)))


def _retained_hold_rows(proof, payload):
    """Rebind the sealed analysis after the room regenerates assistant IDs.

    Called only after native room, stable answer, posted tiles, original chart
    evidence and parser verification. No reply or request is ever rewritten.
    """
    rows = proof['rows']
    reviews = proof.get('review_receipts')
    if (type(reviews) is not list or len(reviews) != 1
            or proof.get('room_witness',{}).get('journal_url_matches') is not True
            or proof['room']['day'] != payload['operation'][:10]
            or proof['room']['url'] != proof['page_url']):
        return rows
    entry = reviews[0]
    review = _entry(entry)
    request = review.get('request')
    if type(request) is not dict or request.get('analysis_snapshot') is not True:
        return rows
    ctx = request.get('conversation_context')
    if (type(ctx) is not dict or set(ctx) != {'native_operation', 'native_request_sha256', 'turns'}
            or ctx['native_operation'] != payload['operation']
            or ctx['native_request_sha256'] != payload['request_sha256']):
        return rows
    original = ctx['turns']
    if type(original) is not list or len(original) != len(rows) or original == rows:
        return rows
    prefix = digest({k: payload[k] for k in ('operation','request_sha256')})
    if (entry.get('name') != 'analysis-review-' + prefix + '-' + str(review.get('request_id')) + '.json'
            or digest(original) != review.get('transcript_sha256')):
        return rows
    issued, loaded = set(), set()
    for i, (old, new) in enumerate(zip(original, rows)):
        if type(old) is not dict or set(old) != set(new):
            return rows
        if i % 2:
            if (old.get('complete') is not True or type(old.get('id')) is not str
                    or not re.fullmatch('[A-Za-z0-9_.:-]{1,160}',old['id'])
                    or type(new.get('id')) is not str or not re.fullmatch('[A-Za-z0-9_.:-]{1,160}',new['id'])
                    or wire(dict(old, id=new['id'])) != wire(new)):
                return rows
            issued.add(old['id'])
            loaded.add(new['id'])
        elif wire(old) != wire(new):
            return rows
    if len(issued) != len(rows)//2 or len(loaded) != len(issued):
        return rows
    return original


def _approval(proof,payload,context_sha,output,*,require_mini=False,sealed_final=False):
    """Keep any real current Mini decision, or prove a final author HOLD."""
    review_top50 = not sealed_final and _top50_mini_review(payload)
    if output['side']=='HOLD' and (review_top50 or sealed_final and _top50_mini_review(payload)):
        # Recompute all current review bindings below on the original Mini
        # transcript. This route has no authority for LONG or SHORT.
        source = _retained_hold_rows(proof,payload)
        if source is not proof['rows']:
            proof = dict(proof,rows=source)
            review_top50 = True
    result_fields={'schema_version','ok','request_id','conversation_id','phase','reply_sha256',
        'authority','trading_authority','decision','needs_followup','reason'}
    final=proof['rows'][-1];reply_sha=sha(final['text'])
    transcript_sha=digest(proof['rows'])
    expected_id=digest(dict(operation=payload['operation'],request_sha256=payload['request_sha256'],
        reply_sha256=reply_sha,phase='ANALYSIS',transcript_sha256=transcript_sha))
    identity=dict(operation=payload['operation'],request_sha256=payload['request_sha256'],
        payload_sha256=digest(payload),context_sha256=context_sha,phase='ANALYSIS',
        conversation_id='neurobro:'+proof['room']['day']+':'+proof['room']['room_id'],
        transcript_sha256=transcript_sha,request_id=expected_id,reply_sha256=reply_sha)
    for entry in proof.get('review_receipts',[]):
        value=_entry(entry)
        # Identical authored text can occur in several actual dialogue turns.
        # A valid historical review of another transcript/context is not the
        # current Mini approval; it must neither approve nor poison this turn.
        if any(value.get(key)!=expected for key,expected in identity.items()):continue
        result=value.get('response'); need(type(result) is dict and set(result)==result_fields)
        request=value.get('request');request_id=value['request_id']
        need(type(request) is dict and request.get('request_id')==request_id
            and request.get('phase')=='ANALYSIS' and request.get('conversation_id')==value['conversation_id']
            and request.get('reply')==final['text'] and request.get('reply_sha256')==reply_sha
            and type(request.get('market_context')) is dict
            and request['market_context'].get('symbol')==payload['context']['symbol'])
        need(value.get('kind')=='NATIVE_ANALYSIS_MINI_REVIEW_V1' and value.get('schema_version')==1
            and value['operation']==payload['operation'] and value['request_sha256']==payload['request_sha256']
            and value['payload_sha256']==digest(payload) and value['context_sha256']==context_sha
            and value['phase']=='ANALYSIS' and value['conversation_id']=='neurobro:'+proof['room']['day']+':'+proof['room']['room_id']
            and value['transcript_sha256']==digest(proof['rows'])
            and request_id==digest(dict(operation=payload['operation'],request_sha256=payload['request_sha256'],
                reply_sha256=reply_sha,phase='ANALYSIS',transcript_sha256=value['transcript_sha256']))
            and finite(value['observed_at']) and value['observed_at']<=proof['finished_at'])
        need(type(result['schema_version']) is int and result['schema_version']==1 and result['ok'] is True and result['request_id']==request_id
            and result['conversation_id']==value['conversation_id'] and result['phase']=='ANALYSIS'
            and result['reply_sha256']==reply_sha and result['authority']=='DIALOGUE_CONTROL_ONLY'
            and result['trading_authority'] is False and type(result['needs_followup']) is bool
            and result['reason']=='DIALOGUE_DECISION'
            and type(result['decision']) is dict and set(result['decision'])=={'action','symbols','question'}
            and result['decision']['action'] in ('HOLD','COMPLETE','CLARIFY')
            and type(result['decision']['question']) is str and len(result['decision']['question'])<=1600
            and result['decision']['symbols'] in ([],[payload['context']['symbol']]))
        action=result['decision']['action'];question=result['decision']['question']
        need(result['needs_followup'] is (action=='CLARIFY')
            and (bool(question.strip()) if action=='CLARIFY' else question==''))
        if action=='CLARIFY':
            if review_top50:
                from agent.neurobro_reply import (confirmed_readable_market_hold, advisory_analysis,
                    author_market_hold, generic_attachment_question)
                from agent.ranked_market_hold import answered_limit_hold
                symbol=payload['context']['symbol']
                return (output['side']=='HOLD' and (
                    advisory_analysis(payload) and author_market_hold(final['text'],symbol,readable_hold_caveats=True)
                    or generic_attachment_question(question) and confirmed_readable_market_hold(final['text'],symbol)
                    or answered_limit_hold(proof['rows'],symbol,question)))
            # Mirror the existing native hook's clear_market_hold policy. The
            # actual Mini CLARIFY action/question remain immutable; a present
            # unconditional author HOLD needs no speculative sizing discussion.
            from agent.neurobro_reply import coin_block
            return (output['side']=='HOLD' and not re.search(
                r'\b(?:jika|apabila|bersyarat|alternatif|skenario)\b',
                coin_block(final['text'],payload['context']['symbol']),re.I))
        if review_top50 and output['side']=='HOLD' and action=='COMPLETE':
            from agent.neurobro_reply import confirmed_readable_market_hold
            return confirmed_readable_market_hold(final['text'],payload['context']['symbol'])
        need(action==('HOLD' if output['side']=='HOLD' else 'COMPLETE'),
            'NEUROBRO_DECISION_CONFLICT')
        return True
    # The browser can finish a positively authored HOLD without asking Mini.
    # Mirror that no-entry decision after verifying the same material and room.
    # A retained current Mini decision above still owns its existing checks.
    from agent.neurobro_reply import _public_json_tail,author_market_hold
    return (not review_top50 and not require_mini and output['side']=='HOLD' and _public_json_tail(final['text'],'ANALYSIS') is not None
        and author_market_hold(final['text'],payload['context']['symbol']))


def validate_observation(provider,envelope,payload,created,*,now,retained=False,repair=False,
        require_approval=False,require_mini=False,sealed_final=False,expired_lookup=False):
    from agent.neurobro_reply import parse_reviewed_analysis, ReplyIncomplete, analysis_input_unreadable
    need(type(envelope) is dict and envelope.get('kind')==KIND and envelope.get('operation_completed') is False
        and envelope.get('operation')==payload['operation'] and envelope.get('request_sha256')==payload['request_sha256'])
    proof=envelope.get('observation');raw=wire(proof)
    need(envelope.get('observation_sha256')==sha(raw) and envelope.get('observation_bytes')==len(raw.encode())
        and type(envelope.get('capture_name')) is str and type(envelope.get('capture_sha256')) is str
        and re.fullmatch(r'received-analysis-observation-[a-f0-9]{16}-'+envelope['capture_sha256']+r'\.json',envelope['capture_name'])
        and type(envelope.get('capture_bytes')) is int and 0<envelope['capture_bytes']<=8*1024*1024)
    need(type(proof) is dict and proof.get('schema_version')==2 and proof.get('kind')==KIND
        and proof.get('operation')==payload['operation'] and proof.get('request_sha256')==payload['request_sha256']
        and proof.get('payload_sha256')==digest(payload) and proof.get('native_source_sha256')==NATIVE_SOURCE
        and proof.get('operation_completed') is False
        and all(proof.get(key)==0 for key in ('orders_sent','model_calls','provider_messages','uploads')))
    need(proof.get('status')=='CONNECTED','NEUROBRO_'+str(proof.get('status','UNAVAILABLE')))
    if expired_lookup:
        need(retained and repair and 'expired_sent_lookup' in envelope)
    else:
        need('expired_sent_lookup' not in envelope and proof.get('stage')=='OBSERVED_WITHOUT_COMPLETION'
            and proof.get('errors')==[])
    need(finite(proof.get('observed_at')) and finite(proof.get('finished_at'))
        and created<=proof['observed_at']<=proof['finished_at']<=now
        and (retained or now-proof['finished_at']<=120))
    scope=proof.get('operation_scope',{})
    need(scope.get('verified') is True and scope.get('unmatched_intents')==[]
        and scope.get('reply_complete') is True and proof.get('stable_snapshot_reads')==4,
        'ANALYSIS_REPLY_NOT_COMPLETE')
    room=proof['room'];witness=proof['room_witness'];rows=proof['rows'];cache=proof['rendered_prompt_receipt']
    need(room['day']==payload['operation'][:10] and re.fullmatch('[a-f0-9]{32}',room['room_id'])
        and room['url']==proof['page_url'] and room['url'].startswith('https://app.neurobro.ai/')
        and witness['native_room_matches'] is True and witness['same_loaded_room_verified'] is True
        and witness['initial_analysis_user_rows']==[0] and type(rows) is list and len(rows)>=2
        and len(rows)%2==0 and witness['followup_user_rows']==list(range(2,len(rows),2)))
    need(cache['operation']==payload['operation'] and cache['payload_sha256']==proof['payload_sha256']
        and cache['rendered_sha256']==sha(cache['rendered_prompt'])==sha(rows[0]['text'])
        and analysis_prompt_bound(payload,cache['rendered_prompt']))
    for index,row in enumerate(rows):
        need(row.get('role')==('user' if index%2==0 else 'assistant')
            and type(row.get('text')) is str and row['text'])
        if index%2:
            need(row.get('complete') is True and type(row.get('id')) is str
                and re.fullmatch('[A-Za-z0-9_.:-]{1,160}',row['id']), 'ANALYSIS_REPLY_NOT_COMPLETE')
    from .analysis_continuation import validate_manual_context_receipts,validate_manual_context_candidate
    contexts=validate_manual_context_receipts(provider,proof,payload)
    if proof.get('manual_context_tail')is not None:
        validate_manual_context_candidate(proof['manual_context_tail'],proof,payload)
    for name,entry in proof['receipt_files'].items():
        if not name.endswith('.intent.json'):continue
        intent=entry['value'];sequence=intent.get('followup_sequence',1)
        expected=[item['descriptor']for item in contexts if item['after_owned_pairs']<=sequence]
        need(intent.get('manual_context_receipts',[])==expected)
    charts,context_sha,stale=_material(proof,payload,provider,created)
    need(not expired_lookup or stale)
    reviewed=copy.deepcopy(proof)
    for item in reviewed['file_tiles']:
        index=item['row']
        namesets=[group['names'] for group in item['file_tile_witnesses']
            if attachment_shape(group.get('names')) and len(group.get('witness',[]))==len(group['names'])
            and all(w.get('name')==name and w.get('ready') is True and w.get('matches')==1
                for w,name in zip(group['witness'],group['names']))
            and {image.get('alt') for image in item['images']}==set(group['names'][:2])
            and all(image.get('visible') is True and image.get('decoded',{}).get('complete') is True
                for image in item['images'])]
        unique={tuple(names) for names in namesets}
        if len(unique)==1:reviewed['rows'][index]['attachments']=list(next(iter(unique)))
    # Apply the parser to the ENTIRE current authored response as well as the
    # selected coin. A technical complaint cannot disappear behind its footer.
    technical=analysis_input_unreadable(rows[-1]['text'],
        readable_hold_caveats=_top50_mini_review(payload))
    output=None;reason='NEUROBRO_INPUT_UNREADABLE' if technical else None
    if not technical:
        # The shared browser projection emits JSON numbers. Re-enter the same
        # Decimal boundary as native HTTP before strict setup validation.
        try:output=json.loads(wire(parse_reviewed_analysis(rows,payload)),parse_float=D)
        except ReplyIncomplete as error:reason=str(error)
    if repair:
        # This is permission to continue the SAME conversation, never a market
        # decision. All posted-turn, source, material and identity checks above
        # remain mandatory even when the final answer needs clarification.
        if reason is None:
            setup(output,payload['context']['symbol'],require_declared_rr=False,require_gross_rr=False)
            try:approved=_approval(reviewed,payload,context_sha,output,require_mini=require_mini)
            except Review as error:
                if str(error)!='NEUROBRO_DECISION_CONFLICT':raise
                reason='NEUROBRO_DECISION_CONFLICT'
            else:
                if not approved:reason='ANALYSIS_MINI_APPROVAL_NOT_RETAINED'
        need(reason in {'NEUROBRO_INPUT_UNREADABLE','NEUROBRO_REPLY_INCOMPLETE',
            'NEUROBRO_DECISION_CONFLICT','NEUROBRO_LEVEL_INCOMPLETE','NEUROBRO_LEVEL_AMBIGUOUS',
            'NEUROBRO_SETUP_CONDITIONAL','NEUROBRO_FOREIGN_COIN','NEUROBRO_COIN_UNVERIFIED',
            'ANALYSIS_MINI_APPROVAL_NOT_RETAINED','NEUROBRO_JSON_SUMMARY_INVALID'},'ANALYSIS_CONTINUATION_NOT_REQUIRED')
        return dict(reason=reason,reply_sha256=sha(rows[-1]['text']),
            latest_user_prompt_sha256=sha(rows[-2]['text']),next_followup_sequence=len(rows)//2,
            received_at=proof['finished_at'])
    need(not technical,'NEUROBRO_INPUT_UNREADABLE')
    need(reason is None,reason)
    setup(output,payload['context']['symbol'],require_declared_rr=False,require_gross_rr=False)
    approved=_approval(reviewed,payload,context_sha,output,require_mini=require_mini,
        sealed_final=sealed_final and retained and output['side']=='HOLD')
    need(approved or stale and not (require_approval or require_mini or _top50_mini_review(payload)),
        'ANALYSIS_MINI_APPROVAL_NOT_RETAINED')
    result={key:payload[key] for key in ('operation','marker','request_sha256')}
    result.update(output=output,assistant_text=rows[-1]['text'],chart_evidence=charts,
        response_id='dom-'+sha(room['url']+'\n'+payload['marker']+'\n'+rows[-1]['text']))
    return result,proof['finished_at'],stale


def recover_received_analysis(provider,envelope,*,now=None,permitted=lambda:True):
    """Capture immutable preimages, run the native recorder, then CAS one job.

    A crash after native receipt insert reuses only the same sealed observation.
    A fresh accepted reply is queued for the NORMAL cached coordinator pipeline;
    this function never computes sizing, creates an intent, or invokes a gateway.
    """
    from .research_provider import request_body, BROWSER_PROVIDER, BROWSER_CONTRACT
    db=provider.db;current=time.time() if now is None else now
    need(not db.in_transaction and finite(current) and current>0 and permitted() is True)
    operation=envelope.get('operation')
    need(type(operation) is str)
    match=re.fullmatch(r'(\d{4}-\d{2}-\d{2}):robot-v9:(0|[1-9]\d{0,11}):analysis-v9:([A-Z0-9]{1,18}USDT)',operation)
    need(match is not None)
    cycle_id=operation.rsplit(':analysis-v9:',1)[0];symbol=match[3]
    before=_snapshot(db,operation,cycle_id)
    api,job,request,receipt,candidate,cycle,settings=(before[key] for key in (
        'api_requests','robot_jobs','research_browser_requests','research_browser_responses',
        'robot_candidates','robot_cycles','robot_settings'))
    need(all(item is not None for item in (api,job,request,cycle,settings)) and settings['enabled']==1
        and api['attempts']==1 and api['idempotency'] is None
        and job['cycle']==cycle_id and job['kind']=='ANALYSIS' and job['symbol']==symbol
        and cycle['day']==match[1] and cycle['entry_epoch']==int(match[2])
        and cycle['state'] in ('ACTIVE','NEEDS_REVIEW'))
    body=json.loads(request['request_body'])
    rebuilt,serialized,request_hash=request_body(operation,body['prompt'],body['output_schema'],body['context'])
    need(body==rebuilt and serialized==request['request_body'] and body['output_schema']==SETUP_SCHEMA_V4
        and request['request_sha256']==api['body_hash']==request_hash
        and request['provider']==BROWSER_PROVIDER and request['contract_version']==BROWSER_CONTRACT
        and request['marker']==body['marker'] and body['context']['symbol']==symbol)
    payload={**body,'request_sha256':request_hash}
    need(not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=? LIMIT 1',(operation,)).fetchone())
    db.execute(SCHEMA)
    journal=_row(db,'analysis_response_recoveries','operation',operation)
    if journal:
        need(journal['request_sha256']==request_hash and journal['proof_sha256']==sha(journal['proof']))
        if journal['phase'] in ('RESUME_CACHED','CONSUMED','NOEXEC'):
            return journal['phase']
        need(journal['phase']=='PREPARED')
        envelope=json.loads(journal['proof']);before=json.loads(journal['preimage'])
        api,job,request,old_receipt,candidate,cycle,settings=(before[key] for key in (
            'api_requests','robot_jobs','research_browser_requests','research_browser_responses',
            'robot_candidates','robot_cycles','robot_settings'))
        # Re-reading the sealed capture is for crash recovery, not a new UI
        # completion. Keep its actual receive clock; apply today's freshness.
        validate_now=max(envelope['observation']['finished_at'],current)
    else:validate_now=current
    result,received,stale=validate_observation(provider,envelope,payload,api['created'],now=validate_now,retained=bool(journal))
    # A receipt can also become stale during a crash or between scheduler ticks.
    captured=[datetime.fromisoformat(row['captured_at'].replace('Z','+00:00')).timestamp()
        for row in result['chart_evidence']]
    stale=stale or not chart_windows_current(result['chart_evidence'],int(current*1000))
    stale=stale or datetime.fromtimestamp(current,ZoneInfo('Asia/Jakarta')).date().isoformat()!=match[1]
    data=json.loads(cycle['data']);need(type(data.get('queue')) is list and type(data.get('seen')) is list)
    need(job['state'] in ('PENDING','NEEDS_REVIEW') and api['state'] in ('PENDING','NEEDS_REVIEW')
        and api['output'] is None)
    if candidate is None:
        need(job['state']=='PENDING' and data['queue'] and data['queue'][0]==symbol)
    else:
        need(candidate['cycle']==cycle_id and candidate['symbol']==symbol and candidate['status']=='REJECTED'
            and candidate['plan'] is None and symbol not in data['queue'] and symbol in data['seen'])
    if not journal:
        # Full original error, response, queue, and settings are immutable before
        # the native recorder's FIRST write, including failures after Send.
        raw=wire(envelope);preimage=wire(before)
        db.execute('INSERT INTO analysis_response_recoveries VALUES(?,?,?,?,?,?,?,?)',
            (operation,request_hash,sha(raw),raw,preimage,'PREPARED',current,current))
    need(permitted() is True,'RESEARCH_PAUSED')
    native_api=_row(db,'api_requests','operation',operation)
    # Recover a crash after native COMPLETE, using only its identical response.
    if native_api['state']=='COMPLETE':
        need(native_api['output']==canonical_output(result['output'],body['output_schema'])
            and native_api['body_hash']==request_hash)
        native_receipt=_row(db,'research_browser_responses','operation',operation)
        need(native_receipt is not None and native_receipt['assistant_sha256']==sha(result['assistant_text'])
            and native_receipt['response_id']==result['response_id'])
    else:
        try:
            provider._record_browser_response(operation,body,request_hash,result,body['output_schema'],
                lambda value:setup(value,symbol,require_declared_rr=False,require_gross_rr=False),
                body['context'],received_at=received,recovery=True)
        except Review as error:
            # Only a proved age failure is a terminal non-executable reply.
            need(stale and str(error)=='NEUROBRO_CHART_EVIDENCE_INVALID')
    db.execute('BEGIN IMMEDIATE')
    try:
        need(permitted() is True,'RESEARCH_PAUSED')
        for table,key in (('robot_jobs','operation'),('research_browser_requests','operation'),
                ('robot_candidates','id'),('robot_cycles','id')):
            value=cycle_id if table=='robot_cycles' else operation
            need(_row(db,table,key,value)==before[table])
        need(_row(db,'robot_settings','id',1)['enabled']==1
            and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(operation,)).fetchone())
        native_api=_row(db,'api_requests','operation',operation)
        need(native_api['body_hash']==request_hash and native_api['attempts']==1)
        if stale:
            db.execute("UPDATE api_requests SET state=?,output=NULL,failure_code=? WHERE operation=? AND state IN ('PENDING','NEEDS_REVIEW','COMPLETE')",(TERMINAL,REASON,operation))
            db.execute('UPDATE robot_jobs SET state=? WHERE operation=?',(TERMINAL,operation))
            if candidate is None:
                db.execute('INSERT INTO robot_candidates VALUES(?,?,?,?,?,?)',(operation,cycle_id,symbol,'REJECTED',None,REASON))
                data['queue'].pop(0)
                if symbol not in data['seen']:data['seen'].append(symbol)
            else:
                db.execute('UPDATE robot_candidates SET failure_code=? WHERE id=? AND status=\'REJECTED\' AND plan IS NULL',(REASON,operation))
            phase='NOEXEC'
        else:
            need(native_api['state']=='COMPLETE')
            db.execute("UPDATE robot_jobs SET state='PENDING' WHERE operation=?",(operation,))
            if candidate is not None:
                data['queue'].insert(0,symbol);data['seen'].remove(symbol)
            phase='RESUME_CACHED'
        db.execute("UPDATE robot_cycles SET state='ACTIVE',data=? WHERE id=?",(json.dumps(data),cycle_id))
        db.execute('UPDATE analysis_response_recoveries SET phase=?,updated=? WHERE operation=? AND phase=\'PREPARED\'',(phase,current,operation))
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK');raise
    return phase


def _expired_analysis_observation(envelope,payload,created,now):
    proof=envelope['observation'];raw=wire(proof);operation=payload['operation']
    request_hash=payload['request_sha256'];key=digest(dict(operation=operation,request_sha256=request_hash))[:16]
    capture_hash=envelope['capture_sha256']
    need(type(capture_hash) is str and re.fullmatch('[a-f0-9]{64}',capture_hash)
        and envelope['capture_name']==f'received-analysis-observation-{key}-{capture_hash}.json'
        and type(envelope['capture_bytes']) is int and 0<envelope['capture_bytes']<=8*1024*1024
        and envelope['observation_sha256']==sha(raw) and envelope['observation_bytes']==len(raw.encode()))
    for item in (envelope,proof):
        need(item['kind']==KIND and item['operation']==operation and item['request_sha256']==request_hash
            and item['operation_completed'] is False)
    observed=proof['observed_at'];finished=proof['finished_at']
    need(all(finite(value) for value in (created,observed,finished,now))
        and 0<created<=observed-NEW_OPERATION_SECONDS-45
        and observed<=finished<=now<=finished+120 and finished-observed<=45)
    need(proof['schema_version']==2 and proof['native_source_sha256']==NATIVE_SOURCE
        and proof['payload_sha256']==digest(payload)
        and proof['stage']=='OBSERVED_WITHOUT_COMPLETION' and proof['errors']==[]
        and proof['status']=='CONNECTED' and proof['session_observation']['reason']=='CONNECTED'
        and proof['room_initial_state']=='SENT' and proof['stable_snapshot_reads']==4
        and all(type(proof[key]) is int and proof[key]==0
            for key in ('orders_sent','model_calls','provider_messages','uploads')))
    return proof


def _unbound_initial_absence(envelope,proof,payload,created,now):
    """An exhausted native search can fence expiry, never prove non-delivery."""
    from agent.native_analysis_material import CHART_KIND,prefix,validate_prepared
    from .research_provider import validate_chart_evidence
    search=proof['analysis_history_absence']
    started=search['started_at'];finished=search['finished_at'];count=search['choices_count']
    room=proof['room'];cache=proof['rendered_prompt_receipt'];rendered=cache['rendered_prompt']
    ended=_analysis_posted_timeout(proof['analysis_ended_return'],payload,created,proof['observed_at'])
    need(proof['kind']==KIND and proof['history_restore_attempted'] is True and proof['history_restored'] is False
        and proof.get('analysis_posted_terminal') is None and not proof.get('room_recovery')
        and proof['room_witness']==dict(native_room_matches=False,journal_url_matches=True,
            initial_analysis_user_rows=[],followup_user_rows=[],same_loaded_room_verified=False)
        and proof['operation_scope']==dict(verified=False,initial_user=None,latest_user=None,
            user_rows=[],reply_row=None,unmatched_intents=[],reason='INITIAL_PROMPT_NOT_UNIQUE')
        and proof['rows']==[] and proof['row_offset'] is None and proof['file_tiles']==[]
        and type(envelope['row_count']) is int and envelope['row_count']>=2
        and envelope['last_loaded_row_role']=='assistant' and envelope['last_loaded_reply_complete'] is True
        and proof['receipt_files']=={} and proof['review_receipts']==[]
        and not any(proof.get(k) for k in ('manual_context_receipts','manual_context_tail',
            'continuation_not_sent','continuation_not_sent_error'))
        and len(proof['prepared_materials'])==1)
    need(_top50_mini_review(payload) and room['day']==payload['operation'][:10]
        and room['day']==datetime.fromtimestamp(created,ZoneInfo('Asia/Jakarta')).date().isoformat()
        and room['anchors']==[] and re.fullmatch('[a-f0-9]{32}',room['room_id'])
        and room['url']==proof['page_url'] and room['url'].startswith('https://app.neurobro.ai/')
        and room['marker']==payload['marker'] and room['first_prompt_sha256']==sha(rendered.replace('\r\n','\n').strip())
        and cache['operation']==payload['operation'] and cache['payload_sha256']==digest(payload)
        and cache['rendered_sha256']==sha(rendered) and analysis_prompt_bound(payload,rendered)
        and len(re.findall(r'Waktu data: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} UTC\.',rendered))==1)
    need(set(search)=={'kind','started_at','finished_at','choices_sha256','choices_count',
            'selected_count','stable_count','target_matches','marker_mentions','stamp_mentions',
            'actor_owned','sidebar_unchanged','observations_sha256'}
        and search['kind']=='NATIVE_INITIAL_ANALYSIS_EXHAUSTED_V1'
        and search['actor_owned'] is True and search['sidebar_unchanged'] is True
        and all(type(search[k]) is int and search[k]==count for k in ('choices_count','selected_count','stable_count'))
        and 0<count<=512 and all(type(search[k]) is int and search[k]==0
            for k in ('target_matches','marker_mentions','stamp_mentions'))
        and all(re.fullmatch('[a-f0-9]{64}',search[k]) for k in ('choices_sha256','observations_sha256'))
        and finite(started) and finite(finished)
        and max(created+NEW_OPERATION_SECONDS,ended)+45<=started<finished<=now<=finished+120
        and proof['observed_at']<=finished<=proof['finished_at'] and now-started<=3600)
    entry=proof['prepared_materials'][0];material=_entry(entry)
    validate_prepared(material,payload)
    need(entry['name']==prefix(payload)+entry['sha256']+'.json'
        and material['kind']==CHART_KIND and material['original_request_matches_material'] is True
        and material['rendered_prompt_sha256']==cache['rendered_sha256']
        and finite(room['updated_at']) and created<=material['observed_at']<=room['updated_at']<=ended)
    charts=material['chart_evidence']
    _names(material['attachment_names'],charts,payload)
    validate_chart_evidence(charts,payload['output_schema'],payload['context'],created,material['observed_at'],300)
    need(not chart_windows_current(charts,int(finished*1000)))


def _analysis_absence(envelope,payload,created,now):
    """Validate an owned history observation without claiming non-delivery."""
    from agent.native_analysis_material import validate_prepared
    proof=_expired_analysis_observation(envelope,payload,created,now)
    if (proof.get('analysis_history_absence') or {}).get('kind')=='NATIVE_INITIAL_ANALYSIS_EXHAUSTED_V1':
        return _unbound_initial_absence(envelope,proof,payload,created,now)
    operation=payload['operation'];observed=proof['observed_at']
    need(proof['history_restore_attempted'] is True and proof['history_restored'] is True
        and proof.get('analysis_posted_terminal') is None)
    absence=proof['analysis_history_absence'];room=proof['room'];cache=proof['rendered_prompt_receipt']
    witness=proof['room_witness'];scope=proof['operation_scope']
    need(type(absence) is dict and set(absence)=={'rows_count','rows_sha256','marker_mentions'}
        and type(absence['rows_count']) is int and absence['rows_count']>=2
        and absence['rows_count']==envelope['row_count']
        and type(absence['rows_sha256']) is str and re.fullmatch('[a-f0-9]{64}',absence['rows_sha256'])
        and type(absence['marker_mentions']) is int and absence['marker_mentions']==0
        and envelope['last_loaded_row_role']=='assistant' and envelope['last_loaded_reply_complete'] is True
        and witness['native_room_matches'] is True and witness['journal_url_matches'] is True
        and witness['same_loaded_room_verified'] is False and witness['initial_analysis_user_rows']==[]
        and scope['reason']=='INITIAL_PROMPT_NOT_UNIQUE' and scope['verified'] is False
        and scope['unmatched_intents']==[]
        and all(scope[field] is None for field in ('initial_user','latest_user','reply_row')))
    need(room['day']==operation[:10] and re.fullmatch('[a-f0-9]{32}',room['room_id'])
        and room['url']==proof['page_url'] and room['url'].startswith('https://app.neurobro.ai/')
        and type(room['anchors']) is list and room['anchors']
        and cache['operation']==operation and cache['payload_sha256']==digest(payload)
        and cache['rendered_sha256']==sha(cache['rendered_prompt'])
        and analysis_prompt_bound(payload,cache['rendered_prompt'])
        and proof['rows']==[] and proof['file_tiles']==[] and proof['receipt_files']=={}
        and proof['review_receipts']==[] and not proof.get('manual_context_receipts')
        and not proof.get('continuation_not_sent') and not proof.get('continuation_not_sent_error')
        and len(proof['prepared_materials'])==1)
    material=_entry(proof['prepared_materials'][0])
    validate_prepared(material,payload)
    need(material['original_request_matches_material'] is True
        and created<=material['observed_at']<=observed
        and material['rendered_prompt_sha256']==cache['rendered_sha256'])


def _analysis_posted_timeout(ended,payload,created,observed):
    from .screening_response_recovery import ENDED_RETURN_KIND,ENDED_RETURN_SOURCES,TOP50_OPEN_ENDED_RETURN_HOOK,OFFICE_LIVE_ENDED_RETURN_HOOK,GROUNDED_ENDED_RETURN_HOOK
    value=_entry(ended)
    need(ended.get('kind')==ENDED_RETURN_KIND
        and ended.get('name')=='native-return-failure-'+payload['request_sha256']+'.json'
        and (ended.get('producer_source_sha256'),ended.get('hook_source_sha256')) in ENDED_RETURN_SOURCES
        and set(value)=={'schema_version','operation','request_sha256','phase','accepted_reply_sha256',
            'followup_intent_sha256','at','clock','deadline','chain'}
        and type(value.get('schema_version')) is int and value['schema_version']==1
        and value.get('operation')==payload['operation']
        and value.get('request_sha256')==payload['request_sha256'] and value.get('phase')=='INITIAL'
        and value.get('accepted_reply_sha256') is None and value.get('followup_intent_sha256')==[]
        and all(finite(value.get(key)) for key in ('at','clock','deadline'))
        and 0<value['deadline']<=value['clock'] and created+NEW_OPERATION_SECONDS<=value['at']<=observed)
    chain=value.get('chain')
    need(type(chain) is list and len(chain)==2 and all(
        type(item) is dict and item.get('class')=='OutcomeUnknown' and item.get('reason') is None
        and item.get('message_sha256')==sha('') and item.get('message_characters')==0
        and type(item.get('frames')) is list and all(type(frame) is dict for frame in item['frames'])
        for item in chain))
    outer,inner=chain
    hook='/app/agent/native_browser_hook.py';dom='/app/browser_runtime/dom.py'
    # The delegated answer deadline can expire just before the DOM polling
    # deadline. Display observations shift these lines. Never mix versions.
    lines={TOP50_OPEN_ENDED_RETURN_HOOK:(1227,1091,340),
           OFFICE_LIVE_ENDED_RETURN_HOOK:(1243,1103,348),
           GROUNDED_ENDED_RETURN_HOOK:(1259,1119,364)}.get(ended['hook_source_sha256'])
    delegated=(lines is not None
        and outer['frames']==[dict(file=hook,function='_ask',line=lines[0]),dict(file=dom,function='ask',line=544)]
        and inner['frames']==[dict(file=dom,function='ask',line=522),
            dict(file=hook,function='delegated_answer',line=lines[1]),dict(file=hook,function='unknown',line=lines[2])])
    native=([(frame.get('file'),frame.get('function')) for frame in outer['frames']]==[(hook,'_ask'),(dom,'ask')]
        and outer['frames'][-1].get('line')==544 and inner['frames']==[dict(file=dom,function='ask',line=537)])
    need(native or delegated)
    return value['at']


def _analysis_posted_terminal(envelope,payload,created,now):
    """Prove delivery and a terminal provider UI without granting a decision."""
    from agent.native_analysis_material import validate_prepared
    from agent.native_analysis_terminal import IDLE_UI, validate_posted_terminal
    proof=_expired_analysis_observation(envelope,payload,created,now)
    room=proof['room'];cache=proof['rendered_prompt_receipt'];scope=proof['operation_scope']
    witness=proof['room_witness'];rows=proof['rows'];offset=proof.get('row_offset')
    need(proof.get('analysis_history_absence') is None and type(offset) is int and offset>=0
        and envelope['row_count']==offset+1 and envelope['last_loaded_row_role']=='user'
        and envelope.get('last_loaded_reply_complete') in (None,False)
        and type(rows) is list and len(rows)==1 and rows[0].get('role')=='user'
        and scope.get('verified') is True and scope.get('reason') is None
        and scope.get('user_rows')==[0] and scope.get('initial_user')==scope.get('latest_user')==0
        and scope.get('reply_row') is None and scope.get('reply_complete') is False and scope.get('unmatched_intents')==[]
        and witness['native_room_matches'] is True and witness['journal_url_matches'] is True
        and witness['same_loaded_room_verified'] is True and witness['initial_analysis_user_rows']==[0]
        and witness['followup_user_rows']==[]
        and room['day']==payload['operation'][:10] and re.fullmatch('[a-f0-9]{32}',room['room_id'])
        and room['url']==proof['page_url'] and room['url'].startswith('https://app.neurobro.ai/')
        and type(room['anchors']) is list and len(room['anchors'])==offset
        and cache['operation']==payload['operation'] and cache['payload_sha256']==digest(payload)
        and cache['rendered_sha256']==sha(cache['rendered_prompt']) and cache['rendered_prompt']==rows[0]['text']
        and analysis_prompt_bound(payload,cache['rendered_prompt'])
        and proof['receipt_files']=={} and proof['review_receipts']==[]
        and not any(proof.get(key) for key in ('manual_context_receipts','manual_context_tail',
            'continuation_not_sent','continuation_not_sent_error'))
        and len(proof['prepared_materials'])==len(proof['file_tiles'])==1
        and proof['file_tiles'][0].get('global_row')==offset)
    ended_at=_analysis_posted_timeout(proof['analysis_ended_return'],payload,created,proof['observed_at'])
    material=_entry(proof['prepared_materials'][0]);validate_prepared(material,payload)
    need(material['original_request_matches_material'] is True
        and created<=material['observed_at']<=ended_at
        and material['rendered_prompt_sha256']==cache['rendered_sha256'])
    names=material['attachment_names'];charts=material['chart_evidence']
    _names(names,charts,payload);_tiles(proof,0,names,charts)
    terminal=validate_posted_terminal(proof,payload)['terminal_ui']
    if terminal['kind']==IDLE_UI:
        need(ended_at<=terminal['readback_at'])


def _unknown_analysis_retirement(envelope,payload,created,now,preimage):
    fields=dict(delivery_outcome='UNKNOWN',canonical_result=False,preimage_sha256=sha(preimage))
    if envelope['observation'].get('analysis_posted_terminal') is None:
        _analysis_absence(envelope,payload,created,now)
    else:
        _analysis_posted_terminal(envelope,payload,created,now)
        fields.update(delivery_outcome='POSTED',reply_outcome='UNKNOWN')
    return fields


def _unknown_analysis_request(before,operation,*,db,pending=True):
    from .research_provider import request_body,BROWSER_PROVIDER,BROWSER_CONTRACT
    api,job,request,candidate,cycle=(before[key] for key in
        ('api_requests','robot_jobs','research_browser_requests','robot_candidates','robot_cycles'))
    need(all(item is not None for item in (api,job,request,candidate,cycle))
        and api['state']==job['state']==cycle['state']=='NEEDS_REVIEW'
        and api['attempts']==1 and api['output'] is None and api['idempotency'] is None
        and api['failure_code']==candidate['failure_code']==UNKNOWN_REASON
        and before['research_browser_responses'] is None and before['robot_settings']['enabled']==1
        and job['kind']=='ANALYSIS' and job['cycle']==candidate['cycle']==cycle['id']
        and operation==cycle['id']+':analysis-v9:'+job['symbol']
        and cycle['id']==cycle['day']+':robot-v9:'+str(cycle['entry_epoch'])
        and candidate['id']==operation and candidate['symbol']==job['symbol']
        and candidate['status']=='REJECTED' and candidate['plan'] is None)
    body=json.loads(request['request_body'])
    rebuilt,serialized,request_hash=request_body(operation,body['prompt'],body['output_schema'],body['context'])
    need(body==rebuilt and serialized==request['request_body'] and body['output_schema']==SETUP_SCHEMA_V4
        and body['context']['symbol']==job['symbol'] and request['marker']==body['marker']
        and request['request_sha256']==api['body_hash']==request_hash
        and request['provider']==BROWSER_PROVIDER and request['contract_version']==BROWSER_CONTRACT)
    data=json.loads(cycle['data']);symbol=job['symbol']
    need(type(data['queue']) is list and symbol not in data['queue']
        and type(data['seen']) is list and data['seen'].count(symbol)==1)
    if 'top50_rank' in data or _top50_mini_review(body):
        # Ranked selections never populate the legacy screening batch.
        # Recheck the daily anchor even when it lives in another fill epoch.
        from .analysis_technical_settlement import _rank
        binding,_,_=_rank(db,cycle,operation,pending=pending,outcome='UNKNOWN_NOEXEC')
        need(_top50_mini_review(body) and data.get('top50_rank')==binding and not data['queue'])
    else:
        need(type(data['round_symbols']) is list and symbol in data['round_symbols'])
    return {**body,'request_sha256':request_hash}


def _retire_unknown_analysis(provider,envelope,*,now=None,permitted=lambda:True,expired_review=False):
    """Fence expired research atomically. The authored decision stays unknown."""
    from .analysis_continuation import active_grant
    db=provider.db;current=time.time() if now is None else now
    operation=envelope['operation'];cycle_id=operation.rsplit(':analysis-v9:',1)[0]
    need(not db.in_transaction and permitted() is True,'RESEARCH_PAUSED')
    before=_snapshot(db,operation,cycle_id);payload=_unknown_analysis_request(before,operation,db=db)
    api=before['api_requests'];cycle=before['robot_cycles']
    preimage=wire(before)
    if expired_review:
        from .analysis_initial_expiry import PHASE, _verify, settled_outcome
        document=_verify(provider,before,envelope,current)
        phase=PHASE
    else:
        retirement=_unknown_analysis_retirement(envelope,payload,api['created'],current,preimage)
        document={**envelope,'retirement':retirement}
        phase='UNKNOWN_NOEXEC'
    today=datetime.fromtimestamp(current,ZoneInfo('Asia/Jakarta')).date().isoformat()
    need(cycle['day']<=today)
    db.execute(SCHEMA)
    db.execute('BEGIN IMMEDIATE')
    try:
        need(permitted() is True and _snapshot(db,operation,cycle_id)==before,'RESEARCH_PAUSED')
        need(_unknown_analysis_request(before,operation,db=db)==payload)
        need(_row(db,'analysis_response_recoveries','operation',operation) is None
            and active_grant(db,operation) is None
            and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=? OR id=?',(operation,operation)).fetchone()
            and not db.execute('''SELECT 1 FROM robot_jobs WHERE cycle=? AND rowid>
                (SELECT rowid FROM robot_jobs WHERE operation=?)''',(cycle_id,operation)).fetchone())
        raw=wire(document)
        db.execute('INSERT INTO analysis_response_recoveries VALUES(?,?,?,?,?,?,?,?)',
            (operation,payload['request_sha256'],sha(raw),raw,preimage,phase,current,current))
        db.execute('UPDATE api_requests SET state=? WHERE operation=?',(UNKNOWN_TERMINAL,operation))
        db.execute("UPDATE robot_jobs SET state='REQUEST_REJECTED' WHERE operation=?",(operation,))
        db.execute('UPDATE robot_candidates SET failure_code=? WHERE id=?',(UNKNOWN_TERMINAL,operation))
        db.execute('UPDATE robot_cycles SET state=? WHERE id=?',
            ('ACTIVE' if cycle['day']==today else 'COMPLETE',cycle_id))
        if expired_review:
            settled_outcome(provider,document['binding'],_row(db,'analysis_response_recoveries','operation',operation))
        need(permitted() is True,'RESEARCH_PAUSED')
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK');raise


def _unknown_analysis_replaced(db,row):
    operation=row['id'];before=_snapshot(db,operation,row['cycle'])
    journal=_row(db,'analysis_response_recoveries','operation',operation)
    need(journal is not None and journal['phase']=='UNKNOWN_NOEXEC'
        and journal['proof_sha256']==sha(journal['proof']) and journal['created']==journal['updated'])
    old=json.loads(journal['preimage']);payload=_unknown_analysis_request(old,operation,db=db,pending=False)
    proof=json.loads(journal['proof'])
    need(not db.execute('SELECT 1 FROM order_intents WHERE id=?',(operation,)).fetchone()
        and journal['request_sha256']==payload['request_sha256'] and proof['retirement']==_unknown_analysis_retirement(
        proof,payload,old['api_requests']['created'],journal['created'],journal['preimage']))
    return (before['api_requests']==dict(old['api_requests'],state=UNKNOWN_TERMINAL)
        and before['robot_jobs']==dict(old['robot_jobs'],state='REQUEST_REJECTED')
        and before['robot_candidates']==row==dict(old['robot_candidates'],failure_code=UNKNOWN_TERMINAL)
        and before['research_browser_requests']==old['research_browser_requests']
        and before['research_browser_responses'] is None)


def record_analysis_candidate(db,values):
    """Normal insert, or one receipt-bound replacement of its failed skeleton."""
    operation=values[0];old=_row(db,'robot_candidates','id',operation)
    if old is None:
        db.execute('INSERT INTO robot_candidates VALUES(?,?,?,?,?,?)',values)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='analysis_response_recoveries'").fetchone():
            db.execute("UPDATE analysis_response_recoveries SET phase='CONSUMED',updated=? WHERE operation=? AND phase='RESUME_CACHED'",(time.time(),operation))
        return
    need(db.in_transaction)
    try:journal=_row(db,'analysis_response_recoveries','operation',operation)
    except Exception:journal=None
    need(journal is not None and journal['phase']=='RESUME_CACHED'
        and journal['proof_sha256']==sha(journal['proof']))
    before=json.loads(journal['preimage'])
    need(before['robot_candidates']==old and old['status']=='REJECTED' and old['plan'] is None
        and values[1:3]==(old['cycle'],old['symbol'])
        and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(operation,)).fetchone())
    need(db.execute('UPDATE robot_candidates SET status=?,plan=?,failure_code=? WHERE id=? AND status=? AND plan IS NULL',
        (values[3],values[4],values[5],operation,old['status'])).rowcount==1)
    need(db.execute("UPDATE analysis_response_recoveries SET phase='CONSUMED',updated=? WHERE operation=? AND phase='RESUME_CACHED'",(time.time(),operation)).rowcount==1)


def _consumed_stale_nonexecuted(db,row,api,job,receipt,request):
    """A fresh recovered decision expired before use, without an order claim.

    Preserve COMPLETE and the authored output. The sealed original
    observation, its actual approval, and the terminal consumption timestamp
    prove nonexecution; the STALE label alone never releases research capacity.
    """
    try:
        from .research_provider import source_evidence,BROWSER_SOURCE,request_body
        from types import SimpleNamespace
        if (row['failure_code']!='STALE_MARKET_CONTEXT'
                or api['failure_code']!='STALE_MARKET_CONTEXT'
                or api['state']!='COMPLETE' or job['state']!='COMPLETE'
                or api['attempts']!=1 or api['idempotency'] is not None
                or not isinstance(api['output'],str) or not api['output']
                or api['body_hash']!=request['request_sha256']
                or job['cycle']!=row['cycle'] or job['symbol']!=row['symbol']
                or job['kind']!='ANALYSIS'):
            return False
        journal=_row(db,'analysis_response_recoveries','operation',row['id'])
        if (not journal or journal['phase']!='CONSUMED'
                or journal['request_sha256']!=api['body_hash']
                or journal['proof_sha256']!=sha(journal['proof'])
                or not finite(journal['created']) or not finite(journal['updated'])
                or not 0<api['created']<=journal['created']<=journal['updated']<=time.time()+5):
            return False
        body=json.loads(request['request_body'])
        rebuilt,serialized,request_hash=request_body(row['id'],body['prompt'],body['output_schema'],body['context'])
        if (body!=rebuilt or serialized!=request['request_body']
                or request_hash!=api['body_hash'] or body['output_schema']!=SETUP_SCHEMA_V4
                or body['context']['symbol']!=row['symbol']):
            return False
        source=source_evidence(db,row['id'])
        if (source.get('source_type')!=BROWSER_SOURCE
                or re.fullmatch('[a-f0-9]{64}',str(source.get('provider_evidence_sha256'))) is None):
            return False
        before=json.loads(journal['preimage'])
        original_api=before['api_requests'];original_job=before['robot_jobs']
        if (before['research_browser_requests']!=request
                or original_api['operation']!=row['id']
                or original_api['state'] not in ('PENDING','NEEDS_REVIEW')
                or original_api['output'] is not None
                or original_api['body_hash']!=api['body_hash']
                or original_api['created']!=api['created']
                or original_api['attempts']!=1 or original_api['idempotency'] is not None
                or any(original_job[key]!=job[key] for key in ('operation','cycle','kind','symbol'))):
            return False
        original_candidate=before.get('robot_candidates')
        if original_candidate is not None and (original_candidate['status']!='REJECTED'
                or original_candidate['plan'] is not None
                or any(original_candidate[key]!=row[key] for key in ('id','cycle','symbol'))):
            return False
        proof=json.loads(journal['proof'])
        result,received,stale=validate_observation(
            SimpleNamespace(db=db,chart_max_age=receipt['chart_max_age']),
            proof,{**body,'request_sha256':request_hash},api['created'],
            now=journal['created'],retained=True)
        side=result['output']['side']
        if (stale or not (side in ('LONG','SHORT') or side=='HOLD' and _top50_mini_review(body))
                or canonical_output(result['output'],body['output_schema'])!=api['output']
                or result['assistant_text']!=receipt['assistant_text']
                or result['response_id']!=receipt['response_id']
                or received!=receipt['received_at']
                or wire(result['chart_evidence'])!=receipt['chart_evidence']):
            return False
        from .owner_source_protocol import _instant
        captured=[_instant(chart['captured_at']) for chart in result['chart_evidence']]
        limit=min(180,receipt['chart_max_age'])
        if ((side=='HOLD' or not any(journal['updated']-stamp>limit for stamp in captured))
                and chart_windows_current(result['chart_evidence'],int(journal['updated']*1000))):
            return False
        cycle=_row(db,'robot_cycles','id',row['cycle'])
        data=json.loads(cycle['data'])
        return row['symbol'] in data['seen'] and row['symbol'] not in data['queue']
    except Exception:
        return False


def received_nonexecuted(db,row):
    """Proof-backed nonexecution may seek a replacement; a label alone cannot."""
    if row['status']!='REJECTED' or row['plan'] is not None:return False
    if db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(row['id'],)).fetchone():return False
    if row['failure_code']==UNKNOWN_TERMINAL:
        try:return _unknown_analysis_replaced(db,dict(row))
        except Exception:return False
    try:
        api=_row(db,'api_requests','operation',row['id']);job=_row(db,'robot_jobs','operation',row['id'])
        receipt=_row(db,'research_browser_responses','operation',row['id']);request=_row(db,'research_browser_requests','operation',row['id'])
    except Exception:return False # API-only fixtures have no native browser journal.
    if all((api,job,receipt,request)) and api['state']=='COMPLETE':
        return _consumed_stale_nonexecuted(db,row,api,job,receipt,request)
    if (not all((api,job,receipt,request)) or api['state']!=TERMINAL or job['state']!=TERMINAL
            or api['output'] is not None or api['attempts']!=1 or api['idempotency'] is not None
            or api['body_hash']!=request['request_sha256'] or job['cycle']!=row['cycle']
            or job['symbol']!=row['symbol'] or job['kind']!='ANALYSIS'):return False
    try:
        from .research_provider import request_body,validate_chart_evidence,response_output_text
        from agent.neurobro_reply import parse_reply_for_payload,_TECHNICAL
        body=json.loads(request['request_body']);rebuilt,serialized,wire_hash=request_body(row['id'],body['prompt'],body['output_schema'],body['context'])
        if body!=rebuilt or serialized!=request['request_body'] or wire_hash!=api['body_hash']:return False
        if receipt['assistant_sha256']!=sha(receipt['assistant_text']):return False
        if _TECHNICAL.search(receipt['assistant_text']):
            # A negated attachment complaint can be part of a readable market
            # HOLD. Require the original sealed proof and Mini approval again.
            from agent.neurobro_reply import author_market_hold
            from types import SimpleNamespace
            journal=_row(db,'analysis_response_recoveries','operation',row['id'])
            if (not _top50_mini_review(body) or not author_market_hold(
                    receipt['assistant_text'],row['symbol'],readable_hold_caveats=True)
                    or not journal or journal['phase']!='NOEXEC' or journal['request_sha256']!=api['body_hash']
                    or journal['proof_sha256']!=sha(journal['proof'])):return False
            result,received,_=validate_observation(SimpleNamespace(db=db,chart_max_age=receipt['chart_max_age']),
                json.loads(journal['proof']),{**body,'request_sha256':api['body_hash']},api['created'],
                now=journal['updated'],retained=True,require_mini=True)
            if (result['output']['side']!='HOLD' or received!=receipt['received_at']
                    or result['assistant_text']!=receipt['assistant_text'] or result['response_id']!=receipt['response_id']
                    or result['chart_evidence']!=json.loads(receipt['chart_evidence'])):return False
        output=json.loads(wire(parse_reply_for_payload(receipt['assistant_text'],body)),parse_float=D)
        setup(output,row['symbol'],require_declared_rr=False,require_gross_rr=False)
        if receipt['output_sha256']!=sha(canonical_output(output,body['output_schema'])):return False
        charts=json.loads(receipt['chart_evidence'])
        # Existing historical settlements already hold the native actual reply;
        # verify its recorded stale material and canonical request without
        # rerunning the old incident or changing its original journal.
        try:validate_chart_evidence(charts,body['output_schema'],body['context'],api['created'],receipt['received_at'],receipt['chart_max_age'])
        except Review as error:
            if str(error)!='NEUROBRO_CHART_EVIDENCE_INVALID':return False
            return all(receipt['received_at']-datetime.fromisoformat(chart['captured_at'].replace('Z','+00:00')).timestamp()>receipt['chart_max_age'] for chart in charts)
        # A native COMPLETE may become too old during a process interruption.
        # Only its sealed recovery proof permits this non-executable outcome.
        journal=_row(db,'analysis_response_recoveries','operation',row['id'])
        if not journal or journal['phase']!='NOEXEC' or journal['request_sha256']!=api['body_hash'] or journal['proof_sha256']!=sha(journal['proof']):return False
        from types import SimpleNamespace
        proof=json.loads(journal['proof']);result,received,stale=validate_observation(
            SimpleNamespace(db=db,chart_max_age=receipt['chart_max_age']),proof,
            {**body,'request_sha256':api['body_hash']},api['created'],now=journal['updated'],retained=True)
        if result['assistant_text']!=receipt['assistant_text'] or result['response_id']!=receipt['response_id']:return False
        return (datetime.fromtimestamp(journal['updated'],ZoneInfo('Asia/Jakarta')).date().isoformat()!=row['cycle'][:10]
            or not chart_windows_current(charts,int(journal['updated']*1000))
            or any(journal['updated']-datetime.fromisoformat(chart['captured_at'].replace('Z','+00:00')).timestamp()>receipt['chart_max_age'] for chart in charts))
    except Exception:return False


def _direct_stale_rank(db,binding,candidate,api,cycle):
    """Verify a synchronous browser completion that crossed a candle boundary.

    The native recorder persisted the answer before the coordinator's freshness
    check. Only recovery creates a recovery journal. Prove expiry at receipt,
    never by waiting until an otherwise fresh chart ages on a later tick.
    """
    from .owner_source_protocol import WEBSITE_SOURCE, _instant
    from .research_provider import BROWSER_SOURCE, source_evidence
    operation=binding['operation']
    symbol=binding['symbol']
    job=_row(db,'robot_jobs','operation',operation)
    receipt=_row(db,'research_browser_responses','operation',operation)
    data=json.loads(cycle['data'])
    need(job and receipt and job['kind']=='ANALYSIS' and job['state']=='COMPLETE'
        and job['cycle']==candidate['cycle']==binding['cycle']
        and job['symbol']==candidate['symbol']==symbol
        and candidate['status']=='REJECTED' and candidate['plan'] is None
        and candidate['failure_code']==api['failure_code']=='STALE_MARKET_CONTEXT'
        and type(data.get('seen')) is list and data['seen'].count(symbol)==1)
    # No recovered grant, even a closed one, may fall back to this direct path.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='analysis_continuation_grants'").fetchone():
        need(not db.execute('SELECT 1 FROM analysis_continuation_grants WHERE operation=?',(operation,)).fetchone())
    source=source_evidence(db,operation)
    need(source.get('source_type')==BROWSER_SOURCE
        and re.fullmatch('[a-f0-9]{64}',str(source.get('provider_evidence_sha256'))))
    setup(json.loads(api['output'],parse_float=D),symbol,require_declared_rr=False,require_gross_rr=False)
    charts=json.loads(receipt['chart_evidence'])
    received=receipt['received_at']
    intervals={'1h':3600000,'15m':900000}
    need(finite(received) and finite(api['created']) and 0<api['created']<=received<=time.time()+5
        and len(charts)==2 and {c['timeframe'] for c in charts}==set(intervals))
    expired=False
    for chart in charts:
        captured=_instant(chart['captured_at'])
        interval=intervals[chart['timeframe']]
        need(chart['source']==WEBSITE_SOURCE and chart['symbol']==symbol
            and api['created']-5<=captured<=received)
        expired |= int(captured*1000)//interval < int(received*1000)//interval
    need(expired)
    return 'TECHNICAL_NOEXEC'


def ranked_nonexecution(provider,binding,candidate,api,*,historical=False):
    """Prove a single pending rank, or read back its committed NOEXEC outcome."""
    from .analysis_continuation import _body,active_grant
    from .analysis_technical_settlement import _journal,_no_intent,_rank
    db=provider.db;operation=binding['operation']
    journal=_journal(db,operation)
    need(candidate is not None and _no_intent(db,operation) and active_grant(db,operation) is None
        and _row(db,'robot_candidates','id',operation)==dict(candidate))
    payload,current=_body(provider,operation)
    need(current==dict(api) and _top50_mini_review(payload))
    cycle=_row(db,'robot_cycles','id',binding['cycle'])
    checked,_,cursor=_rank(db,cycle,operation,pending=not historical)
    queue=json.loads(cycle['data'])['queue']
    need(checked==binding and type(queue) is list and binding['symbol'] not in queue)
    if historical:
        need(cursor>=binding['rank'] and api['state']=='COMPLETE')
    else:
        need(not queue)
    if journal is None and api['state']=='COMPLETE':
        return _direct_stale_rank(db,binding,candidate,api,cycle)
    need(journal is not None and journal['proof_sha256']==sha(journal['proof'])
        and journal['request_sha256']==api['body_hash'])
    if api['state']==UNKNOWN_TERMINAL:
        need(received_nonexecuted(db,dict(candidate)))
        return 'UNKNOWN_NOEXEC'
    expected='NOEXEC' if api['state']==TERMINAL else 'CONSUMED'
    reason=REASON if api['state']==TERMINAL else 'STALE_MARKET_CONTEXT'
    need(journal['phase']==expected and candidate['failure_code']==api['failure_code']==reason
        and received_nonexecuted(db,dict(candidate)))
    return 'TECHNICAL_NOEXEC'


def _resumable_cached_analysis(provider,operation,*,now):
    """Prove an already recorded decision without refreshing or sending it."""
    from .research_provider import request_body,source_evidence,BROWSER_SOURCE
    db=provider.db
    need(not db.in_transaction and finite(now) and now>0)
    match=re.fullmatch(r'(\d{4}-\d{2}-\d{2}):robot-v9:(0|[1-9]\d{0,11}):analysis-v9:([A-Z0-9]{1,18}USDT)',operation)
    need(match is not None)
    cycle_id=operation.rsplit(':analysis-v9:',1)[0];symbol=match[3]
    current=_snapshot(db,operation,cycle_id)
    api,job,request,receipt,candidate,cycle,settings=(current[key]for key in(
        'api_requests','robot_jobs','research_browser_requests','research_browser_responses',
        'robot_candidates','robot_cycles','robot_settings'))
    journal=_row(db,'analysis_response_recoveries','operation',operation)
    need(all(row is not None for row in(api,job,request,receipt,cycle,settings,journal))
        and settings['enabled']==1 and api['state']=='COMPLETE' and api['failure_code'] is None
        and job['state']=='PENDING'
        and api['attempts']==1 and api['idempotency'] is None
        and type(api['output']) is str and bool(api['output'])
        and job['cycle']==cycle_id and job['kind']=='ANALYSIS' and job['symbol']==symbol
        and cycle['day']==match[1] and cycle['entry_epoch']==int(match[2])
        and cycle['state'] in('ACTIVE','COMPLETE')
        and journal['phase']=='RESUME_CACHED' and journal['proof_sha256']==sha(journal['proof'])
        and all(finite(value)for value in(api['created'],journal['created'],journal['updated']))
        and 0<api['created']<=journal['created']<=journal['updated']<=now
        and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(operation,)).fetchone())
    body=json.loads(request['request_body'])
    rebuilt,serialized,request_hash=request_body(operation,body['prompt'],body['output_schema'],body['context'])
    need(body==rebuilt and serialized==request['request_body'] and body['output_schema']==SETUP_SCHEMA_V4
        and request['request_sha256']==api['body_hash']==journal['request_sha256']==request_hash
        and body['context']['symbol']==symbol)
    before=json.loads(journal['preimage']);original_api=before['api_requests'];original_job=before['robot_jobs']
    need(before['research_browser_requests']==request and before['robot_candidates']==candidate
        and original_api['operation']==operation and original_api['state'] in('PENDING','NEEDS_REVIEW')
        and original_api['output'] is None and original_api['body_hash']==api['body_hash']
        and original_api['created']==api['created'] and original_api['attempts']==1
        and original_api['idempotency'] is None
        and original_job['state'] in('PENDING','NEEDS_REVIEW')
        and all(original_job[key]==job[key]for key in('operation','cycle','kind','symbol','risk_target'))
        and (candidate is None or candidate['status']=='REJECTED' and candidate['plan'] is None
            and candidate['id']==operation and candidate['cycle']==cycle_id and candidate['symbol']==symbol))
    data=json.loads(cycle['data'])
    need(type(data.get('queue')) is list and data['queue'] and data['queue'][0]==symbol
        and data['queue'].count(symbol)==1 and type(data.get('seen')) is list and symbol not in data['seen'])
    payload={**body,'request_sha256':request_hash};proof=json.loads(journal['proof'])
    result,received,stale=validate_observation(provider,proof,payload,api['created'],
        now=journal['created'],retained=True,sealed_final=True)
    # Compatibility here is only for a no-order result whose native receipt,
    # COMPLETE API response and RESUME_CACHED journal are already persisted.
    need(not stale and canonical_output(result['output'],body['output_schema'])==api['output']
        and result['assistant_text']==receipt['assistant_text']
        and sha(receipt['assistant_text'])==receipt['assistant_sha256']
        and result['response_id']==receipt['response_id'] and received==receipt['received_at']
        and sha(api['output'])==receipt['output_sha256']
        and wire(result['chart_evidence'])==receipt['chart_evidence'])
    source=source_evidence(db,operation)
    need(source.get('source_type')==BROWSER_SOURCE
        and re.fullmatch('[a-f0-9]{64}',str(source.get('provider_evidence_sha256'))))
    aged=(not chart_windows_current(result['chart_evidence'],int(now*1000))
        or datetime.fromtimestamp(now,ZoneInfo('Asia/Jakarta')).date().isoformat()!=match[1])
    return current,journal,result,data,aged


def _consume_cached_analysis(coordinator,operation,today,account):
    """Drain one proven cached reply before its failed skeleton uses budget."""
    provider=coordinator.neuro;db=provider.db;current=time.time()
    before,journal,result,data,aged=_resumable_cached_analysis(provider,operation,now=current)
    job=before['robot_jobs'];cycle=before['robot_cycles'];symbol=job['symbol'];hold=result['output']['side']=='HOLD'
    if not hold and not aged:
        from .account_state import MANUAL_ONLY_SYMBOLS
        from .top50_screening import ranked_operation
        need(symbol not in coordinator.exposed_symbols(account)
             and (ranked_operation(data,operation,symbol) or symbol not in MANUAL_ONLY_SYMBOLS),
            'ROBOT_SYMBOL_EXPOSED')
        # This native cached path retains every Risk Manager/execution guard.
        # Its COMPLETE request is already proved above; it cannot Send again.
        return coordinator.analyze(cycle['id'],data,symbol,account,today)
    need(coordinator.allowed(today),'RESEARCH_PAUSED')
    db.execute('BEGIN IMMEDIATE')
    try:
        need(coordinator.allowed(today) and _snapshot(db,operation,cycle['id'])==before
            and _row(db,'analysis_response_recoveries','operation',operation)==journal
            and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(operation,)).fetchone())
        # HOLD is the original final no-entry decision, not a fresh setup. Its
        # old charts cannot turn it into a new debate or authorize an order.
        # An aged actionable setup remains a proved nonexecution instead.
        state,reason=('HOLD',None)if hold else('REJECTED','STALE_MARKET_CONTEXT')
        if not hold:
            need(db.execute("UPDATE api_requests SET failure_code=? WHERE operation=? AND state='COMPLETE'",
                (reason,operation)).rowcount==1)
        record_analysis_candidate(db,(operation,cycle['id'],symbol,state,None,reason))
        need(db.execute("UPDATE robot_jobs SET state='COMPLETE' WHERE operation=? AND state='PENDING'",
            (operation,)).rowcount==1)
        data['queue'].pop(0)
        if symbol not in data['seen']:data['seen'].append(symbol)
        need(db.execute('UPDATE robot_cycles SET state=?,data=? WHERE id=?',
            ('ACTIVE'if cycle['day']==today else'COMPLETE',json.dumps(data),cycle['id'])).rowcount==1)
        need(_row(db,'analysis_response_recoveries','operation',operation)['phase']=='CONSUMED')
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK');raise
    return (coordinator.store.report('HOLD',account)if hold else
        coordinator.store.report('WAITING',account,wait_reason='ANALYSIS_RECEIVED_STALE_REPLACEMENT_PENDING'))


def resume_previous_cached_analysis(coordinator,job,today,account):
    """Finish only an old-day sealed cached reply before legacy settlement."""
    if (job['kind']!='ANALYSIS' or job['state']!='PENDING'
            or job['cycle'][:10]>=today):return None
    db=coordinator.db
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='analysis_response_recoveries'").fetchone():
        return None
    journal=_row(db,'analysis_response_recoveries','operation',job['operation'])
    if journal is None or journal['phase']!='RESUME_CACHED':return None
    try:
        return _consume_cached_analysis(coordinator,job['operation'],today,account)
    except Exception:
        return coordinator.store.report('WAITING',account,wait_reason='ANALYSIS_RESPONSE_RECOVERY_UNVERIFIED')


def resume_uncertain_analysis(coordinator,today,account,*,only_operation=None):
    """Recover a bound analysis. A targeted call never consumes a cached setup."""
    observe=getattr(coordinator.neuro,'observe_received_analysis',None)
    if not callable(observe):return None
    jobs=list(coordinator.db.execute('''SELECT j.* FROM robot_jobs j JOIN api_requests a ON a.operation=j.operation
        WHERE j.kind='ANALYSIS' AND j.state IN ('PENDING','NEEDS_REVIEW')
        AND a.state IN ('PENDING','NEEDS_REVIEW') AND a.attempts=1 AND a.output IS NULL
        AND a.failure_code IN ('NEUROBRO_BROWSER_OUTCOME_UNKNOWN','LOCAL_PROCESSING_FAILED')
        ORDER BY a.created LIMIT 2'''))
    if not jobs:
        # A process may disappear while PENDING, before its error is recorded.
        jobs=list(coordinator.db.execute('''SELECT j.* FROM robot_jobs j JOIN api_requests a ON a.operation=j.operation
            WHERE j.kind='ANALYSIS' AND j.state='PENDING' AND a.state='PENDING'
            AND a.attempts=1 AND a.output IS NULL ORDER BY a.created LIMIT 2'''))
    if coordinator.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='analysis_response_recoveries'").fetchone():
        # The native recorder commits before the scheduling CAS. Discover that
        # exact sealed crash gap too; API COMPLETE alone never clears a job.
        prepared=list(coordinator.db.execute('''SELECT j.* FROM robot_jobs j
            JOIN api_requests a ON a.operation=j.operation
            JOIN analysis_response_recoveries r ON r.operation=j.operation
            WHERE j.kind='ANALYSIS' AND j.state IN ('PENDING','NEEDS_REVIEW')
            AND a.state='COMPLETE' AND a.attempts=1
            AND (r.phase='PREPARED' OR (r.phase='RESUME_CACHED' AND j.state='PENDING'))
            AND r.request_sha256=a.body_hash ORDER BY a.created LIMIT 2'''))
        jobs.extend(job for job in prepared if job['operation'] not in {row['operation'] for row in jobs})
    if only_operation is not None:
        jobs=[job for job in jobs if job['operation']==only_operation]
    if len(jobs)!=1:return None
    operation=jobs[0]['operation']
    if not coordinator.allowed(today):return coordinator.store.report('WAITING',account,wait_reason=coordinator.pause_reason())
    try:
        api=_row(coordinator.db,'api_requests','operation',operation)
        if api['state']=='COMPLETE':
            journal=_row(coordinator.db,'analysis_response_recoveries','operation',operation)
            if journal is not None and journal['phase']=='RESUME_CACHED':
                return None if only_operation is not None else _consume_cached_analysis(coordinator,operation,today,account)
            coordinator.neuro.require_key()
            need(journal is not None and journal['phase']=='PREPARED' and journal['proof_sha256']==sha(journal['proof']))
            envelope=json.loads(journal['proof'])
        else:
            envelope=observe(operation)
            if isinstance(envelope,dict) and 'expired_sent_lookup' in envelope:
                from .analysis_initial_expiry import expire
                need(api['state']=='NEEDS_REVIEW' and operation[:10]<today
                    and envelope.get('operation')==operation and envelope.get('request_sha256')==api['body_hash']
                    and 'technical_terminal_receipt' not in envelope and 'legacy_unknown_idle_pair' not in envelope)
                expire(coordinator.neuro,envelope,now=time.time(),permitted=lambda:coordinator.allowed(today))
                return coordinator.store.report('WAITING',account,wait_reason='ANALYSIS_TECHNICAL_NOEXEC_REPLACEMENT_PENDING')
            terminal=(envelope.get('technical_terminal_receipt') if isinstance(envelope,dict) else None)
            if terminal is not None:
                from .analysis_technical_settlement import settle_technical_terminal
                need(envelope.get('operation')==operation and envelope.get('request_sha256')==api['body_hash'])
                settle_technical_terminal(coordinator.neuro,envelope,terminal,now=time.time(),
                    permitted=lambda:coordinator.allowed(today))
                return coordinator.store.report('WAITING',account,
                    wait_reason='ANALYSIS_TECHNICAL_NOEXEC_REPLACEMENT_PENDING')
            legacy_idle=(envelope.get('legacy_unknown_idle_pair') if isinstance(envelope,dict) else None)
            if legacy_idle is not None:
                from .analysis_unknown_settlement import settle_unknown_expiry
                need(type(legacy_idle) is dict and set(legacy_idle)=={'kind','actor_epoch','first','latest'}
                    and legacy_idle['kind']=='NATIVE_ANALYSIS_CONTINUATION_UNKNOWN_IDLE_PAIR_V1'
                    and envelope.get('operation')==operation and envelope.get('request_sha256')==api['body_hash'])
                settle_unknown_expiry(coordinator.neuro,envelope,legacy_idle['first'],legacy_idle['latest'],
                    now=time.time(),actor_epoch=legacy_idle['actor_epoch'],permitted=lambda:coordinator.allowed(today))
                return coordinator.store.report('WAITING',account,wait_reason='ANALYSIS_UNKNOWN_REPLACEMENT_PENDING')
        if only_operation is not None:
            need(type(envelope) is dict and envelope.get('operation')==operation
                and envelope.get('request_sha256')==api['body_hash'])
        if any(envelope.get('observation',{}).get(key) is not None
                for key in ('analysis_history_absence','analysis_posted_terminal')):
            _retire_unknown_analysis(coordinator.neuro,envelope,permitted=lambda:coordinator.allowed(today))
            return coordinator.store.report('WAITING',account,wait_reason='ANALYSIS_UNKNOWN_REPLACEMENT_PENDING')
        from .analysis_continuation import restore_received_checkpoint,admit,record_return,active_grant,retry_not_sent,recover_lost_not_sent
        recover_lost_not_sent(coordinator.neuro,envelope,
            permitted=lambda:coordinator.allowed(today))
        restore_received_checkpoint(coordinator.neuro,envelope,
            permitted=lambda:coordinator.allowed(today))
        def continuation_permitted():
            allowed=coordinator.allowed(today)
            # The targeted read may run without a slot. A new turn must meet
            # the same current capacity check as ordinary coordinator research.
            if allowed and only_operation is not None and not coordinator.execution_slots(account,today):
                raise Review('ROBOT_CAPACITY_FULL')
            return allowed
        def continue_grant(grant):
            coordinator.store.report('ANALYZING',account)
            try:result=coordinator.neuro.continue_received_analysis(operation,grant)
            except Exception:
                record_return(coordinator.neuro,grant)
                raise Review('ANALYSIS_CONTINUATION_OUTCOME_UNKNOWN') from None
            record_return(coordinator.neuro,grant,result)
            return coordinator.store.report('WAITING',account,wait_reason='ANALYSIS_CONTINUATION_REPLY_RECONCILING')
        active=active_grant(coordinator.db,operation)
        if active is not None and active['state']=='NOT_SENT':
            from .analysis_mini_unknown_settlement import NO_PROGRESS, observe_mini_unknown
            disposition=observe_mini_unknown(coordinator.neuro,envelope,active,now=time.time(),
                permitted=lambda:coordinator.allowed(today))
            if disposition is not None:
                reason=('ANALYSIS_TECHNICAL_NOEXEC_REPLACEMENT_PENDING' if disposition=='SETTLED'
                    else 'ANALYSIS_CLARIFICATION_RECOVERY_PENDING' if json.loads(active['result']).get('reason')==NO_PROGRESS
                    else 'ANALYSIS_MINI_UNKNOWN_RECOVERY_PENDING')
                return coordinator.store.report('WAITING',account,wait_reason=reason)
            # Its admitted queue is intentionally retained. Reconcile this
            # positive pre-upload failure before ordinary cached-job handling.
            grant=retry_not_sent(coordinator.neuro,envelope,permitted=continuation_permitted)
            return continue_grant(grant)
        try:
            phase=recover_received_analysis(coordinator.neuro,envelope,
                permitted=lambda:coordinator.allowed(today))
        except Review as error:
            repairable={'NEUROBRO_INPUT_UNREADABLE','NEUROBRO_REPLY_INCOMPLETE',
                'NEUROBRO_DECISION_CONFLICT','NEUROBRO_LEVEL_INCOMPLETE','NEUROBRO_LEVEL_AMBIGUOUS',
                'NEUROBRO_SETUP_CONDITIONAL','NEUROBRO_FOREIGN_COIN','NEUROBRO_COIN_UNVERIFIED',
                'ANALYSIS_MINI_APPROVAL_NOT_RETAINED','NEUROBRO_JSON_SUMMARY_INVALID'}
            continuation=getattr(coordinator.neuro,'continue_received_analysis',None)
            if str(error) not in repairable or not callable(continuation):raise
            if operation[:10]<today and api['state']=='NEEDS_REVIEW':
                from .analysis_initial_expiry import expire
                expire(coordinator.neuro,envelope,now=time.time(),permitted=lambda:coordinator.allowed(today))
                return coordinator.store.report('WAITING',account,wait_reason='ANALYSIS_TECHNICAL_NOEXEC_REPLACEMENT_PENDING')
            grant=admit(coordinator.neuro,envelope,permitted=continuation_permitted)
            return continue_grant(grant)
    except Exception as error:
        reason=str(error)
        safe={'NEUROBRO_LOGIN_REQUIRED','NEUROBRO_LOGIN_IN_PROGRESS','NEUROBRO_CHALLENGE_REQUIRED',
            'NEUROBRO_BUSY','NEUROBRO_UNAVAILABLE','NEUROBRO_BROWSER_NOT_CONFIGURED','RESEARCH_PAUSED','ROBOT_CAPACITY_FULL',
            'ANALYSIS_REPLY_NOT_COMPLETE','ANALYSIS_MINI_APPROVAL_NOT_RETAINED','NEUROBRO_INPUT_UNREADABLE',
            'NEUROBRO_REPLY_INCOMPLETE','NEUROBRO_DECISION_CONFLICT','NEUROBRO_LEVEL_INCOMPLETE',
            'NEUROBRO_JSON_SUMMARY_INVALID',
            'ANALYSIS_INITIAL_MATERIAL_RECEIPT_MISSING','ANALYSIS_RESPONSE_OBSERVATION_PENDING',
            'ANALYSIS_ROLLOVER_RECOVERY_PENDING','ANALYSIS_CONTINUATION_OUTCOME_UNKNOWN','ANALYSIS_CONTINUATION_SOURCE_ALREADY_ADMITTED'}
        return coordinator.store.report('WAITING',account,wait_reason=(reason if reason in safe else 'ANALYSIS_RESPONSE_RECOVERY_UNVERIFIED'))
    return coordinator.store.report('WAITING',account,wait_reason=(
        'ANALYSIS_RECEIVED_STALE_REPLACEMENT_PENDING' if phase=='NOEXEC' else 'ANALYSIS_RECEIVED_RESUME_PENDING'))
