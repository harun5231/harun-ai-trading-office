"""Recover an expired legacy UNKNOWN without impersonating an authored decision.

Only called from authenticated native observation with the existing actor claim
and room lock. It observes the full actual suffix, not the truncation used by
the strict market-result path when a preceding assistant hash does not match.
"""
from __future__ import annotations

import os
import re
import secrets
import time
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .native_daily_room import identities
from .native_analysis_technical import descriptor_file, marked_attempt
from .native_received_analysis import _gate, _project_operation, native_digest, text_sha
from .neurobro_reply import analysis_input_unreadable, analysis_prompt_bound, confirmed_readable_market_hold

KIND = 'NATIVE_ANALYSIS_CONTINUATION_UNKNOWN_IDLE_V1'
FENCE = 'NATIVE_ANALYSIS_CONTINUATION_UNKNOWN_IDLE_PAIR_V1'
PROCESS_EPOCH = secrets.token_hex(32)
IDLE_MIN = 45
FRESH_MAX = 35
SHA = re.compile(r'[a-f0-9]{64}')
WIB = ZoneInfo('Asia/Jakarta')


def _empty_owned_composer(raw):
    contract=raw._dom_contract
    return raw.page.locator('body').evaluate("""(body,source)=>{
        const visible=n=>Boolean(n.getClientRects().length) && getComputedStyle(n).visibility==='visible';
        const buttons=[...body.querySelectorAll('button')].filter(visible);
        if(buttons.some(n=>/^(?:Stop|Stop generating|Hentikan|Berhenti menghasilkan)$/i.test(
            (n.getAttribute('aria-label')||n.title||n.innerText||'').trim())
            ||n.querySelector('svg.lucide-circle-stop,svg.lucide-square-stop')))return false;
        const composers=[...body.querySelectorAll(source.composer)].filter(visible);
        const send=[...body.querySelectorAll(source.send)].filter(n=>visible(n)
            &&n.matches('button')&&n.querySelector('svg.lucide-arrow-up'));
        return composers.length===1 && composers[0].value===''&&!composers[0].disabled
            &&composers[0].getAttribute('aria-disabled')!=='true'&&send.length===1
            &&(send[0].disabled||send[0].getAttribute('aria-disabled')==='true');
    }""",{'composer':contract.composer,'send':contract.send},timeout=3500) is True


def _one_native_attempt(root,payload):
    from .native_chart_followup import _directory
    pattern=re.compile(r'(analysis-continuation-[a-f0-9]{64}(?:\.[1-9][0-9]*)?)\.admitted\.json')
    d=_directory(root)
    try: files=[name for name in os.listdir(d) if pattern.fullmatch(name)]
    finally: os.close(d)
    if len(files)>512:
        return None
    found=[]
    for file in files:
        admit=descriptor_file(root,file)
        if admit is None:
            return None
        grant=admit['value'].get('grant',{})
        if any(grant.get(k)!=payload[k] for k in ('operation','request_sha256','marker')):
            continue
        stem=pattern.fullmatch(file)[1]
        if descriptor_file(root,stem+'.closed-not-sent.json') is not None:
            continue
        markers=marked_attempt(root,payload,stem)
        if markers is None:
            return None
        # A positive terminal record takes the strict verified recovery route.
        if descriptor_file(root,stem+'.technical-stopped.json') is not None:
            return None
        found.append(markers)
    return found[0] if len(found)==1 else None


