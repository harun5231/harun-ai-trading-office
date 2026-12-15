"""Read-only gate for expiring an unresolvable, already-attempted analysis.

Only the coordinator's authenticated native-browser channel may provide these
observations. Their hashes bind to the ledger and held actor identity; hashes
alone do not authenticate a caller. No native receipt is synthesized here.
"""
from __future__ import annotations
from agent.neurobro_reply import analysis_prompt_bound

import json
import re
from urllib.parse import urlsplit

from .analysis_continuation import active_grant, _body, _known_grant_source
from .analysis_response_recovery import _snapshot, digest, finite, need, sha, validate_observation, wire
from .core import Review

KIND = 'NATIVE_ANALYSIS_CONTINUATION_UNKNOWN_IDLE_V1'
UNVERIFIED = 'ANALYSIS_UNKNOWN_EXPIRY_PROOF_UNVERIFIED'
CUTOFF_GRACE_SECONDS = 45
RECHECK_SECONDS = 45
FRESH_SECONDS = 35
HEX = re.compile('[a-f0-9]{64}')
UNRESOLVED = frozenset({'ANALYSIS_REPLY_NOT_COMPLETE','NEUROBRO_INPUT_UNREADABLE'})
IDLE_KEYS = frozenset({'kind','operation','request_sha256','grant_id','source_observation_sha256',
    'actor_epoch','room','initial_prompt_sha256','room_prompt_matches','visible_tail_sha256',
    'receipt_files_sha256','latest_capture_sha256','observed_at','positive_idle_reads',
    'queued_requests','actor_claim_exclusive','canonical_new_response','browser_send_active'})


def _require(test):
    need(test,UNVERIFIED)


def _check_sample(sample,payload,grant,authority):
    _require(type(sample)is dict and set(sample)==IDLE_KEYS and sample['kind']==KIND
        and sample['operation']==payload['operation']
        and sample['request_sha256']==payload['request_sha256']
        and sample['grant_id']==grant['grant_id']
        and sample['source_observation_sha256']==grant['source_observation_sha256']
        and sample['actor_epoch']==authority)
    _require(all(type(sample[k])is str and HEX.fullmatch(sample[k]) for k in
        ('initial_prompt_sha256','visible_tail_sha256','receipt_files_sha256','latest_capture_sha256'))
        and finite(sample['observed_at']) and sample['observed_at']>0
        and sample['actor_claim_exclusive']is True and sample['browser_send_active']is False
        and sample['canonical_new_response']is False and type(sample['positive_idle_reads'])is int
        and sample['positive_idle_reads']==4 and type(sample['queued_requests'])is int
        and sample['queued_requests']==0 and type(sample['room_prompt_matches'])is int
        and sample['room_prompt_matches']==1)
    room=sample['room'];url=urlsplit(room['url'])
    _require(set(room)=={'day','room_id','url'} and room['day']==payload['operation'][:10]
        and type(room['room_id'])is str and re.fullmatch('[a-f0-9]{32}',room['room_id'])
        and url.scheme=='https' and url.netloc=='app.neurobro.ai' and url.path and not url.query and not url.fragment)


