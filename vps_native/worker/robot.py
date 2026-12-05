"""One ON/OFF research pipeline ending at the Binance order gateway."""
from dataclasses import asdict
import fcntl
import hashlib
from itertools import islice
import json
import math
import re
import time
from pathlib import Path
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
from .core import D,Review,day,now,risk_check,preflight,RISK_MODEL,NORMALIZED_REWARD_RISK_POLICY,DYNAMIC_RISK_MODEL,DYNAMIC_REWARD_RISK_POLICY,validated_risk_target
from .account_state import (account_state,screening_contract,screening_replacement_context,
    MANUAL_ONLY_SYMBOLS,MAX_REPLACEMENTS)
from .robot_store import RobotStore
from .order_gateway import OrderGateway,GatewayUnavailable,NOT_CONNECTED,build_intent,require_implementation
from .neuroapi import SETUP_SCHEMA,SETUP_SCHEMA_V4,ResearchPaused,selections,setup
from .prompts import ANALYSIS,REPLACEMENT_SCREENING
from .analysis import analysis_context
from .new_setup_policy import request_policy,refresh_unsubmitted,serialize_rules,stale_unsubmitted,retire_stale_unsubmitted
from .owner_source_protocol import completed_decision_fresh
from .fill_priority import owned_intent_lock
from .diagnostics import validation_code
from .robot_provenance import VERSION,stamp,verify
from .research_provider import (source_evidence,parse_assistant_text,response_output_text,
    BROWSER_PROVIDER,BROWSER_CONTRACT)
from .research_guard import research_reads,ResearchReadPaused,gateway_transaction_reads,gateway_mutations,EntryNotSubmitted