def idle_candidate(actor, room, raw, capture, payload):
    """Under the existing actor boundary, pin complete WEB suffix and sent intents."""
    _gate(actor)
    witness=capture.get('room_witness',{})
    if (capture.get('status')!='CONNECTED' or capture.get('errors') or capture.get('stable_snapshot_reads')!=4
        or capture.get('history_restored') or witness.get('same_loaded_room_verified')is not True
        or witness.get('journal_url_matches')is not True
        or capture.get('manual_context_receipts') or capture.get('manual_context_tail')):
        return None
    scope=capture['operation_scope']
    rawrows=capture['rows']
    matches=witness['initial_analysis_user_rows']
    entry=capture['rendered_prompt_receipt']
    if len(matches)!=1 or actor.queue.qsize()!=0 or not analysis_prompt_bound(payload, entry['rendered_prompt']):
        return None
    offset=matches[0];suffix=rawrows[offset:]
    if not 4<=len(suffix)<=40 or suffix[0]['text']!=entry['rendered_prompt']:
        return None
    # Never claim a setup or treat a technical JSON footer as HOLD. A valid
    # author response always takes ordinary recovery, even if it is later stale.
    if scope.get('verified')is True and scope.get('reply_complete')is True:
        return None
    if len(suffix)%2==0:
        last=suffix[-1]
        if last.get('role')!='assistant' or last.get('complete')is not True:
            return None
        if not analysis_input_unreadable(last['text'],readable_hold_caveats=True):
            # An attributable result still goes through normal recovery. A
            # same-coin readable HOLD behind an unverified old transcript can
            # support only the native idle expiry, with UNKNOWN preserved.
            observation_day=datetime.fromtimestamp(capture['observed_at'],WIB).date().isoformat()
            if not (scope.get('verified')is False
                and scope.get('reply_complete')is True
                and scope.get('reason')=='OPERATION_TRANSCRIPT_UNVERIFIED'
                and capture['room']['day']==payload['operation'][:10]<observation_day
                and confirmed_readable_market_hold(last['text'],payload['operation'].rsplit(':',1)[-1])):
                return None
    if any(r.get('role')!=('assistant' if i%2 else 'user') for i,r in enumerate(suffix)):
        return None
    # This matches user-post ordering and prohibits any other operation in
    # the actual loaded material. It does not treat assistant text as owned.
    intents=[]
    for name,v in capture['receipt_files'].items():
        if name.endswith('.complete.json'):
            return None
        if not name.endswith('.intent.json'):
            continue
        turns=v['value']
        if any(turns.get(k)!=payload[k] for k in ('operation','request_sha256','marker')):
            return None
        intents.append((turns['followup_sequence'],turns['followup_prompt_sha256']))
    intents.sort()
    if [i for i,h in intents]!=list(range(1,len(suffix[::2]))):
        return None
    if [h for i,h in intents]!=[text_sha(r['text']) for r in suffix[2::2]]:
        return None
    selected=_one_native_attempt(room.store.root,payload)
    if selected is None:
        return None
    admission,first_send=selected;grant=admission['value']['grant']
    expiry=grant['expires_at'];sent=first_send['value']['attempted_at'];at=admission['value']['admitted_at']
    if not grant['started_at']<=at<=sent<=expiry<capture['observed_at']-IDLE_MIN:
        return None
    if grant['next_followup_sequence'] not in range(1,len(intents)+1):
        return None
    # Browser location of the exact selected room is fixed. Positive busy,
    # queue activity, any text movement or composition rejects the sample.
    pinned={key:capture['room'][key] for key in ('day','room_id','url')}
    url=urlsplit(pinned['url'])
    if url.scheme!='https' or url.netloc!='app.neurobro.ai' or url.query or url.fragment:
        return None
    for i in range(4):
        if i:
            raw.page.wait_for_timeout(250)
        _gate(actor)
        if (actor.queue.qsize()!=0 or raw.page.url!=pinned['url']
            or raw.status(maintenance_allowed=lambda:False)!='CONNECTED'
            or identities(room.full_turns())!=identities(rawrows) or not _empty_owned_composer(raw)):
            return None
    observed=time.time()
    result=_project_operation(capture)
    template=dict(kind=KIND,operation=payload['operation'],request_sha256=payload['request_sha256'],
        grant_id=grant['grant_id'],source_observation_sha256=grant['source_observation_sha256'],
        actor_epoch=PROCESS_EPOCH,room=pinned,initial_prompt_sha256=text_sha(entry['rendered_prompt']),
        room_prompt_matches=1,visible_tail_sha256=native_digest(result['rows']),
        receipt_files_sha256=native_digest(result['receipt_files']),observed_at=observed,
        positive_idle_reads=4,queued_requests=0,actor_claim_exclusive=True,
        canonical_new_response=False,browser_send_active=False)
    key=native_digest({'template':{k:v for k,v in template.items() if k!='observed_at'},
                        'whole_visible_suffix_sha':native_digest(suffix),'admission_sha':admission['sha256'],
                        'first_send_sha':first_send['sha256']})
    return key,template


def retain_idle_pair(actor, root, evidence, envelope):
    """Bind two independent captures of one canonical actor/resource."""
    from .native_analysis_terminal import _read_json
    from .native_turn_batch import _write
    _gate(actor)
    key,latest=evidence;latest=dict(latest,latest_capture_sha256=envelope['capture_sha256'])
    name='analysis-unknown-idle-first-'+key+'.json'
    first=_read_json(root,name)
    if first is None:
        _write(root,name,latest)
        return None
    drift={'observed_at','latest_capture_sha256'}
    if {k:v for k,v in first.items()if k not in drift}!={k:v for k,v in latest.items()if k not in drift}:
        return None
    if latest['observed_at']-first['observed_at']<IDLE_MIN or 0>time.time()-latest['observed_at']:
        return None
    if time.time()-latest['observed_at']>FRESH_MAX or first['latest_capture_sha256']==latest['latest_capture_sha256']:
        return None
    return dict(kind=FENCE,actor_epoch=PROCESS_EPOCH,first=first,latest=latest)