def validate_unknown_expiry(provider, envelope, first, latest, *, now, actor_epoch):
    """Require fenced idle across two stable reads after the original send window.

    A completion which stock recovery can accept always wins. A proof of
    inactivity cannot be used for a technical HOLD, a positive NOT_SENT, or a
    concluding setup. Caller must still recheck immutable ledger state and hold
    the existing native cycle lock during the eventual atomic no-execution.
    """
    try:
        db=provider.db
        _require(not db.in_transaction and finite(now) and now>0 and type(actor_epoch)is str and HEX.fullmatch(actor_epoch))
        operation=envelope['operation']
        _require(type(operation)is str and re.fullmatch(r'\d{4}-\d{2}-\d{2}:robot-v9:(?:0|[1-9]\d{0,11}):analysis-v9:[A-Z0-9]{1,18}USDT',operation))
        payload,api=_body(provider,operation)
        row=active_grant(db,operation)
        _require(row is not None and row['state']=='UNKNOWN' and row['result']is None)
        grant=json.loads(row['grant'])
        source=_known_grant_source(db,row,grant)
        _require(grant['expires_at']==grant['started_at']+900
            and envelope['request_sha256']==payload['request_sha256']
            and api['state']=='PENDING' and api['failure_code']=='NEUROBRO_BROWSER_OUTCOME_UNKNOWN'
            and api['output']is None)
        audit=db.execute("""SELECT sequence,state,response,recorded_at FROM analysis_continuation_returns
            WHERE grant_id=? ORDER BY sequence DESC LIMIT 1""",(grant['grant_id'],)).fetchone()
        _require(audit is not None and audit['state']=='UNKNOWN' and audit['response']is None
            and audit['recorded_at']==row['updated']
            and grant['started_at']<=audit['recorded_at']<=now)
        _check_idle_evidence(provider,envelope,first,latest,payload,api,grant,source,dict(audit),now,actor_epoch)
        cycle=operation.rsplit(':analysis-v9:',1)[0]
        session=_snapshot(db,operation,cycle);before=json.loads(row['preimage'])
        _require(session['api_requests']==dict(before['api_requests'],state='PENDING')
            and session['robot_jobs']==dict(before['robot_jobs'],state='PENDING')
            and session['robot_cycles']==json.loads(row['admitted_cycle'])
            and session['research_browser_requests']==before['research_browser_requests']
            and session['robot_candidates']==before['robot_candidates']
            and session['research_browser_responses']is None
            and session['robot_settings']==before['robot_settings']
            and session['robot_settings']['enabled']==1
            and not db.execute('SELECT 1 FROM order_intents WHERE candidate_id=? OR id=?',(operation,operation)).fetchone()
            and not db.execute('SELECT 1 FROM robot_jobs WHERE cycle=? AND rowid>(SELECT rowid FROM robot_jobs WHERE operation=?)',(cycle,operation)).fetchone())
        return {'operation':operation,'request_sha256':payload['request_sha256'],'grant_id':grant['grant_id'],
            'unknown_return_sequence':audit['sequence'],'terminal_reason':'CONTINUATION_UNKNOWN_EXPIRED_IDLE',
            'provider_delivery_outcome':'UNKNOWN','rank_write_authorized':False,
            'preimage_sha256':sha(wire(session)),'grant_row_sha256':sha(wire(row)),
            'proof_sha256':digest(dict(first=first,latest=latest,capture_sha256=envelope['capture_sha256']))}
    except (AttributeError,KeyError,TypeError,ValueError,OverflowError) as cause:
        raise Review(UNVERIFIED) from cause


def _check_idle_evidence(provider,envelope,first,latest,payload,api,grant,source,audit,now,actor_epoch):
    operation=payload['operation']
    for sample in (first,latest):_check_sample(sample,payload,grant,actor_epoch)
    _require(max(grant['expires_at']+CUTOFF_GRACE_SECONDS,audit['recorded_at'])<=first['observed_at']
        <=latest['observed_at']-RECHECK_SECONDS and 0<=now-latest['observed_at']<=FRESH_SECONDS)
    changing={'observed_at','latest_capture_sha256'}
    _require({k:v for k,v in first.items()if k not in changing}=={k:v for k,v in latest.items()if k not in changing}
        and first['latest_capture_sha256']!=latest['latest_capture_sha256'])
    proof=envelope['observation']; original=source['observation']
    raw=wire(proof);room={k:original['room'][k] for k in ('day','room_id','url')}
    _require(room==latest['room']=={k:proof['room'][k] for k in ('day','room_id','url')}
        and envelope['capture_sha256']==latest['latest_capture_sha256']
        and envelope['observation_sha256']==sha(raw) and envelope['observation_bytes']==len(raw.encode())
        and proof['operation']==operation and proof['request_sha256']==payload['request_sha256']
        and proof['payload_sha256']==digest(payload) and proof['status']=='CONNECTED'
        and proof['stage']=='OBSERVED_WITHOUT_COMPLETION' and proof['errors']==[]
        and proof['operation_completed']is False and proof['stable_snapshot_reads']==4
        and proof['room_witness']['same_loaded_room_verified']is True
        and proof['room_witness']['journal_url_matches']is True
        and proof['page_url']==room['url'] and proof['observed_at']<=latest['observed_at']<=proof['finished_at']<=now
        and all(proof[k]==0 for k in ('orders_sent','model_calls','provider_messages','uploads')))
    cache=proof['rendered_prompt_receipt']
    _require(cache==original['rendered_prompt_receipt'] and sha(cache['rendered_prompt'])==latest['initial_prompt_sha256']
        and analysis_prompt_bound(payload,cache['rendered_prompt'])
        and digest(proof['rows'])==latest['visible_tail_sha256']
        and digest(proof['receipt_files'])==latest['receipt_files_sha256']
        and not any(name.endswith('.complete.json') and name not in original['receipt_files']
            for name in proof['receipt_files'])
        and not any(proof.get(k) for k in ('continuation_not_sent','analysis_history_absence','analysis_posted_terminal')))
    # The worker is not permitted to discard a valid positive outcome.
    try:
        validate_observation(provider,envelope,payload,api['created'],now=now)
    except Review as error:
        # A generic failed validation could be malformed material, not an
        # unknown delivery. Only the specific incomplete/unreadable outcomes
        # are eligible after separately authenticated idle authority.
        _require(str(error) in UNRESOLVED)
    else:
        _require(False)