class Coordinator:
    def __init__(self,ledger,neuro,market,account_factory,stopping=None,gateway=None,new_setup_policy=None):
        self.ledger=ledger;self.db=ledger.db;self.store=RobotStore(self.db)
        self.neuro=neuro;self.market=market;self.account_factory=account_factory;self.stopping=stopping
        self.gateway=gateway if gateway is not None else OrderGateway()
        if new_setup_policy not in (None,DYNAMIC_RISK_MODEL):raise Review('INVALID_COST_MODEL')
        self.new_setup_policy=new_setup_policy
        self.evaluation_consumer=getattr(neuro,'evaluation_consumer',None)
    def tick(self):
        # Processes share the cycle lock; overlapping coordinators cannot spend twice.
        path=Path(self.db.execute('PRAGMA database_list').fetchone()[2]).parent/'cycle.lock'
        try:lock=path.open('a')
        except OSError:return self.store.report('REJECTED',reason='ROBOT_CYCLE_LOCK_UNAVAILABLE')
        with lock:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return self.store.report('WAITING',reason='WORKER_BUSY')
            except OSError:return self.store.report('REJECTED',reason='ROBOT_CYCLE_LOCK_UNAVAILABLE')
            today=day()
            try:
                with research_reads(lambda:self.allowed(today)):
                    result=self._tick()
                    from .trade_evaluation_runtime import after_trading_tick
                    after_trading_tick(self,today,result)
                    return result
            except ResearchReadPaused:
                return self.store.report('WAITING',wait_reason=self.pause_reason())
            except Exception as error:
                reason=str(error)
                browser_wait={'NEUROBRO_LOGIN_REQUIRED','NEUROBRO_LOGIN_IN_PROGRESS','NEUROBRO_CHALLENGE_REQUIRED','NEUROBRO_BUSY','NEUROBRO_UNAVAILABLE','NEUROBRO_BROWSER_NOT_CONFIGURED'}
                if reason in browser_wait:return self.store.report('WAITING',wait_reason=reason)
                allowed={'ROBOT_ACCOUNT_UNAVAILABLE','BINANCE_NOT_CONFIGURED','BINANCE_AUTH_FAILED','BINANCE_IP_RESTRICTED','BINANCE_PERMISSION_DENIED','BINANCE_CLOCK_ERROR','BINANCE_ACCOUNT_UNAVAILABLE','BINANCE_ENDPOINT_DENIED'}
                return self.store.report('REJECTED',reason=reason if reason in allowed else 'ROBOT_PREFLIGHT_NEEDS_REVIEW')
    def save_cycle(self,cycle,data,state='ACTIVE'):
        self.db.execute('UPDATE robot_cycles SET data=?,state=? WHERE id=?',(json.dumps(data),state,cycle))
    def completed_research(self,operation,cycle,kind,symbol):
        job=self.db.execute('SELECT * FROM robot_jobs WHERE operation=?',(operation,)).fetchone()
        if not job:return None
        row=self.db.execute('SELECT * FROM api_requests WHERE operation=?',(operation,)).fetchone()
        if (job['cycle']!=cycle or job['kind']!=kind or job['symbol']!=symbol
                or job['state'] not in ('PENDING','COMPLETE') or not row
                or row['state']!='COMPLETE' or not isinstance(row['output'],str) or not row['output']
                or not isinstance(row['body_hash'],str) or not re.fullmatch(r'[a-f0-9]{64}',row['body_hash'])
                or type(row['attempts']) is not int or not 1<=row['attempts']<=3
                or type(row['created']) not in (int,float) or not math.isfinite(row['created']) or row['created']<=0):
            raise Review('ROBOT_REQUEST_NEEDS_REVIEW')
        if kind=='ANALYSIS':validated_risk_target(job['risk_target'])
        elif job['risk_target'] is not None:raise Review('ROBOT_REQUEST_NEEDS_REVIEW')
        source_evidence(self.db,operation)
        return row,job
    def research_job(self,job):
        cycle=self.db.execute("SELECT * FROM robot_cycles WHERE id=? AND state IN ('ACTIVE','COMPLETE')",(job['cycle'],)).fetchone()
        if not cycle or not re.fullmatch(r'\d{4}-\d{2}-\d{2}:robot-v9:(?:0|[1-9]\d{0,11})',cycle['id']):raise Review('ROBOT_REQUEST_NEEDS_REVIEW')
        if cycle['day']!=cycle['id'].split(':',1)[0] or cycle['entry_epoch']!=int(cycle['id'].rsplit(':',1)[1]):raise Review('ROBOT_REQUEST_NEEDS_REVIEW')
        datetime.strptime(cycle['day'],'%Y-%m-%d')
        data=json.loads(cycle['data'])
        if job['kind']=='ANALYSIS':
            if not data['queue'] or data['queue'][0]!=job['symbol'] or job['operation']!=cycle['id']+':'+VERSION+':'+job['symbol']:raise Review('ROBOT_REQUEST_NEEDS_REVIEW')
        elif job['kind']=='SCREENING':
            if data['queue'] or job['symbol'] is not None or job['operation'] not in (
                    cycle['id']+':screening:'+str(data['screen']+1)+':1',
                    cycle['id']+':screening:'+str(data['screen']+1)+':2'):raise Review('ROBOT_REQUEST_NEEDS_REVIEW')
        else:raise Review('ROBOT_REQUEST_NEEDS_REVIEW')
        if not self.completed_research(job['operation'],job['cycle'],job['kind'],job['symbol']):raise Review('ROBOT_REQUEST_NEEDS_REVIEW')
        return cycle,data
    def unresolved_research_operations(self):
        api_operations=set()
        for row in self.db.execute("SELECT operation FROM api_requests WHERE state IN ('PENDING','NEEDS_REVIEW') AND operation NOT LIKE 'post-trade-evaluation:%'"):
            api_operations.add(row['operation'])
            yield row['operation']
        for job in self.db.execute("SELECT * FROM robot_jobs WHERE state IN ('PENDING','NEEDS_REVIEW')"):
            operation=job['operation']
            if operation in api_operations:continue
            if job['state']=='NEEDS_REVIEW':
                yield operation
                continue
            try:self.research_job(job)
            except Exception:yield operation
    def unresolved_research(self):
        return any(True for _ in self.unresolved_research_operations())
    def recover_research_blocking_pending_review(self,today,account):
        # A due review cannot begin over an uncertain Send. Resolve only the
        # unique request blocking it, even if there are no slots for new work.
        operations=list(islice(self.unresolved_research_operations(),2))
        if len(operations)!=1:return None
        operation=operations[0]
        row=self.db.execute('''SELECT j.kind FROM robot_jobs j
            JOIN api_requests a ON a.operation=j.operation
            JOIN research_browser_requests r ON r.operation=j.operation AND r.request_sha256=a.body_hash
            WHERE j.operation=? AND j.state IN ('PENDING','NEEDS_REVIEW')
            AND a.attempts=1 AND a.idempotency IS NULL''',(operation,)).fetchone()
        if row is None:return None
        if row['kind']=='SCREENING':
            from .screening_response_recovery import resume_uncertain_screening
            return resume_uncertain_screening(self,today,account,only_operation=operation)
        if row['kind']=='ANALYSIS':
            from .analysis_response_recovery import resume_uncertain_analysis
            return resume_uncertain_analysis(self,today,account,only_operation=operation)
    def recover_invalid_screening(self,today,account):
        # A received, hash-bound reply naming an unavailable Futures symbol is
        # a rejected answer, not an uncertain send. Never accept its valid
        # subset or repeat that operation; ask Neurobro for replacements.
        jobs=list(self.db.execute('''SELECT j.* FROM robot_jobs j JOIN api_requests a
            ON a.operation=j.operation WHERE j.kind='SCREENING' AND j.state='NEEDS_REVIEW'
            AND a.state='NEEDS_REVIEW' AND a.failure_code IN ('INVALID_OUTPUT_SCHEMA','INVALID_SCREENING_SYMBOL')
            AND j.cycle LIKE ?''',(today+':robot-v9:%',)))
        if len(jobs)!=1:return None
        job=jobs[0];operation=job['operation']
        try:
            cycle=self.db.execute('SELECT * FROM robot_cycles WHERE id=?',(job['cycle'],)).fetchone()
            api=self.db.execute('SELECT * FROM api_requests WHERE operation=?',(operation,)).fetchone()
            request=self.db.execute('SELECT * FROM research_browser_requests WHERE operation=?',(operation,)).fetchone()
            receipt=self.db.execute('SELECT * FROM research_browser_responses WHERE operation=?',(operation,)).fetchone()
            if not all((cycle,api,request,receipt)):return None
            if (cycle['day']!=today or cycle['state']not in('ACTIVE','NEEDS_REVIEW')
                    or not re.fullmatch(re.escape(today)+r':robot-v9:(?:0|[1-9]\d{0,11})',cycle['id'])
                    or cycle['entry_epoch']!=int(cycle['id'].rsplit(':',1)[1])
                    or job['symbol']is not None or job['risk_target']is not None
                    or api['attempts']!=1 or api['idempotency']is not None or api['output']is not None):return None
            data=json.loads(cycle['data']);index=data['screen']+1
            if data['queue'] or type(data['screen'])is not int or data['screen']< -1:return None
            count=int(operation.rsplit(':',1)[1])
            if count not in(1,2)or operation!=cycle['id']+':screening:'+str(index)+':'+str(count):return None
            original,schema=screening_contract(count)
            expected_prompt=original if index==0 else REPLACEMENT_SCREENING.format(count=count)
            body=json.loads(request['request_body'])
            marker='HARUN_'+hashlib.sha256(operation.encode()).hexdigest()[:32]
            request_hash=hashlib.sha256(request['request_body'].encode()).hexdigest()
            if (request['provider']!=BROWSER_PROVIDER or request['contract_version']!=BROWSER_CONTRACT
                    or request['request_sha256']!=request_hash or api['body_hash']!=request_hash
                    or request['marker']!=marker or body.get('operation')!=operation
                    or body.get('provider')!=BROWSER_PROVIDER or body.get('contract_version')!=BROWSER_CONTRACT
                    or body.get('marker')!=marker or body.get('prompt')!=expected_prompt
                    or body.get('output_schema')!=schema):return None
            if index==0 and body.get('context')is not None:return None
            if index>0 and (type(body.get('context'))is not dict or body['context'].get('requested_count')!=count):return None
            text=receipt['assistant_text'];created=api['created'];received=receipt['received_at']
            if (type(text)is not str or hashlib.sha256(text.encode()).hexdigest()!=receipt['assistant_sha256']
                    or not isinstance(receipt['response_id'],str)
                    or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,160}',receipt['response_id'])
                    or any(type(v)not in(int,float)or not math.isfinite(v)or v<=0 for v in(created,received))
                    or not created<=received<=time.time() or json.loads(receipt['chart_evidence'])not in(None,[])):return None
            markers=re.findall(r'(?<![A-Za-z0-9_])HARUN_[a-f0-9]{32}(?![A-Za-z0-9_])',text)
            if markers==[marker]:
                value=parse_assistant_text(text) # The original marker/JSON contract is unchanged.
            elif not markers:
                # Natural WEB replies do not echo internal operation markers.
                # Bind the already recorded native receipt to its producer's
                # exact page/marker/reply identity before reading its choice.
                native_id='dom-'+hashlib.sha256(('https://app.neurobro.ai/\n'+marker+'\n'+text).encode()).hexdigest()
                if receipt['response_id']!=native_id:return None
                from agent.neurobro_reply import parse_reply_for_payload
                value=parse_reply_for_payload(text,body)
            else:return None
            if type(value)is not dict or set(value)!={'symbols'}:return None
            symbols=value['symbols']
            if (type(symbols)is not list or len(symbols)!=count
                    or any(type(s)is not str or not re.fullmatch(r'[A-Z0-9]{2,18}USDT',s)for s in symbols)
                    or len(set(symbols))!=count
                    or hashlib.sha256(response_output_text(value).encode()).hexdigest()!=receipt['output_sha256']):return None
            catalog=self.market.catalog();unavailable=[s for s in symbols if s not in catalog]
            if not unavailable:return None
        except ResearchReadPaused:raise
        except Exception:return None
        if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        self.db.execute('BEGIN IMMEDIATE')
        try:
            # Recheck the entire bound evidence and scheduling state under the
            # write lock. Original request/response rows remain immutable.
            for table,old,key in(('robot_cycles',cycle,'id'),('robot_jobs',job,'operation'),
                    ('api_requests',api,'operation'),('research_browser_requests',request,'operation'),
                    ('research_browser_responses',receipt,'operation')):
                current=self.db.execute('SELECT * FROM '+table+' WHERE '+key+'=?',(old[key],)).fetchone()
                if current is None or dict(current)!=dict(old):raise Review('ROBOT_REQUEST_NEEDS_REVIEW')
            if not self.allowed(today):
                self.db.execute('ROLLBACK');return self.store.report('WAITING',account,wait_reason=self.pause_reason())
            data['screen']=index
            if index>0:data['replacements']+=1
            data['seen']=list(dict.fromkeys(data['seen']+unavailable))
            data['queue']=[];data['round_symbols']=[];data['replacement_due']=count
            self.db.execute("UPDATE api_requests SET state='REJECTED_RESPONSE_VALIDATION',failure_code='INVALID_SCREENING_SYMBOL' WHERE operation=?",(operation,))
            self.db.execute("UPDATE robot_jobs SET state='REQUEST_REJECTED' WHERE operation=?",(operation,))
            self.save_cycle(cycle['id'],data,'ACTIVE')
            self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
        return self.store.report('WAITING',account,wait_reason='SCREENING_INVALID_SYMBOL_REPLACEMENT_PENDING')
    def settle_previous_research(self,today,account):
        # A complete paid response may outlive a crash at midnight. Its old
        # scheduling/quota context never creates an order on the new day.
        if self.unresolved_research():return None
        for job in self.db.execute("SELECT * FROM robot_jobs WHERE state='PENDING' ORDER BY rowid"):
            cycle,data=self.research_job(job)
            if cycle['day']>=today:continue
            from .analysis_response_recovery import resume_previous_cached_analysis
            recovered=resume_previous_cached_analysis(self,job,today,account)
            if recovered is not None:return recovered
            try:
                api,_=self.completed_research(job['operation'],job['cycle'],job['kind'],job['symbol'])
                value=json.loads(api['output'],parse_float=D)
                if job['kind']=='ANALYSIS':
                    setup(value,job['symbol'],require_declared_rr=False,require_gross_rr=False)
                    if self.db.execute('SELECT 1 FROM robot_candidates WHERE id=?',(job['operation'],)).fetchone():raise ValueError
                    if self.db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(job['operation'],)).fetchone():raise ValueError
                else:
                    symbols=value.get('symbols',[]) if isinstance(value,dict) else []
                    selections(value,{symbol:{} for symbol in symbols if isinstance(symbol,str)},int(job['operation'].rsplit(':',1)[1]))
            except Exception:return self.store.report('REJECTED',account,'ROBOT_REQUEST_NEEDS_REVIEW')
            self.db.execute('BEGIN IMMEDIATE')
            try:
                if not self.allowed(today):
                    self.db.execute('ROLLBACK');return self.store.report('WAITING',account,wait_reason=self.pause_reason())
                if job['kind']=='ANALYSIS':
                    self.db.execute('INSERT INTO robot_candidates VALUES(?,?,?,?,?,?)',(job['operation'],cycle['id'],job['symbol'],'REJECTED',None,'STALE_MARKET_CONTEXT'))
                    data['queue'].pop(0);data['seen'].append(job['symbol'])
                else:data['screen']+=1
                self.db.execute("UPDATE robot_jobs SET state='COMPLETE' WHERE operation=? AND state='PENDING'",(job['operation'],))
                self.save_cycle(cycle['id'],data,'COMPLETE');self.db.execute('COMMIT')
            except BaseException:self.db.execute('ROLLBACK');raise
            return self.store.report('REJECTED',account,'STALE_MARKET_CONTEXT')
        return None
    def context_witness(self,context,symbol):
        self.market.fresh(context,symbol)
        frames={tf:dict(symbol=frame['symbol'],timeframe=frame['timeframe'],last_close_time=frame['candles'][-1]['close_time'])
            for tf,frame in context['timeframes'].items()}
        return dict(version='ANALYSIS_CONTEXT_FRESHNESS_V1',source=context['source'],symbol=symbol,
            fetched_at=context['fetched_at'],server_time=context['server_time'],timeframes=frames,claimed_at=time.time())
    def original_context_fresh(self,row,job):
        try:
            data=json.loads(self.db.execute('SELECT data FROM robot_cycles WHERE id=?',(job['cycle'],)).fetchone()[0])
            witness=data['analysis_contexts'][job['operation']]
            if not isinstance(witness,dict) or set(witness)!={'version','source','symbol','fetched_at','server_time','timeframes','claimed_at'}:raise ValueError
            if witness['version']!='ANALYSIS_CONTEXT_FRESHNESS_V1' or witness['symbol']!=job['symbol'] or witness['source']!='Binance Futures':raise ValueError
            fetched,claimed=witness['fetched_at'],witness['claimed_at']
            if any(type(value) not in (int,float) or not math.isfinite(value) or value<=0 for value in (fetched,claimed)):raise ValueError
            if not fetched<=claimed<=row['created']<=time.time() or row['created']-fetched>self.market.max_age:raise ValueError
            if type(witness['server_time']) is not int or witness['server_time']<=0:raise ValueError
            if not isinstance(witness['timeframes'],dict) or set(witness['timeframes'])!={'1h','15m'}:raise ValueError
            frames={}
            for tf,frame in witness['timeframes'].items():
                if not isinstance(frame,dict) or set(frame)!={'symbol','timeframe','last_close_time'}:raise ValueError
                close=frame['last_close_time']
                if type(close) is not int or close<=0:raise ValueError
                frames[tf]=dict(symbol=frame['symbol'],timeframe=frame['timeframe'],candles=[dict(close_time=close)])
            self.market.fresh(dict(source=witness['source'],symbol=witness['symbol'],fetched_at=fetched,timeframes=frames),job['symbol'])
        except Exception:raise Review('STALE_MARKET_CONTEXT') from None
    def completed_value(self,cached,validate):
        row,job=cached
        if job['kind']=='ANALYSIS' and request_policy(self.db,job['operation'])==DYNAMIC_RISK_MODEL:
            # New discussions can refresh their materials in the same room.
            # Native raw-response evidence and the final website pair, rather
            # than the initial request age, remain the decision authority.
            completed_decision_fresh(self.db,job['operation'],self.market,job['symbol'])
        else:
            created=row['created']
            if type(created) not in (int,float) or not 0<=time.time()-created<=self.market.max_age:
                raise Review('STALE_MARKET_CONTEXT')
            if job['kind']=='ANALYSIS':self.original_context_fresh(row,job)
        value=json.loads(row['output'],parse_float=D)
        validate(value)
        return value
    def replaceable_result(self,row):
        if row['status']=='HOLD':return True
        from agent.native_pending_review import confirmed_cancel_result,screening_day_rejected_result
        if screening_day_rejected_result(self,row):return True
        if confirmed_cancel_result(self,row):return True
        from .new_setup_policy import confirmed_absent_result
        if confirmed_absent_result(self,row,build_intent=build_intent):return True
        if stale_unsubmitted(self,row,build_intent=build_intent,retired=True):return True
        if row['status']!='REJECTED' or row['plan'] is not None or self.db.execute(
                'SELECT 1 FROM order_intents WHERE candidate_id=? LIMIT 1',(row['id'],)).fetchone():return False
        # Only local RR failures or a recorded request-body rejection may
        # select another coin. An unknown outcome never qualifies.
        if row['failure_code'] in ('RISK_REWARD_BELOW_2','NET_RISK_REWARD_BELOW_2','NET_RISK_REWARD_NOT_TARGET_2'):return True
        if row['failure_code']=='ROBOT_MANUAL_ONLY_ANALYSIS_COMPLETE' and row['symbol'] in MANUAL_ONLY_SYMBOLS:
            return bool(self.db.execute("""SELECT 1 FROM api_requests a JOIN robot_jobs j ON j.operation=a.operation
                WHERE a.operation=? AND a.state='COMPLETE' AND a.output IS NOT NULL
                AND j.kind='ANALYSIS' AND j.state='COMPLETE' AND j.symbol=? AND j.cycle=?""",
                (row['id'],row['symbol'],row['cycle'])).fetchone())
        from .analysis_response_recovery import received_nonexecuted
        if received_nonexecuted(self.db,row):return True
        if row['failure_code']!='HTTP_422':return False
        return bool(self.db.execute('''SELECT 1 FROM api_requests a JOIN robot_jobs j ON j.operation=a.operation
            WHERE a.operation=? AND a.state='REJECTED_REQUEST_VALIDATION' AND a.failure_code='HTTP_422'
            AND a.output IS NULL AND a.idempotency IS NULL AND a.attempts=1
            AND j.cycle=? AND j.symbol=? AND j.kind='ANALYSIS' AND j.state='REQUEST_REJECTED' ''',
            (row['id'],row['cycle'],row['symbol'])).fetchone())
    def replacement_count(self,data,results,cycle=None):
        hold=sum(r['symbol'] in data.get('round_symbols',[]) and self.replaceable_result(r) for r in results)
        from agent.native_pending_review import confirmed_cancel_result,screening_day_replacement_due
        hold+=sum(r['symbol'] not in data.get('round_symbols',[]) and confirmed_cancel_result(self,r) for r in results)
        due=data.get('replacement_due',0)
        if cycle is not None and self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='screening_response_recoveries'").fetchone():
            operation=cycle+':screening:'+str(data.get('screen'))+':'+str(due)
            if self.db.execute('SELECT 1 FROM screening_response_recoveries WHERE operation=?',(operation,)).fetchone():
                from .screening_response_recovery import received_screening_replacement_due
                due=received_screening_replacement_due(self.db,cycle,data)
        return max(hold,due,screening_day_replacement_due(self,cycle,data) if cycle is not None else 0)
    def research_budget(self,data,results):
        ready=sum(r['status'] in ('READY_FOR_EXECUTION','EXECUTION_BLOCKED','ENTRY_PENDING','POSITION_PROTECTED','PROTECTION_INCOMPLETE','CLOSED') for r in results)
        technical=sum(r['status']=='REJECTED' and not self.replaceable_result(r) for r in results)
        return data['target']-ready-technical
    def unfinished_cycle(self,row):
        data=json.loads(row['data']);results=self.store.results(row['id'])
        if self.research_budget(data,results)<=0:return False
        if data['queue']:return True
        if row['state']=='ACTIVE' and data['screen']==-1:return True
        return self.replacement_count(data,results,row['id'])>0
    def reject_queued_symbol(self,cycle,data,symbol,account,reason):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            data['queue'].pop(0);data['seen'].append(symbol)
            self.db.execute('INSERT INTO robot_candidates VALUES(?,?,?,?,?,?)',
                (cycle+':'+VERSION+':'+symbol,cycle,symbol,'REJECTED',None,reason))
            self.db.execute("""UPDATE robot_jobs SET state='COMPLETE' WHERE operation=? AND state='PENDING'
                AND EXISTS (SELECT 1 FROM api_requests WHERE operation=robot_jobs.operation
                    AND state='COMPLETE' AND output IS NOT NULL)""",(cycle+':'+VERSION+':'+symbol,))
            self.save_cycle(cycle,data)
            self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
        return self.store.report('REJECTED',account,reason)
    def verified_intent(self,row):
        candidate=self.db.execute('SELECT * FROM robot_candidates WHERE id=?',(row['candidate_id'],)).fetchone()
        if not candidate or row['id']!=candidate['id'] or row['symbol']!=candidate['symbol']:raise Review('ORDER_EVIDENCE_UNVERIFIED')
        expected=build_intent(self.store.verified_plan(candidate),candidate['id'])
        if json.loads(row['payload'])!=expected:raise Review('ORDER_EVIDENCE_UNVERIFIED')
        return expected
    def execution_slots(self,account,today):
        # Recompute reservations/receipts after every gateway observation;
        # account GET snapshots may precede an actual pending entry fill.
        return self.store.available_slots(account['running_positions'],account['running_symbols'],today,
            pending_symbols=account.get('open_entry_symbols') or ())
    def exposed_symbols(self,account):
        # A confirmed adapter observation can precede the next account GET.
        # Reserve both its slot and symbol until that intent is closed/rejected.
        active=self.db.execute("SELECT symbol FROM order_intents WHERE state IN ('ENTRY_PENDING','POSITION_PROTECTED','PROTECTION_INCOMPLETE')")
        return set(account['running_symbols'])|set(account.get('open_entry_symbols') or ())|{row['symbol'] for row in active}
    def reconcile_owned(self,intent):
        """Use the installed gateway's owned-exit path without enabling entries."""
        require_implementation(self.gateway,'reconcile')
        protect=getattr(self.gateway,'reconcile_protection',None)
        return protect(intent) if callable(protect) else self.gateway.reconcile(intent)
    def advance_execution(self,account,today):
        if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        row=self.db.execute("SELECT * FROM order_intents WHERE state IN ('SUBMITTING','NEEDS_REVIEW') ORDER BY rowid LIMIT 1").fetchone()
        if row:
            # An uncertain submission is never sent again. While ON, existing
            # owned exchange evidence resolves it without entry/configuration writes.
            # The gateway may restore proven frozen exits through its separate scope.
            reason=row['failure_code'] or 'ORDER_OUTCOME_UNKNOWN'
            try:
                require_implementation(self.gateway,'reconcile')
                intent=self.verified_intent(row)
            except Exception:return self.store.report('NEEDS_REVIEW',account,reason)
            if not self.gateway_allowed():return self.store.report('WAITING',account,wait_reason=self.pause_reason())
            try:
                with owned_intent_lock(self.db,intent['client_order_id']),gateway_transaction_reads(),gateway_mutations(lambda:False):
                    result=self.reconcile_owned(intent)
                    if not isinstance(result,dict) or result.get('state') not in ('ENTRY_PENDING','POSITION_PROTECTED','PROTECTION_INCOMPLETE','CLOSED'):
                        return self.store.report('NEEDS_REVIEW',account,reason)
                    return self.record_gateway_observation(row['id'],row['candidate_id'],result,account,preserve_unknown=True)
            except Exception as error:
                from .new_setup_policy import retire_confirmed_absent
                recovered=retire_confirmed_absent(self,row,account,error)
                return recovered or self.store.report('NEEDS_REVIEW',account,reason)
        rows=list(self.db.execute("SELECT * FROM order_intents WHERE state IN ('ENTRY_PENDING','POSITION_PROTECTED','PROTECTION_INCOMPLETE') ORDER BY rowid LIMIT 2"))
        for row in rows:
            if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
            try:require_implementation(self.gateway,'reconcile')
            except GatewayUnavailable:return self.store.report('NEEDS_REVIEW',account,NOT_CONNECTED)
            try:intent=self.verified_intent(row)
            except Exception:return self.mark_unknown(row['id'],row['candidate_id'],account,'ORDER_EVIDENCE_UNVERIFIED')
            if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
            try:
                # A started adapter transaction may need reads to finish protection.
                with owned_intent_lock(self.db,intent['client_order_id']),gateway_transaction_reads(),gateway_mutations(self.gateway_allowed):
                    result=self.reconcile_owned(intent)
                    observed=self.record_gateway_observation(row['id'],row['candidate_id'],result,account)
            except Exception as error:return self.mark_unknown(row['id'],row['candidate_id'],account,reason=self.gateway_failure_code(error))
            if observed['bot_status']=='NEEDS_REVIEW':return observed
            if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        # Recover only the old pre-submit stale-error misclassification. The
        # native plan, unchanged command and absence of any entry receipt must
        # still prove custody inside the same atomic rejection transaction.
        orphans=list(self.db.execute("""SELECT c.* FROM robot_candidates c JOIN order_intents i ON i.candidate_id=c.id
            WHERE c.status='REJECTED' AND c.failure_code='ORDER_EVIDENCE_UNVERIFIED'
            AND i.state='READY_FOR_EXECUTION' AND i.result IS NULL AND i.failure_code IS NULL ORDER BY c.rowid"""))
        for orphan in orphans:
            retired=retire_stale_unsubmitted(self,orphan,account,build_intent=build_intent,orphan=True)
            if retired is not None:return retired
        row=self.db.execute("SELECT * FROM robot_candidates WHERE status IN ('READY_FOR_EXECUTION','EXECUTION_BLOCKED') ORDER BY rowid LIMIT 1").fetchone()
        if not row:return None
        try:
            plan=self.store.verified_plan(row)
            plan,prepared_rules=refresh_unsubmitted(self,row,plan,build_intent=build_intent)
            intent=build_intent(plan,row['id'])
        except Exception as error:
            if str(error)=='STALE_ORDER_INTENT':
                retired=retire_stale_unsubmitted(self,row,account,build_intent=build_intent)
                return retired if retired is not None else self.store.report('WAITING',account,wait_reason='ORDER_STATE_CHANGED')
            if str(error)=='RISK_SETTING_CHANGED':
                return self.store.report('WAITING',account,wait_reason='RISK_SETTING_CHANGED')
            if str(error)=='ACCEPTED_OR_UNCERTAIN_INTENT_IMMUTABLE':
                # An intervening accepted/uncertain lifecycle belongs to
                # reconciliation. Never reject or rewrite that saved order.
                return self.store.report('WAITING',account,wait_reason='ORDER_STATE_CHANGED')
            self.db.execute("UPDATE robot_candidates SET status='REJECTED',failure_code='ORDER_EVIDENCE_UNVERIFIED' WHERE id=?",(row['id'],))
            return self.store.report('REJECTED',account,'ORDER_EVIDENCE_UNVERIFIED')
        self.db.execute('INSERT OR IGNORE INTO order_intents VALUES(?,?,?,?,?,?,?,?,?)',
            (row['id'],row['id'],row['symbol'],'READY_FOR_EXECUTION',json.dumps(intent),None,None,now(),now()))
        try:self.verified_intent(self.db.execute('SELECT * FROM order_intents WHERE id=?',(row['id'],)).fetchone())
        except Exception:return self.mark_unknown(row['id'],row['id'],account,'ORDER_EVIDENCE_UNVERIFIED')
        # Expired/exposed unsent intents retire even while the adapter is absent.
        # Otherwise yesterday's blocked intent could stop today's research.
        if row['cycle'].split(':',1)[0]!=today or not 0<=time.time()-plan['rules_checked_at']<=300:
            return self.reject_intent(row,account,'STALE_ORDER_INTENT')
        if row['symbol'] in self.exposed_symbols(account) or row['symbol'] in MANUAL_ONLY_SYMBOLS:
            return self.reject_intent(row,account,'ROBOT_SYMBOL_EXPOSED')
        try:require_implementation(self.gateway)
        except GatewayUnavailable:
            self.db.execute("UPDATE order_intents SET state='EXECUTION_BLOCKED',failure_code=?,updated=? WHERE id=?",(NOT_CONNECTED,now(),row['id']))
            self.db.execute("UPDATE robot_candidates SET status='EXECUTION_BLOCKED',failure_code=? WHERE id=?",(NOT_CONNECTED,row['id']))
            return self.store.report('EXECUTION_BLOCKED',account,NOT_CONNECTED)
        if not self.execution_slots(account,today):return self.store.report('WAITING',account,wait_reason='ROBOT_CAPACITY_FULL')
        if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        try:
            target=plan['risk_target_usdt']
            if plan.get('risk_model')==DYNAMIC_RISK_MODEL:
                rules=prepared_rules
                if rules is None:raise Review('SLIPPAGE_EVIDENCE_UNAVAILABLE')
            else:
                context,rules=analysis_context(self.market,row['symbol'],target,self.account_factory())
                self.market.fresh(context,row['symbol'])
            preflight(plan,rules,target)
        except ResearchReadPaused:raise
        except Exception:return self.reject_intent(row,account,'ORDER_PREFLIGHT_REJECTED')
        if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        # Market/commission GETs may take time while a human opens a position.
        # Refresh the live account after those reads and before claiming submit.
        account=account_state(self.account_factory(),self.store,today)
        self.store.report_account(account)
        if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        if row['symbol'] in self.exposed_symbols(account) or row['symbol'] in MANUAL_ONLY_SYMBOLS:
            return self.reject_intent(row,account,'ROBOT_SYMBOL_EXPOSED')
        if not self.execution_slots(account,today):return self.store.report('WAITING',account,wait_reason='ROBOT_CAPACITY_FULL')
        if D(self.store.settings()['risk_target_usdt'])!=D(plan['risk_target_usdt']):
            if plan.get('risk_model')==DYNAMIC_RISK_MODEL:
                return self.store.report('WAITING',account,wait_reason='RISK_SETTING_CHANGED')
            return self.reject_intent(row,account,'ORDER_COSTS_CHANGED')
        previous_state=self.db.execute('SELECT state FROM order_intents WHERE id=?',(row['id'],)).fetchone()[0]
        self.db.execute('BEGIN IMMEDIATE')
        try:
            if not self.allowed(today):
                self.db.execute('ROLLBACK');return self.store.report('WAITING',account,wait_reason=self.pause_reason())
            if D(self.store.settings()['risk_target_usdt'])!=D(plan['risk_target_usdt']):
                self.db.execute('ROLLBACK')
                if plan.get('risk_model')==DYNAMIC_RISK_MODEL:
                    return self.store.report('WAITING',account,wait_reason='RISK_SETTING_CHANGED')
                return self.reject_intent(row,account,'ORDER_COSTS_CHANGED')
            changed=self.db.execute("UPDATE order_intents SET state='SUBMITTING',failure_code=NULL,updated=? WHERE id=? AND state IN ('READY_FOR_EXECUTION','EXECUTION_BLOCKED')",(now(),row['id'])).rowcount
            self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
        if not changed:return self.store.report('NEEDS_REVIEW',account,'ORDER_OUTCOME_UNKNOWN')
        self.store.report('EXECUTING',account)
        if not self.allowed(today):
            # The adapter has not been invoked: this local claim is proven
            # unsent. An already-started request is never reset or replayed.
            self.db.execute("UPDATE order_intents SET state=?,failure_code=?,updated=? WHERE id=? AND state='SUBMITTING'",
                (previous_state,NOT_CONNECTED if previous_state=='EXECUTION_BLOCKED' else None,now(),row['id']))
            return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        try:
            # GET proofs can drain; every later SDK mutation checks current ON.
            with owned_intent_lock(self.db,intent['client_order_id']),gateway_transaction_reads(),gateway_mutations(self.gateway_allowed):
                result=self.gateway.submit(intent)
                return self.record_gateway_observation(row['id'],row['id'],result,account)
        except EntryNotSubmitted:
            # The gateway's final frozen-evidence guard ran before entry POST.
            # Existing/uncertain orders always use reconciliation instead.
            return self.reject_intent(row,account,'ORDER_UNSENT_STALE_EVIDENCE')
        except GatewayUnavailable:
            # A transport that might have sent a request must report an unknown
            # outcome, never claim this pre-send NOT_CONNECTED exception.
            return self.mark_unknown(row['id'],row['id'],account)
        except Exception as error:return self.mark_unknown(row['id'],row['id'],account,reason=self.gateway_failure_code(error))
    def reject_intent(self,row,account,reason):
        self.db.execute("UPDATE order_intents SET state='REJECTED',failure_code=?,updated=? WHERE id=?",(reason,now(),row['id']))
        self.db.execute("UPDATE robot_candidates SET status='REJECTED',failure_code=? WHERE id=?",(reason,row['id']))
        return self.store.report('REJECTED',account,reason)
    def mark_unknown(self,intent_id,candidate_id,account,reason='ORDER_OUTCOME_UNKNOWN'):
        self.db.execute("UPDATE order_intents SET state='NEEDS_REVIEW',failure_code=?,updated=? WHERE id=?",(reason,now(),intent_id))
        self.db.execute("UPDATE robot_candidates SET status='NEEDS_REVIEW',failure_code=? WHERE id=?",(reason,candidate_id))
        return self.store.report('NEEDS_REVIEW',account,reason)
    def gateway_failure_code(self,error):
        # Gateway diagnostics v1; uncertainty remains NEEDS_REVIEW and never retries.
        known=frozenset("ACCOUNT_MODE_INVALID CALLBACK_DEADLINE CAPACITY_FULL CLOCK_INVALID CONFIG_NOT_CONFIRMED ENDPOINT_DENIED ENTRY_ALREADY_EXISTS ENTRY_CANCEL_RACE ENTRY_PROOF_INVALID EXIT_CANCEL_OUTCOME_UNKNOWN EXIT_OUTCOME_UNKNOWN EXIT_PROOF_INVALID EXIT_RACE EXIT_RESAMPLE FEE_CHANGED FILL_PROOF_INVALID FILL_RESAMPLE FOREIGN_EXPOSURE FOREIGN_PENDING_ORDER HISTORY_INCOMPLETE INTENT_INVALID LEVERAGE_CONFIG_INVALID LEVERAGE_UNSUPPORTED LIFECYCLE_UNSTABLE LIQUIDATION_BEFORE_SL MARGIN_CONFIG_INVALID MARGIN_INSUFFICIENT NOT_CONFIGURED ORIGIN_DENIED OUTCOME_UNKNOWN PARAMETERS_INVALID PROOF_INVALID PROTECTION_OUTCOME_UNKNOWN PROTECTION_PROOF_INVALID REQUEST_FAILED SYMBOL_OCCUPIED".split())
        phases={'VALIDATE':{'_validate_intent'},'PROTECTION':{'_algo_proof','_ensure_algo','_cancel_algo','_cancel_exit_remainder','_exits','_ownership','_inventory','_reconcile_filled'},'PREFLIGHT':{'_preflight','_bracket','_account_config'},'CONFIGURE':{'_configure'},'ENTRY':{'_submit_once','_entry','_cancel_entry_remainder','_cleanup_entry'}}
        found=set();trace=error.__traceback__
        expected=Path(__file__).with_name('order_gateway.py').absolute()
        while trace is not None:
            code=trace.tb_frame.f_code
            if Path(code.co_filename).absolute()==expected:
                found.update(phase for phase,names in phases.items() if code.co_name in names)
            trace=trace.tb_next
        phase=next((value for value in ('VALIDATE','PROTECTION','PREFLIGHT','CONFIGURE','ENTRY') if value in found),None)
        if phase is None:return 'ORDER_OUTCOME_UNKNOWN'
        exchange=getattr(error,'code',None)
        if type(exchange) is int and -999999<=exchange<=999999 and exchange!=0:
            return 'ORDER_UNKNOWN_'+phase+'_C'+str(abs(exchange))
        if isinstance(error,Review):
            text=str(error)
            if text.startswith('BINANCE_ORDER_') and text[14:] in known:
                return text+('_'+phase if text[14:] in {'OUTCOME_UNKNOWN','REQUEST_FAILED','PROOF_INVALID'} else '')
        return 'ORDER_UNKNOWN_'+phase
    def record_gateway_execution_costs(self):
        """Persist proven exit facts after lifecycle commit; never delay a fill for I/O."""
        getter=getattr(self.gateway,'confirmed_execution_observations',None)
        if not callable(getter):return
        try:
            from .dynamic_market import record_execution
            samples=getter()
            for sample in samples:record_execution(self.db,**sample)
            if samples:self.gateway.execution_observation_status='CONFIRMED_EXIT_COSTS_RECORDED'
        except Exception:
            # Cost-history availability is independent from protection status.
            self.gateway.execution_observation_status='CONFIRMED_EXIT_COST_DETAILS_UNAVAILABLE'
    def record_gateway_observation(self,intent_id,candidate_id,result,account,*,preserve_unknown=False):
        row=self.db.execute('SELECT * FROM order_intents WHERE id=?',(intent_id,)).fetchone()
        try:
            intent=self.verified_intent(row)
            if row['candidate_id']!=candidate_id:raise ValueError
            if not isinstance(result,dict) or result.get('source')!='BINANCE_FUTURES':raise ValueError
            state=result['state']
            if state not in ('ENTRY_PENDING','POSITION_PROTECTED','PROTECTION_INCOMPLETE','CLOSED','REJECTED'):raise ValueError
            if result['symbol']!=intent['symbol'] or result['client_order_id']!=intent['client_order_id']:raise ValueError
            if not isinstance(result['order_id'],str) or not re.fullmatch(r'[1-9][0-9]{0,29}',result['order_id']):raise ValueError
            quantity=result['filled_quantity']
            if not isinstance(quantity,str) or not re.fullmatch(r'\d+(?:\.\d+)?',quantity):raise ValueError
            filled=D(quantity)
            if not 0<=filled<=D(intent['entry']['quantity']):raise ValueError
            at=datetime.fromisoformat(result['observed_at'])
            if at.tzinfo is None or not 0<=(datetime.now(timezone.utc)-at).total_seconds()<=120:raise ValueError
            if state=='POSITION_PROTECTED':
                if not filled or result.get('sl_confirmed') is not True or result.get('tp_confirmed') is not True:raise ValueError
                for key in ('sl_order_id','tp_order_id'):
                    if not isinstance(result.get(key),str) or not re.fullmatch(r'[1-9][0-9]{0,29}',result[key]):raise ValueError
                if len({result['order_id'],result['sl_order_id'],result['tp_order_id']})!=3:raise ValueError
            if state=='PROTECTION_INCOMPLETE':
                if not filled or any(type(result.get(k))is not bool for k in ('sl_confirmed','tp_confirmed')):raise ValueError
                if result['sl_confirmed'] and result['tp_confirmed']:raise ValueError
                ids={result['order_id']}
                for flag,key in (('sl_confirmed','sl_order_id'),('tp_confirmed','tp_order_id')):
                    value=result.get(key)
                    if result[flag] and value is None:raise ValueError
                    if value is not None:
                        if type(value)is not str or not re.fullmatch(r'[1-9][0-9]{0,29}',value)or value in ids:raise ValueError
                        ids.add(value)
            if state=='ENTRY_PENDING' and filled>0:raise ValueError
            if state=='REJECTED' and filled>0:raise ValueError
            if state=='CLOSED' and not filled:raise ValueError
            entry_at=datetime.fromisoformat(result['first_fill_at']) if filled else None
            created=datetime.fromisoformat(row['created'])
            if entry_at and (entry_at.tzinfo is None or created.tzinfo is None or not created<=entry_at<=at):raise ValueError
            if state=='CLOSED':
                closed=datetime.fromisoformat(result['closed_at'])
                exit_id=result['exit_order_id']
                if closed.tzinfo is None or not entry_at<=closed<=at:raise ValueError
                if not isinstance(exit_id,str) or not re.fullmatch(r'[1-9][0-9]{0,29}',exit_id) or exit_id==result['order_id']:raise ValueError
            previous=json.loads(row['result']) if row['result'] else None
            if 'closure_source' in result or 'closure_receipt' in result:
                if (state!='CLOSED' or result.get('closure_source')!='EXTERNAL_REDUCE_ONLY'
                    or result.get('sl_confirmed') is not False or result.get('tp_confirmed') is not False
                    or any(result.get(k) is not None for k in ('sl_order_id','tp_order_id'))):raise ValueError
                proof=result['closure_receipt']
                if type(proof)is not dict or set(proof)!={'entry_trades','exit_trades','exit_orders'}:raise ValueError
                if any(type(proof[k])is not list or not 0<len(proof[k])<1000 for k in proof):raise ValueError
                if sum(len(proof[k]) for k in ('entry_trades','exit_trades'))>=1000:raise ValueError
                fields={'id','orderId','symbol','side','positionSide','qty','price','time','commission','commissionAsset','realizedPnl'}
                ids=set();totals={};first=[];last=[]
                for kind,side in (('entry_trades',intent['entry']['side']),('exit_trades',intent['protection']['exit_side'])):
                    for trade in proof[kind]:
                        if type(trade)is not dict or set(trade)!=fields:raise ValueError
                        if trade['symbol']!=intent['symbol'] or trade['side']!=side or trade['positionSide']!='BOTH':raise ValueError
                        for key in ('id','orderId'):
                            if type(trade[key])not in (str,int) or not re.fullmatch(r'[1-9][0-9]{0,29}',str(trade[key])):raise ValueError
                        if str(trade['id'])in ids:raise ValueError
                        ids.add(str(trade['id']))
                        for key in ('qty','price','commission','realizedPnl'):
                            value=trade[key]
                            if type(value)is not str or len(value)>64 or not re.fullmatch(r'-?[0-9]+(?:\.[0-9]+)?',value):raise ValueError
                            if key in ('qty','price') and D(value)<=0:raise ValueError
                        if type(trade['commissionAsset'])is not str or not re.fullmatch(r'[A-Z0-9]{1,20}',trade['commissionAsset']):raise ValueError
                        if type(trade['time'])is not int:raise ValueError
                        stamp=datetime.fromtimestamp(trade['time']/1000,timezone.utc)
                        if not entry_at<=stamp<=closed:raise ValueError
                        oid=str(trade['orderId'])
                        if kind=='entry_trades':
                            if oid!=result['order_id']:raise ValueError
                            first.append(stamp)
                        else:
                            if oid==result['order_id']:raise ValueError
                            last.append((stamp,int(trade['id']),oid))
                        totals[oid]=totals.get(oid,D('0'))+D(trade['qty'])
                if min(first)!=entry_at or max(first)>=min(t[0] for t in last):raise ValueError
                if max(last)[0]!=closed or max(last)[2]!=result['exit_order_id']:raise ValueError
                if totals.pop(result['order_id'])!=filled or sum(totals.values(),D('0'))!=filled:raise ValueError
                orders=set()
                order_fields={'orderId','clientOrderId','symbol','side','positionSide','reduceOnly','closePosition','status','type','origQty','executedQty','time'}
                for order in proof['exit_orders']:
                    if type(order)is not dict or set(order)!=order_fields:raise ValueError
                    oid=str(order['orderId'])
                    if oid in orders or oid not in totals:raise ValueError
                    orders.add(oid)
                    if (order['symbol']!=intent['symbol'] or order['side']!=intent['protection']['exit_side']
                        or order['positionSide']!='BOTH' or order['reduceOnly'] is not True or order['closePosition'] is not False
                        or order['status']!='FILLED' or order['type']not in ('MARKET','LIMIT')
                        or type(order['clientOrderId'])is not str or not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,36}',order['clientOrderId'])
                        or order['clientOrderId'].startswith('hao-')):raise ValueError
                    if any(type(order[k])is not str or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?',order[k]) for k in ('origQty','executedQty')):raise ValueError
                    if D(order['origQty'])!=totals[oid] or D(order['executedQty'])!=totals[oid]:raise ValueError
                    times=[t['time'] for t in proof['exit_trades'] if str(t['orderId'])==oid]
                    if type(order['time'])is not int or not max(t['time'] for t in proof['entry_trades'])<order['time']<=min(times):raise ValueError
                if orders!=set(totals):raise ValueError
                # Exchange receipts cannot resolve two local claimants. Keep
                # unresolved/overlapping owners reviewable rather than assigning
                # a single external close to more than one financial intent.
                def verify_external_owners():
                    for other in self.db.execute('SELECT * FROM order_intents WHERE symbol=? AND id!=?',(intent['symbol'],intent_id)):
                        if other['state']=='REJECTED':continue
                        if other['state']!='CLOSED' or not other['result']:raise ValueError
                        prior=json.loads(other['result'])
                        if prior['order_id']==result['order_id'] or prior['client_order_id']==intent['client_order_id']:raise ValueError
                        claimed={prior['exit_order_id']}|{str(t['orderId']) for t in prior.get('closure_receipt',{}).get('exit_trades',[])}
                        if orders & claimed:raise ValueError
                        a=datetime.fromisoformat(prior['first_fill_at']);b=datetime.fromisoformat(prior['closed_at'])
                        if a<=closed and entry_at<=b:raise ValueError
                verify_external_owners()
            if previous and previous['state']=='CLOSED' and ('closure_source'in previous or 'closure_source'in result):
                if any(previous.get(k)!=result.get(k) for k in ('closure_source','closure_receipt','closed_at','exit_order_id','filled_quantity')):raise ValueError
            if previous:
                transitions={'ENTRY_PENDING':('ENTRY_PENDING','POSITION_PROTECTED','PROTECTION_INCOMPLETE','CLOSED','REJECTED'),
                    'POSITION_PROTECTED':('POSITION_PROTECTED','PROTECTION_INCOMPLETE','CLOSED'),
                    'PROTECTION_INCOMPLETE':('PROTECTION_INCOMPLETE','POSITION_PROTECTED','CLOSED'),
                    'CLOSED':('CLOSED',),'REJECTED':('REJECTED',)}
                if state not in transitions[previous['state']] or result['order_id']!=previous['order_id']:raise ValueError
                if filled<D(previous['filled_quantity']) or at<datetime.fromisoformat(previous['observed_at']):raise ValueError
                if D(previous['filled_quantity']) and entry_at!=datetime.fromisoformat(previous['first_fill_at']):raise ValueError
            for kind in ('sl','tp'):
                code=result.get(kind+'_failure_code')
                if code is not None and (type(code)is not str or not re.fullmatch(r'[A-Z][A-Z0-9_]{0,119}',code)):raise ValueError
                exchange=result.get(kind+'_exchange_code')
                if exchange is not None and (type(exchange)is not int or abs(exchange)>1000000):raise ValueError
            metrics=('accepted_at','fill_detected_at','sl_submitted_at','tp_submitted_at','sl_confirmed_at','tp_confirmed_at')
            parsed={}
            for key in metrics:
                if key not in result:continue
                stamp_time=datetime.fromisoformat(result[key])
                if stamp_time.tzinfo is None or stamp_time>at:raise ValueError
                parsed[key]=stamp_time
            for kind in ('sl','tp'):
                sent=parsed.get(kind+'_submitted_at');ack=parsed.get(kind+'_confirmed_at')
                if sent is not None and ack is not None and ack<sent:raise ValueError
            # Cache only the explicit verified-observation fields, never raw
            # Binance envelopes, URLs, headers, credentials, or adapter prose.
            allowed=('source','state','symbol','client_order_id','order_id','filled_quantity',
                     'observed_at','first_fill_at','sl_confirmed','tp_confirmed','sl_order_id','tp_order_id',
                     'exit_order_id','closed_at','accepted_at','fill_detected_at',
                     'sl_submitted_at','tp_submitted_at','sl_confirmed_at','tp_confirmed_at',
                     'sl_failure_code','tp_failure_code','sl_exchange_code','tp_exchange_code',
                     'closure_source','closure_receipt')
            recorded={key:result[key] for key in allowed if key in result}
            entry_day=entry_at.astimezone(ZoneInfo('Asia/Bangkok')).date().isoformat() if filled else None
            receipt=self.db.execute('SELECT * FROM robot_entry_receipts WHERE id=?',(intent['client_order_id'],)).fetchone()
            if receipt and (not filled or receipt['symbol']!=intent['symbol'] or receipt['entry_day']!=entry_day or
                datetime.fromisoformat(receipt['confirmed_at'])!=entry_at):raise ValueError
        except Exception:
            if preserve_unknown:return self.store.report('NEEDS_REVIEW',account,row['failure_code'] or 'ORDER_OUTCOME_UNKNOWN')
            return self.mark_unknown(intent_id,candidate_id,account)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            if result.get('closure_source')=='EXTERNAL_REDUCE_ONLY':
                verify_external_owners()  # Repeat under the financial write lock.
            self.db.execute('UPDATE order_intents SET state=?,result=?,failure_code=NULL,updated=? WHERE id=?',
                (state,json.dumps(recorded),now(),intent_id))
            self.db.execute('UPDATE robot_candidates SET status=?,failure_code=NULL WHERE id=?',(state,candidate_id))
            if filled:
                self.db.execute('INSERT OR IGNORE INTO robot_entry_receipts VALUES(?,?,?,?)',
                    (intent['client_order_id'],intent['symbol'],entry_day,result['first_fill_at']))
                self.store.record_protection_observation(recorded)
            self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
        self.record_gateway_execution_costs()
        if account is None:return self.store.report(state)
        account=dict(account,bot_entries_today=self.store.entries(day()))
        account['available_slots']=self.execution_slots(account,day())
        return self.store.report(state,account)
    def gateway_allowed(self):return not (self.stopping and self.stopping.is_set()) and self.store.settings()['robot_on']
    def allowed(self,today):return self.gateway_allowed() and day()==today
    def pause_reason(self):
        if self.stopping and self.stopping.is_set():return 'ROBOT_STOPPING'
        return 'ROBOT_OFF' if not self.store.settings()['robot_on'] else 'ROBOT_DAY_CHANGED'
    def provider_pause_reason(self,error,today):
        if not self.allowed(today):return self.pause_reason()
        reason=str(error)
        if reason in ('LOGIN_REQUIRED','LOGIN_IN_PROGRESS','CHALLENGE_REQUIRED','BUSY','UNAVAILABLE'):
            return 'NEUROBRO_'+reason
        if reason=='RESEARCH_PAUSED':return 'NEUROBRO_RESEARCH_PAUSED'
        if reason in ('NEUROBRO_LOGIN_REQUIRED','NEUROBRO_LOGIN_IN_PROGRESS',
                'NEUROBRO_CHALLENGE_REQUIRED','NEUROBRO_BUSY','NEUROBRO_UNAVAILABLE',
                'NEUROBRO_BROWSER_NOT_CONFIGURED'):
            return reason
        return self.pause_reason()
    def _tick(self):
        if not self.store.settings()['robot_on']:return self.store.report('OFF',wait_reason='ROBOT_OFF')
        if self.stopping and self.stopping.is_set():return self.store.report('WAITING',wait_reason='ROBOT_STOPPING')
        today=day();account=account_state(self.account_factory(),self.store,today)
        self.store.report_account(account)
        if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        advanced=__import__('agent.native_pending_review', fromlist=('review_then_advance',)).review_then_advance(self, account, today)
        # An absent order adapter does not stop analyzing the rest of an already
        # screened batch or replacing actual HOLD decisions. Unknown order or
        # provider outcomes still stop the pipeline immediately.
        blocked=advanced if advanced is not None and advanced['bot_status']=='EXECUTION_BLOCKED' else None
        if advanced is not None and blocked is None:return advanced
        settled=self.settle_previous_research(today,account)
        if settled is not None:return settled
        available=self.execution_slots(account,today)
        if not available:return blocked or self.store.report('WAITING',account,wait_reason='ROBOT_CAPACITY_FULL')
        from .screening_response_recovery import resume_uncertain_screening
        recovered_screening=resume_uncertain_screening(self,today,account)
        if recovered_screening is not None:return recovered_screening
        recovered=self.recover_invalid_screening(today,account)
        if recovered is not None:return recovered
        # Reconcile the already posted reply without another provider Send.
        from .analysis_response_recovery import resume_uncertain_analysis
        recovered_analysis=resume_uncertain_analysis(self,today,account)
        if recovered_analysis is not None:return recovered_analysis
        # An interrupted paid request cannot be automatically replayed under a new ID.
        if self.unresolved_research():
            return self.store.report('REJECTED',account,'ROBOT_REQUEST_NEEDS_REVIEW')
        self.neuro.require_key() # Configuration failure claims no paid operation.
        prefix=today+':robot-v9:'
        cycle=prefix+str(self.store.entries(today))
        old=self.db.execute('SELECT * FROM robot_cycles WHERE id=?',(cycle,)).fetchone()
        if not old or old['state']!='NEEDS_REVIEW':
            # A first fill changes the epoch. Finish older paid queues first,
            # including COMPLETE rows written by the previous capacity bug.
            # Exhausted budgets/HOLD rounds are never reopened here.
            prior=list(self.db.execute("SELECT * FROM robot_cycles WHERE day=? AND state IN ('ACTIVE','COMPLETE') AND id LIKE ? ORDER BY entry_epoch,rowid",(today,prefix+'%')))
            for row in prior:
                if self.unfinished_cycle(row):
                    old=row;cycle=row['id'];break
            if not old:
                old=next((row for row in prior if row['state']=='ACTIVE'),None)
                if old:cycle=old['id']
        if not old:
            if self.db.execute("SELECT 1 FROM robot_candidates WHERE status IN ('READY_FOR_EXECUTION','EXECUTION_BLOCKED','NEEDS_REVIEW') LIMIT 1").fetchone():return self.store.report('WAITING',account,wait_reason='ROBOT_CYCLE_COMPLETE')
            if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
            data=dict(target=available,queue=[],seen=[],screen=-1,replacements=0,round_symbols=[])
            self.db.execute('INSERT INTO robot_cycles VALUES(?,?,?,?,?)',(cycle,today,self.store.entries(today),'ACTIVE',json.dumps(data)))
        else:
            data=json.loads(old['data'])
            if old['state']=='NEEDS_REVIEW':return self.store.report('REJECTED',account,'ROBOT_REQUEST_NEEDS_REVIEW')
            if old['state']=='COMPLETE' and self.unfinished_cycle(old):self.save_cycle(cycle,data)
        results=self.store.results(cycle)
        ready=sum(r['status'] in ('READY_FOR_EXECUTION','EXECUTION_BLOCKED','ENTRY_PENDING','POSITION_PROTECTED','PROTECTION_INCOMPLETE','CLOSED') for r in results)
        unsent=self.db.execute("SELECT symbol FROM robot_candidates WHERE status IN ('READY_FOR_EXECUTION','EXECUTION_BLOCKED')")
        ready_unexposed=sum(r['symbol'] not in self.exposed_symbols(account) for r in unsent)
        technical=sum(r['status']=='REJECTED' and not self.replaceable_result(r) for r in results)
        # Other rejected research opportunities use budget, not a live account slot.
        # Ready intents reserve current free slots; the original target stays fixed.
        # A matching running position already occupies its real account slot.
        budget=self.research_budget(data,results)
        if budget<=0:
            self.save_cycle(cycle,data,'COMPLETE')
            return blocked or self.store.report('WAITING' if ready else 'REJECTED',account,wait_reason='ROBOT_CYCLE_COMPLETE')
        remaining=min(available-ready_unexposed,budget)
        if remaining<=0:
            self.save_cycle(cycle,data)
            return blocked or self.store.report('WAITING',account,wait_reason='ROBOT_CAPACITY_FULL')
        if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        if data['queue']:
            symbol=data['queue'][0]
            operation=cycle+':'+VERSION+':'+symbol
            unstarted=not any(self.db.execute('SELECT 1 FROM '+table+' WHERE '+key+'=?',(operation,)).fetchone()
                for table,key in (('api_requests','operation'),('robot_jobs','operation'),
                    ('robot_candidates','id'),('order_intents','candidate_id')))
            if unstarted:
                from agent.native_pending_review import screening_day_exclusions
                if symbol in screening_day_exclusions(self,today):
                    return self.reject_queued_symbol(cycle,data,symbol,account,'ROBOT_DAY_EXCLUDED')
            if symbol in self.exposed_symbols(account):
                # Account conflicts are technical rejections, never replacement triggers.
                return self.reject_queued_symbol(cycle,data,symbol,account,'ROBOT_SYMBOL_EXPOSED')
            return self.analyze(cycle,data,symbol,account,today)
        initial=data['screen']==-1
        # HOLD and replaceable local rejections request other unseen coins while capacity remains.
        # Only the latest round triggers screening; other failures consume budget.
        replaceable=self.replacement_count(data,results,cycle)
        if not initial and not replaceable:
            self.save_cycle(cycle,data,'COMPLETE')
            return blocked or self.store.report('REJECTED' if technical else 'INSUFFICIENT_ACTIONABLE_SETUPS',account,wait_reason='ROBOT_CYCLE_COMPLETE')
        # A proved replacement trigger searches the actual remaining capacity;
        # a prior temporarily unknown answer does not hide another free slot.
        return self.screen(cycle,data,remaining,account,today,initial)
    def claim(self,operation,cycle,kind,symbol,today,target=None,*,data=None,context=None):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            if not self.allowed(today):self.db.execute('ROLLBACK');return False
            witness=self.context_witness(context,symbol) if kind=='ANALYSIS' else None
            self.db.execute('INSERT INTO robot_jobs VALUES(?,?,?,?,?,?)',(operation,cycle,kind,symbol,'PENDING',target))
            if witness is not None:
                if not isinstance(data,dict) or not data['queue'] or data['queue'][0]!=symbol:raise Review('ROBOT_REQUEST_NEEDS_REVIEW')
                data.setdefault('analysis_contexts',{})[operation]=witness
                self.save_cycle(cycle,data)
            self.db.execute('COMMIT');return True
        except BaseException:self.db.execute('ROLLBACK');raise
    def unclaim_unsent_research(self,operation):
        # Called only when no provider request was sent for this local claim.
        self.db.execute("DELETE FROM robot_jobs WHERE operation=? AND state='PENDING' AND NOT EXISTS (SELECT 1 FROM api_requests WHERE operation=?)",(operation,operation))
    def screen(self,cycle,data,count,account,today,initial):
        if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        from agent.native_pending_review import screening_day_exclusions
        day_exclusions=screening_day_exclusions(self,today)
        catalog=self.market.catalog();prompt,schema=screening_contract(count)
        if not initial:prompt=REPLACEMENT_SCREENING.format(count=count)
        index=data['screen']+1;operation=cycle+':screening:'+str(index)+':'+str(count)
        # A paid response received before a crash is drained without rebuilding
        # its historical request body or sending another provider request.
        matching=list(self.db.execute('SELECT operation FROM robot_jobs WHERE cycle=? AND kind=? AND operation IN (?,?)',
            (cycle,'SCREENING',cycle+':screening:'+str(index)+':1',cycle+':screening:'+str(index)+':2')))
        if len(matching)>1:return self.store.report('REJECTED',account,'ROBOT_REQUEST_NEEDS_REVIEW')
        if matching:
            operation=matching[0]['operation'];count=int(operation.rsplit(':',1)[1]);_,schema=screening_contract(count)
        try:cached=self.completed_research(operation,cycle,'SCREENING',None)
        except Exception:return self.store.report('REJECTED',account,'ROBOT_REQUEST_NEEDS_REVIEW')
        if not cached and not self.claim(operation,cycle,'SCREENING',None,today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        self.store.report('SCREENING',account)
        if not self.allowed(today):
            self.unclaim_unsent_research(operation)
            return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        try:
            # A previously refused selection did not see the private admission
            # rules. Give the next natural replacement the positively eligible
            # catalog; leave history, capacity, and trade checks untouched.
            previous_due=data.get('replacement_due')
            previous=None
            if not initial and type(previous_due) is int and previous_due in (1,2):
                predecessor=cycle+':screening:'+str(data['screen'])+':'+str(previous_due)
                previous=self.db.execute('SELECT 1 FROM api_requests WHERE operation=? '
                    "AND state='RECEIVED_INELIGIBLE_NOT_EXECUTED' AND failure_code IN "
                    "('INVALID_SCREENING_SYMBOL','NEUROBRO_JSON_SUMMARY_INVALID','NEUROBRO_INPUT_UNREADABLE')",
                    (predecessor,)).fetchone()
            context=None if initial else screening_replacement_context(count,
                set(data['seen'])|day_exclusions|self.exposed_symbols(account),account,
                research_catalog=catalog if previous is not None else None)
            value=(self.completed_value(cached,lambda v:selections(v,catalog,count)) if cached else
                self.neuro.ask(operation,prompt,schema,lambda v:selections(v,catalog,count),context,catalog=catalog,
                    continue_if=lambda:self.allowed(today)))
            coins=selections(value,catalog,count)
            from .screening_response_recovery import completed_screening_market_hold
            if completed_screening_market_hold(self.db,operation):
                # Preserve accepted custody; the ordinary next tick performs
                # NO-SEND Mini/receipt reconciliation before replacing HOLDs.
                return self.store.report('WAITING',account,wait_reason='SCREENING_HOLD_RECONCILING')
            data['screen']=index
            if not initial:data['replacements']+=1
            exposed=self.exposed_symbols(account)
            eligible=[s for s in coins if s not in data['seen'] and s not in day_exclusions and s not in exposed]
            rejected=[s for s in coins if s not in eligible]
            for symbol in rejected:
                if symbol not in data['seen']:data['seen'].append(symbol)
            data['queue']=eligible
            data['round_symbols']=eligible
            data.pop('replacement_due',None)
            self.db.execute('BEGIN IMMEDIATE')
            self.save_cycle(cycle,data,'ACTIVE')
            self.db.execute("UPDATE robot_jobs SET state='COMPLETE' WHERE operation=?",(operation,))
            self.db.execute('COMMIT')
            return self.store.report('WAITING',account,wait_reason='SCREENING_COMPLETE_ANALYSIS_PENDING' if eligible else 'SCREENING_NO_ELIGIBLE_SYMBOLS')
        except ResearchPaused as error:
            self.unclaim_unsent_research(operation)
            return self.store.report('WAITING',account,wait_reason=self.provider_pause_reason(error,today))
        except Exception as error:
            if self.db.in_transaction:self.db.execute('ROLLBACK')
            if cached and str(error)=='STALE_MARKET_CONTEXT':
                self.db.execute("UPDATE robot_jobs SET state='COMPLETE' WHERE operation=?",(operation,))
                data['screen']=index
                if not initial:data['replacements']+=1
                data['queue']=[];data['round_symbols']=[]
                self.save_cycle(cycle,data,'COMPLETE')
                return self.store.report('REJECTED',account,'STALE_MARKET_CONTEXT')
            self.db.execute("UPDATE robot_jobs SET state='NEEDS_REVIEW' WHERE operation=?",(operation,))
            self.save_cycle(cycle,data,'NEEDS_REVIEW')
            return self.store.report('REJECTED',account,'SCREENING_NEEDS_REVIEW')
    def analyze(self,cycle,data,symbol,account,today):
        if not self.allowed(today):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        operation=cycle+':'+VERSION+':'+symbol
        try:cached=self.completed_research(operation,cycle,'ANALYSIS',symbol)
        except Exception:return self.store.report('REJECTED',account,'ROBOT_REQUEST_NEEDS_REVIEW')
        presend_retry=getattr(self.neuro,'analysis_presend_retry',None)
        retry=presend_retry(operation) if not cached and callable(presend_retry) else None
        if retry is not None:
            return self.store.report('WAITING',account,wait_reason='ANALYSIS_PRESEND_UNAVAILABLE',
                analysis_retry=retry)
        target=cached[1]['risk_target'] if cached else self.store.settings()['risk_target_usdt']
        policy=request_policy(self.db,operation) if cached else self.new_setup_policy
        # Symbol catalog/rules/context are read before the paid call, never guessed.
        try:
            catalog=self.market.catalog()
        except ResearchReadPaused:raise
        except Exception:return self.store.report('REJECTED',account,'MARKET_DATA_UNAVAILABLE')
        if symbol not in catalog:
            return self.reject_queued_symbol(cycle,data,symbol,account,'INVALID_SCREENING_SYMBOL')
        try:
            context,rules=analysis_context(self.market,symbol,target,self.account_factory(),policy=policy,db=self.db)
        except ResearchReadPaused:raise
        except Exception:
            return self.store.report('REJECTED',account,'MARKET_DATA_UNAVAILABLE')
        if not cached and not self.claim(operation,cycle,'ANALYSIS',symbol,today,target,data=data,context=context):return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        self.store.report('ANALYZING',account)
        if not self.allowed(today):
            self.unclaim_unsent_research(operation)
            return self.store.report('WAITING',account,wait_reason=self.pause_reason())
        plan=None;state='REJECTED';reason=None;unknown=False
        try:
            validate=lambda v:setup(v,symbol,require_declared_rr=False,require_gross_rr=False)
            value=(self.completed_value(cached,validate) if cached else
                self.neuro.ask(operation,ANALYSIS,SETUP_SCHEMA_V4 if policy else SETUP_SCHEMA,validate,context,
                    continue_if=lambda:self.allowed(today)))
            if policy==DYNAMIC_RISK_MODEL:
                # Even HOLD must be a current, hash-bound market decision;
                # unreadable/stale attachments are technical failures.
                completed_decision_fresh(self.db,operation,self.market,symbol,
                    refresh=self.allowed(today),current_context=context)
            signal=setup(value,symbol,require_declared_rr=policy!=DYNAMIC_RISK_MODEL,require_gross_rr=policy!=DYNAMIC_RISK_MODEL)
            if signal.side=='HOLD':state='HOLD'
            elif symbol in MANUAL_ONLY_SYMBOLS:
                # Attach and record Neurobro's genuine decision, but never
                # create a sized plan or an intent for an execution-only ban.
                reason='ROBOT_MANUAL_ONLY_ANALYSIS_COMPLETE'
            else:
                self.store.report('VALIDATING',account)
                if policy!=DYNAMIC_RISK_MODEL:self.market.fresh(context,symbol)
                # A received response must be journaled even after OFF. Finish
                # local validation with the rules already read; start no GET.
                if self.allowed(today):
                    try:_,refreshed=analysis_context(self.market,symbol,target,self.account_factory(),policy=policy,db=self.db)
                    except ResearchReadPaused:pass
                    else:rules=refreshed
                # The research claim remains immutable source evidence. A new
                # executable plan uses the owner's latest saved risk, after
                # provider/fee reads and immediately before local sizing.
                target=self.store.settings()['risk_target_usdt']
                plan=risk_check(signal,rules,target,risk_model=policy or RISK_MODEL,
                    reward_risk_policy=DYNAMIC_REWARD_RISK_POLICY if policy else NORMALIZED_REWARD_RISK_POLICY);plan['risk_target_usdt']=target
                # The WEB reply owns final prices. A fresh fee/tick change must
                # not silently replace a TP already confirmed in that dialogue.
                if policy!=DYNAMIC_RISK_MODEL and D(plan['tp'])!=signal.tp:raise Review('ORDER_COSTS_CHANGED')
                # New Binance TP/SL use the requested Last Price trigger.
                # Historical plans remain immutable and retain their own trigger.
                plan['protection_working_type']='CONTRACT_PRICE'
                plan['sizing_rules']=serialize_rules(rules)
                preflight(plan,rules,target);stamp(self.db,plan,operation);verify(self.db,plan,operation)
                state='READY_FOR_EXECUTION'
        except ResearchPaused as error:
            self.unclaim_unsent_research(operation)
            retry=presend_retry(operation) if self.allowed(today) and callable(presend_retry) else None
            if retry is not None:
                return self.store.report('WAITING',account,wait_reason='ANALYSIS_PRESEND_UNAVAILABLE',
                    analysis_retry=retry)
            return self.store.report('WAITING',account,wait_reason=self.provider_pause_reason(error,today))
        except Exception as error:
            reason=validation_code(error)
            row=self.db.execute('SELECT state,failure_code FROM api_requests WHERE operation=?',(operation,)).fetchone()
            request_rejected=bool(row and row['state']=='REJECTED_REQUEST_VALIDATION' and row['failure_code']=='HTTP_422')
            local_rejected=not row and reason in ('NEUROAPI_REQUEST_LIMIT_EXCEEDED','NEUROBRO_BROWSER_REQUEST_TOO_LARGE','NEUROBRO_BROWSER_REQUEST_INVALID')
            unknown=not (row and row['state']=='COMPLETE' or request_rejected or local_rejected)
            if row and row[0]=='COMPLETE':self.neuro.record_validation(operation,error)
            plan=None
        data['queue'].pop(0);data['seen'].append(symbol)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            from .analysis_response_recovery import record_analysis_candidate
            record_analysis_candidate(self.db,(operation,cycle,symbol,state,json.dumps(plan) if plan else None,reason))
            self.save_cycle(cycle,data,'NEEDS_REVIEW' if unknown else 'ACTIVE')
            job_state='NEEDS_REVIEW' if unknown else 'REQUEST_REJECTED' if state=='REJECTED' and reason in ('HTTP_422','NEUROAPI_REQUEST_LIMIT_EXCEEDED','NEUROBRO_BROWSER_REQUEST_TOO_LARGE','NEUROBRO_BROWSER_REQUEST_INVALID') else 'COMPLETE'
            self.db.execute('UPDATE robot_jobs SET state=? WHERE operation=?',(job_state,operation))
            self.db.execute('COMMIT')
        except BaseException:self.db.execute('ROLLBACK');raise
        return self.store.report(state,account,reason)
