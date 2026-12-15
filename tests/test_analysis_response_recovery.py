"""Read-only reconnect/restart recovery against the actual native recorder.

No browser, model, live account or order transport is used.
"""
import copy
from datetime import datetime,timezone
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from worker.core import Review,D,DYNAMIC_RISK_MODEL
from worker.neuroapi import SETUP_SCHEMA_V4
from worker.analysis_response_recovery import (KIND,NATIVE_SOURCE,TERMINAL,REASON,
    wire,sha,digest,validate_observation,recover_received_analysis,record_analysis_candidate,
    received_nonexecuted,resume_uncertain_analysis,UNKNOWN_TERMINAL)
from agent.native_analysis_receipt import persist_review,read_reviews
from tests.test_agent_closed_candles_200 import native_context_200
from tests.test_screening_response_recovery import native_module

ROOT=Path(__file__).resolve().parents[1]
# Keep ordinary successful material in one actual Binance closed-bar window;
# explicit rollover cases below cross12:15.
NOW=datetime(2026,11,5,12,10,tzinfo=timezone.utc).timestamp()
DAY='2026-11-05';CYCLE=DAY+':robot-v9:0';OP=CYCLE+':analysis-v9:BTCUSDT'


def utc(epoch):return datetime.fromtimestamp(epoch,timezone.utc).isoformat()


class AnalysisResponseRecoveryTests(unittest.TestCase):
    def setUp(self):
        from worker import neuroapi
        self.old_canonical=neuroapi.canonical_output
        self.old={name:sys.modules.get(name) for name in ('worker.research_provider','worker.neurobrowser')}
        with patch('worker.owner_source_protocol.load_owner_release_cutoff',return_value='2026-11-04T00:00:00Z'):
            self.source=native_module('worker.research_provider',ROOT/'vps_native/worker/research_provider.py')
        self.native=native_module('worker.neurobrowser',ROOT/'vps_native/worker/neurobrowser.py')
        self.addCleanup(self.restore)
        self.db=sqlite3.connect(':memory:',isolation_level=None);self.db.row_factory=sqlite3.Row
        self.addCleanup(self.db.close);self.source.ensure_journal(self.db)
        self.db.executescript('''CREATE TABLE robot_cycles(id TEXT PRIMARY KEY,day TEXT,entry_epoch INTEGER,state TEXT,data TEXT);
        CREATE TABLE robot_jobs(operation TEXT PRIMARY KEY,cycle TEXT,kind TEXT,symbol TEXT,state TEXT,risk_target TEXT);
        CREATE TABLE robot_settings(id INTEGER PRIMARY KEY,enabled INTEGER,risk TEXT);
        INSERT INTO robot_settings VALUES(1,1,'5');
        CREATE TABLE robot_candidates(id TEXT PRIMARY KEY,cycle TEXT,symbol TEXT,status TEXT,plan TEXT,failure_code TEXT);
        CREATE TABLE order_intents(id TEXT PRIMARY KEY,candidate_id TEXT,symbol TEXT,state TEXT,payload TEXT);
        INSERT INTO order_intents VALUES('old-manual','old-manual','ETHUSDT','CLOSED','accepted immutable payload');''')
        self.provider=object.__new__(self.native.NeuroBrowser);self.provider.db=self.db
        self.provider.chart_max_age=180;self.provider.transport=self.forbid
        self.context=native_context_200(NOW-100)
        self.context['risk_constraints']={'risk_model':DYNAMIC_RISK_MODEL}
        self.body,serialized,self.request_hash=self.source.request_body(OP,'Prompt analisis pemilik — terbaru',SETUP_SCHEMA_V4,self.context)
        self.payload={**self.body,'request_sha256':self.request_hash};self.created=NOW-90
        self.data=dict(target=2,queue=['ETHUSDT'],seen=['BTCUSDT'],screen=0,replacements=0,round_symbols=['BTCUSDT','ETHUSDT'])
        self.db.execute('INSERT INTO robot_cycles VALUES(?,?,?,?,?)',(CYCLE,DAY,0,'NEEDS_REVIEW',json.dumps(self.data)))
        self.db.execute('INSERT INTO robot_jobs VALUES(?,?,?,?,?,?)',(OP,CYCLE,'ANALYSIS','BTCUSDT','NEEDS_REVIEW','5'))
        self.db.execute('INSERT INTO api_requests VALUES(?,?,?,?,?,?,?,?)',(OP,None,self.request_hash,'NEEDS_REVIEW',self.created,1,None,'NEUROBRO_BROWSER_OUTCOME_UNKNOWN'))
        self.db.execute('INSERT INTO research_browser_requests VALUES(?,?,?,?,?,?)',(OP,self.source.BROWSER_PROVIDER,self.source.BROWSER_CONTRACT,self.request_hash,self.body['marker'],serialized))
        self.db.execute('INSERT INTO robot_candidates VALUES(?,?,?,?,?,?)',(OP,CYCLE,'BTCUSDT','REJECTED',None,'NEUROBRO_BROWSER_OUTCOME_UNKNOWN'))
        self.root=tempfile.TemporaryDirectory();self.addCleanup(self.root.cleanup)
        Path(self.root.name).chmod(0o700)
        self.envelope=self.fixture()

    def restore(self):
        from worker import neuroapi
        neuroapi.canonical_output=self.old_canonical
        for name,value in self.old.items():
            if value is None:sys.modules.pop(name,None)
            else:sys.modules[name]=value
    def forbid(self,*args,**kwargs):raise AssertionError('Must not send/upload/model/order')
    def row(self,table):return dict(self.db.execute('SELECT * FROM '+table+' WHERE '+('id' if table in ('robot_cycles','robot_candidates') else 'operation')+'=?',(CYCLE if table=='robot_cycles' else OP,)).fetchone())
    def seal(self,envelope):
        proof=envelope['observation'];raw=wire(proof)
        envelope.update(observation_sha256=sha(raw),observation_bytes=len(raw.encode()))
        return envelope
    def missing_prompt(self):
        from agent.native_analysis_material import KIND as MATERIAL_KIND
        envelope=copy.deepcopy(self.envelope);proof=envelope['observation']
        charts=proof['receipt_files']['native.intent.json']['value']['followup_chart_evidence']
        symbol=self.payload['context']['symbol']
        names=[self.payload['marker']+'-'+item['timeframe']+'-'+item['sha256'][:12]+'.png' for item in charts]
        csv=[dict(symbol=symbol,timeframe=tf,name=symbol+'_'+tf+'_200_closed_'+letter*8+'.csv',
            mimeType='text/csv',closed_count=200,timestamp_unit='UNIX_MILLISECONDS_UTC',
            sha256=letter*64,series_sha256='a'*64,source_candles_sha256='b'*64,bytes=2000)
            for tf,letter in (('15m','c'),('1h','d'))]
        cache=proof['rendered_prompt_receipt']
        material=dict(schema_version=1,kind=MATERIAL_KIND,state='PREPARED_NOT_SUBMITTED',
            send_attempted=False,operation=OP,request_sha256=self.request_hash,marker=self.payload['marker'],
            symbol=symbol,observed_at=NOW-50,context_sha256=digest(self.context),
            material_payload_sha256=digest(self.payload),original_request_matches_material=True,
            rendered_prompt_sha256=cache['rendered_sha256'],chart_evidence=charts,csv_receipts=csv,
            attachment_names=names+[item['name'] for item in csv],closed_candles_per_timeframe=200,
            closed_candles_total=400,running_candles_separate=True,preview_verified=True)
        proof.update(observed_at=NOW+1000,finished_at=NOW+1010,rows=[],row_offset=None,file_tiles=[],
            room_initial_state='SENT',session_observation={'reason':'CONNECTED'},
            history_restore_attempted=True,history_restored=True,receipt_files={},review_receipts=[],
            analysis_history_absence=dict(rows_count=140,rows_sha256='f'*64,marker_mentions=0),
            operation_scope=dict(reason='INITIAL_PROMPT_NOT_UNIQUE',verified=False,
                initial_user=None,latest_user=None,reply_row=None,unmatched_intents=[]),
            prepared_materials=[dict(value=material,sha256=digest(material),bytes=len(wire(material,ascii=True).encode()))])
        proof['room']['anchors']=['1'*64,'2'*64]
        proof['room_witness'].update(journal_url_matches=True,same_loaded_room_verified=False,
            initial_analysis_user_rows=[],followup_user_rows=[])
        key=digest(dict(operation=OP,request_sha256=self.request_hash))[:16]
        envelope.update(capture_name=f'received-analysis-observation-{key}-'+envelope['capture_sha256']+'.json',
            row_count=140,last_loaded_row_role='assistant',last_loaded_reply_complete=True)
        return self.seal(envelope)

    def posted_terminal(self):
        from agent.native_analysis_terminal import KIND as TERMINAL_KIND,TERMINAL_UI
        from agent.native_daily_room import identities
        from agent.native_received_screening import RETURN_FAILURE_KIND,RETURN_FAILURE_PRODUCER,ANALYSIS_HOLD_RETURN_FAILURE_HOOK
        envelope=self.missing_prompt();proof=envelope['observation']
        proof.pop('analysis_history_absence')
        names=proof['prepared_materials'][0]['value']['attachment_names']
        row=dict(self.envelope['observation']['rows'][0],id='posted-research',attachments=names)
        proof.update(rows=[row],row_offset=2,history_restore_attempted=False,history_restored=False,
            operation_scope=dict(verified=True,initial_user=0,latest_user=0,user_rows=[0],
                reply_row=None,reply_complete=False,unmatched_intents=[],reason=None),
            file_tiles=[dict(self.envelope['observation']['file_tiles'][0],global_row=2)])
        proof['room_witness'].update(same_loaded_room_verified=True,initial_analysis_user_rows=[0])
        outer=[dict(file='/app/agent/native_browser_hook.py',function='_ask',line=1074),
            dict(file='/app/browser_runtime/dom.py',function='ask',line=544)]
        inner=[dict(file='/app/browser_runtime/dom.py',function='ask',line=537)]
        returned=dict(schema_version=1,operation=OP,request_sha256=self.request_hash,
            phase='INITIAL',accepted_reply_sha256=None,followup_intent_sha256=[],
            clock=1901,deadline=1900,at=self.created+901,chain=[
                {'class':'OutcomeUnknown','reason':None,'frames':frames,
                    'message_sha256':sha(''),'message_characters':0}
                for frames in (outer,inner)])
        proof['analysis_ended_return']=dict(kind=RETURN_FAILURE_KIND,
            name='native-return-failure-'+self.request_hash+'.json',
            producer_source_sha256=RETURN_FAILURE_PRODUCER,hook_source_sha256=ANALYSIS_HOLD_RETURN_FAILURE_HOOK,
            value=returned,sha256=digest(returned),bytes=len(wire(returned,ascii=True).encode()))
        room=proof['room']
        rendered_sha=proof['rendered_prompt_receipt']['rendered_sha256']
        proof['analysis_posted_terminal']=dict(kind=TERMINAL_KIND,operation=OP,
            request_sha256=self.request_hash,room={key:room[key] for key in ('day','room_id','url')},
            observed_at=proof['observed_at'],row_identities=room['anchors']+identities([row]),
            rendered_prompt_sha256=rendered_sha,terminal_ui=dict(kind=TERMINAL_UI,prompt_sha256=rendered_sha))
        envelope.update(row_count=3,last_loaded_row_role='user',last_loaded_reply_complete=None)
        return self.seal(envelope)

    def test_expired_posted_analysis_keeps_unknown_reply_and_rejects_late_callback(self):
        envelope=self.posted_terminal()
        old=self.row('api_requests');request=self.row('research_browser_requests')
        self.data.update(queue=[],target=1,round_symbols=['BTCUSDT'])
        self.db.execute('UPDATE robot_cycles SET data=?',(json.dumps(self.data),))
        module,coordinator=self.coordinator();coordinator.neuro.require_key=lambda:None
        self.provider.observe_received_analysis=lambda operation:envelope
        coordinator.screen=self.forbid
        with patch.object(module,'day',return_value=DAY),patch.object(module.time,'time',return_value=NOW+1011), \
                patch.object(module,'account_state',return_value={}),patch('agent.native_pending_review.review_then_advance',return_value=None):
            self.assertEqual(coordinator._tick()['wait_reason'],'ANALYSIS_UNKNOWN_REPLACEMENT_PENDING')
            with patch.object(module.top50_screening,'step',return_value={'next':'TOP50'}) as ranked:
                self.assertEqual(coordinator._tick(),{'next':'TOP50'})
                ranked.assert_called_once_with(coordinator,DAY,{},2)
                self.assertEqual(json.loads(self.row('robot_cycles')['data'])['seen'],['BTCUSDT'])
        self.assertEqual(self.row('api_requests'),dict(old,state=UNKNOWN_TERMINAL))
        self.assertEqual(self.row('research_browser_requests'),request)
        self.assertTrue(received_nonexecuted(self.db,self.row('robot_candidates')))
        audit=self.db.execute('SELECT * FROM analysis_response_recoveries').fetchone()
        self.assertEqual(audit['phase'],'UNKNOWN_NOEXEC')
        retirement=json.loads(audit['proof'])['retirement']
        self.assertEqual(retirement,dict(delivery_outcome='POSTED',reply_outcome='UNKNOWN',
            canonical_result=False,preimage_sha256=sha(audit['preimage'])))
        result,received,_=validate_observation(self.provider,self.envelope,self.payload,self.created,now=NOW)
        with self.assertRaises(Review):
            self.provider._record_browser_response(OP,self.body,self.request_hash,result,SETUP_SCHEMA_V4,
                self.forbid,self.context,received_at=received,recovery=True)
        self.assertIsNone(self.db.execute('SELECT * FROM research_browser_responses').fetchone())
        self.assertEqual(self.db.execute('SELECT payload FROM order_intents').fetchall()[0][0],
            'accepted immutable payload')

    def test_expired_posted_analysis_refuses_missing_evidence_and_possible_execution(self):
        from worker.analysis_response_recovery import _retire_unknown_analysis
        from worker.analysis_continuation import SCHEMA as GRANT_SCHEMA
        envelope=self.posted_terminal()
        for check,mutate in (
                ('reply arrived',lambda row:row.update(last_loaded_row_role='assistant')),
                ('early observation',lambda row:row['observation'].update(observed_at=self.created+90)),
                ('bad room',lambda row:row['observation']['room_witness'].update(journal_url_matches=False)),
                ('missing attachment',lambda row:row['observation']['file_tiles'][0]['file_tile_witnesses'][0]['witness'][0].update(ready=False)),
                ('missing timeout',lambda row:row['observation']['analysis_ended_return'].update(bytes=0)),
                ('unverified terminal UI',lambda row:row['observation']['analysis_posted_terminal'].update(terminal_ui={})),
                ('followup present',lambda row:row['observation'].update(receipt_files={'foreign.intent.json':{}}))):
            bad=copy.deepcopy(envelope);mutate(bad)
            with self.subTest(reason=check),self.assertRaises((Review,ValueError)):
                _retire_unknown_analysis(self.provider,self.seal(bad),now=NOW+1011)
        self.db.execute(GRANT_SCHEMA)
        self.db.execute('INSERT INTO analysis_continuation_grants VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            ('grant',OP,self.request_hash,'{}','{}','{}','{}','UNKNOWN',None,NOW,NOW))
        with self.assertRaises(Review):
            _retire_unknown_analysis(self.provider,envelope,now=NOW+1011)
        self.db.execute('DELETE FROM analysis_continuation_grants')
        self.db.execute('INSERT INTO order_intents VALUES(?,?,?,?,?)',(OP,OP,'BTCUSDT','SUBMITTED','accepted'))
        with self.assertRaises(Review):
            _retire_unknown_analysis(self.provider,envelope,now=NOW+1011)
        self.assertEqual(self.row('api_requests')['state'],'NEEDS_REVIEW')

    def test_expired_unknown_analysis_can_release_cycle_and_late_reply_cannot_write(self):
        envelope=self.missing_prompt()
        old=self.row('api_requests');job=self.row('robot_jobs');request=self.row('research_browser_requests')
        self.data.update(queue=[],target=1,round_symbols=['BTCUSDT'])
        self.db.execute('UPDATE robot_cycles SET data=?',(json.dumps(self.data),))
        module,coordinator=self.coordinator()
        self.provider.observe_received_analysis=lambda operation:envelope
        coordinator.neuro.require_key=lambda:None
        coordinator.screen=self.forbid
        with patch.object(module,'day',return_value=DAY),patch.object(module.time,'time',return_value=NOW+1011), \
                patch.object(module,'account_state',return_value={}),patch('agent.native_pending_review.review_then_advance',return_value=None):
            self.assertEqual(coordinator._tick()['wait_reason'],'ANALYSIS_UNKNOWN_REPLACEMENT_PENDING')
            with patch.object(module.top50_screening,'step',return_value={'next':'TOP50'}) as ranked:
                self.assertEqual(coordinator._tick(),{'next':'TOP50'})
                ranked.assert_called_once_with(coordinator,DAY,{},2)
                self.assertEqual(json.loads(self.row('robot_cycles')['data'])['seen'],['BTCUSDT'])
        self.assertEqual(self.row('api_requests'),dict(old,state=UNKNOWN_TERMINAL))
        self.assertEqual(self.row('robot_jobs'),dict(job,state='REQUEST_REJECTED'))
        self.assertEqual(self.row('research_browser_requests'),request)
        audit=self.db.execute('SELECT * FROM analysis_response_recoveries').fetchone()
        self.assertEqual(audit['phase'],'UNKNOWN_NOEXEC')
        self.assertEqual(json.loads(audit['proof'])['retirement']['delivery_outcome'],'UNKNOWN')
        actual,received,_=validate_observation(self.provider,self.envelope,self.payload,self.created,now=NOW)
        with self.assertRaises(Review):
            self.provider._record_browser_response(OP,self.body,self.request_hash,actual,SETUP_SCHEMA_V4,
                self.forbid,self.context,received_at=received,recovery=True)
        self.assertIsNone(self.db.execute('SELECT * FROM research_browser_responses').fetchone())
        self.assertEqual(self.db.execute('SELECT payload FROM order_intents').fetchall()[0][0],
            'accepted immutable payload')

    def test_unknown_analysis_remains_blocked_if_source_or_execution_guard_fails(self):
        from worker.analysis_response_recovery import _retire_unknown_analysis
        from worker.analysis_continuation import SCHEMA as GRANT_SCHEMA
        envelope=self.missing_prompt()
        for field,value in (('history_restored',False),('status','CHALLENGE_REQUIRED'),('stable_snapshot_reads',3)):
            bad=copy.deepcopy(envelope);bad['observation'][field]=value
            with self.subTest(field=field),self.assertRaises(Review):
                _retire_unknown_analysis(self.provider,self.seal(bad),now=NOW+1011)
        with self.assertRaises(Review):
            _retire_unknown_analysis(self.provider,envelope,now=NOW+1011,permitted=lambda:False)
        self.db.execute(GRANT_SCHEMA)
        self.db.execute('INSERT INTO analysis_continuation_grants VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            ('grant',OP,self.request_hash,'{}','{}','{}','{}','UNKNOWN',None,NOW,NOW))
        with self.assertRaises(Review):
            _retire_unknown_analysis(self.provider,envelope,now=NOW+1011)
        self.db.execute('DELETE FROM analysis_continuation_grants')
        self.db.execute('INSERT INTO order_intents VALUES(?,?,?,?,?)',(OP,OP,'BTCUSDT','SUBMITTED','accepted'))
        with self.assertRaises(Review):
            _retire_unknown_analysis(self.provider,envelope,now=NOW+1011)
        self.assertEqual(self.row('api_requests')['state'],'NEEDS_REVIEW')
        self.assertIsNone(self.row('api_requests')['output'])
    def fixture(self,reply='COIN: BTCUSDT\nARAH: HOLD',*,stale=False,approval=True,reviewed_at=None,mini_decision=None,symbol='BTCUSDT',finished=None):
        check=NOW-60;observed=(NOW+300 if stale else NOW-10) if finished is None else finished
        url='https://app.neurobro.ai/chat/'+'a'*32
        initial=[dict(source='BINANCE_USDM_FUTURES_WEBSITE_SCREENSHOT',symbol=symbol,timeframe=tf,
            captured_at=utc(NOW-80),sha256=char*64,bytes=2048) for tf,char in (('15m','a'),('1h','b'))]
        charts=[dict(row,captured_at=utc(NOW-65),attachment_id='file-'+row['timeframe']) for row in initial]
        names=[self.body['marker']+'-'+row['timeframe']+'-'+row['sha256'][:12]+'.png' for row in charts]
        names+=[symbol+'_'+tf+'_200_closed_'+char*8+'.csv' for tf,char in (('15m','c'),('1h','d'))]
        first='COIN: '+symbol+'\nScreenshot belum terbaca.\nARAH: HOLD'
        from agent.neurobro_reply import advisory_analysis, public_analysis_prompt
        if advisory_analysis(self.payload):
            prompt=public_analysis_prompt(self.payload)
            question='Berikut lampiran terbaru, mohon nilai ulang. Akhiri dengan satu JSON final.'
        else:
            prompt='Prompt asli\n'+self.body['marker'];question='Berikut lampiran terbaru, mohon nilai ulang.\n'+self.body['marker']
        rows=[dict(role='user',text=prompt,attachments=names),
            dict(role='assistant',text=first,complete=True,id='first'),
            dict(role='user',text=question,attachments=names),
            dict(role='assistant',text=reply,complete=True,id='final')]
        intent=dict(schema_version=1,kind='NATIVE_200_CHART_FOLLOWUP',operation=OP,
            request_sha256=self.request_hash,marker=self.body['marker'],original_payload_sha256=digest(self.payload),
            initial_context_sha256=digest(self.context),followup_context_sha256=digest(self.context),
            projected_context_sha256='e'*64,initial_prompt_sha256=sha(prompt),followup_prompt_sha256=sha(question),
            initial_reply_sha256=sha(first),initial_turns_sha256=digest(rows[:2]),conversation_url_sha256=sha(url),
            initial_chart_evidence=initial,initial_attachment_names=names,
            followup_chart_evidence=charts,followup_attachment_names=names,observed_at=check-10,
            closed_candles_per_timeframe=200,closed_candles_total=400,followup_sequence=1,
            previous_followup_intent_sha256=None,material_send_check=dict(symbol=symbol,running_candles_separate=True,
            closed_candles_per_timeframe=200,closed_candles_total=400,send_checked_at=check,
            data_age_at_send_check_seconds=40,data_observed_at=NOW-100,screenshots=[]))
        entry=dict(value=intent,sha256=digest(intent),bytes=len(wire(intent,ascii=True).encode()))
        tiles=[]
        for index in (0,2):
            tiles.append(dict(row=index,prompt_sha256=sha(rows[index]['text']),
                images=[dict(alt=name,visible=True,decoded=dict(complete=True,width=1314,height=738)) for name in names[:2]],
                file_tile_witnesses=[dict(names=names,witness=[dict(name=name,ready=True,matches=1) for name in names])]))
        proof=dict(schema_version=2,kind=KIND,operation=OP,request_sha256=self.request_hash,
            payload_sha256=digest(self.payload),native_source_sha256=NATIVE_SOURCE,operation_completed=False,
            orders_sent=0,model_calls=0,provider_messages=0,uploads=0,observed_at=observed-1,finished_at=observed,
            status='CONNECTED',stage='OBSERVED_WITHOUT_COMPLETION',errors=[],rows=rows,
            room=dict(day=DAY,room_id='a'*32,url=url),page_url=url,
            room_witness=dict(native_room_matches=True,same_loaded_room_verified=True,
                initial_analysis_user_rows=[0],followup_user_rows=[2]),
            operation_scope=dict(verified=True,unmatched_intents=[],reply_complete=True),stable_snapshot_reads=4,
            rendered_prompt_receipt=dict(operation=OP,payload_sha256=digest(self.payload),rendered_sha256=sha(prompt),rendered_prompt=prompt),
            receipt_files={'native.intent.json':entry},file_tiles=tiles,prepared_materials=[],review_receipts=[])
        if approval:
            reply_sha=sha(reply);transcript=digest(rows)
            request_id=digest(dict(operation=OP,request_sha256=self.request_hash,reply_sha256=reply_sha,phase='ANALYSIS',transcript_sha256=transcript))
            request=dict(schema_version=1,request_id=request_id,conversation_id='neurobro:'+DAY+':'+'a'*32,
                phase='ANALYSIS',reply=reply,reply_sha256=reply_sha,market_context={'symbol':symbol},
                gate=dict(robot_on=True,native_dispatch_verified=True),deadline_epoch=NOW+50)
            decision=mini_decision or dict(action='HOLD' if 'ARAH: HOLD' in reply else 'COMPLETE',symbols=[symbol],question='')
            response=dict(schema_version=1,ok=True,request_id=request_id,conversation_id=request['conversation_id'],phase='ANALYSIS',
                reply_sha256=reply_sha,authority='DIALOGUE_CONTROL_ONLY',trading_authority=False,
                decision=decision,needs_followup=decision['action']=='CLARIFY',reason='DIALOGUE_DECISION')
            persist_review(self.root.name,self.payload,request,response,rows,context=self.context,observed_at=NOW-20 if reviewed_at is None else reviewed_at)
            proof['review_receipts']=read_reviews(self.root.name,self.payload)
        return self.seal(dict(kind=KIND,operation=OP,request_sha256=self.request_hash,
            operation_completed=False,observation=proof,capture_name='received-analysis-observation-'+'a'*16+'-'+'b'*64+'.json',
            capture_sha256='b'*64,capture_bytes=100000))

    def test_fresh_hold_resumes_existing_cached_operation_and_preserves_original_error(self):
        before=self.row('robot_candidates');original_api=self.row('api_requests')
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW),'RESUME_CACHED')
        self.assertEqual(self.row('api_requests')['state'],'COMPLETE')
        self.assertEqual(self.row('robot_jobs')['state'],'PENDING')
        self.assertEqual(json.loads(self.row('robot_cycles')['data'])['queue'],['BTCUSDT','ETHUSDT'])
        self.assertEqual(self.row('robot_candidates'),before)
        audit=self.db.execute('SELECT * FROM analysis_response_recoveries').fetchone()
        self.assertEqual(json.loads(audit['preimage'])['api_requests'],original_api)
        self.db.execute('BEGIN IMMEDIATE')
        record_analysis_candidate(self.db,(OP,CYCLE,'BTCUSDT','HOLD',None,None))
        self.db.execute('COMMIT')
        self.assertEqual(self.row('robot_candidates')['status'],'HOLD')
        self.assertEqual(self.db.execute('SELECT phase FROM analysis_response_recoveries').fetchone()[0],'CONSUMED')
        self.assertEqual(self.db.execute('SELECT payload FROM order_intents').fetchone()[0],'accepted immutable payload')

    def sui_setup(self,*,stale=False,approval=True):
        """Use the exact authored SUI reply with isolated synthetic custody."""
        previous=OP;operation=CYCLE+':analysis-v9:SUIUSDT'
        selected=patch(__name__+'.OP',operation);selected.start();self.addCleanup(selected.stop)
        self.context=json.loads(json.dumps(self.context).replace('BTCUSDT','SUIUSDT'))
        self.body,serialized,self.request_hash=self.source.request_body(OP,'Prompt analisis pemilik — terbaru',SETUP_SCHEMA_V4,self.context)
        self.payload={**self.body,'request_sha256':self.request_hash}
        self.db.execute('UPDATE api_requests SET operation=?,body_hash=? WHERE operation=?',(OP,self.request_hash,previous))
        self.db.execute('UPDATE robot_jobs SET operation=?,symbol=? WHERE operation=?',(OP,'SUIUSDT',previous))
        self.db.execute('UPDATE research_browser_requests SET operation=?,request_sha256=?,marker=?,request_body=? WHERE operation=?',
            (OP,self.request_hash,self.body['marker'],serialized,previous))
        self.db.execute('UPDATE robot_candidates SET id=?,symbol=? WHERE id=?',(OP,'SUIUSDT',previous))
        self.data=json.loads(json.dumps(self.data).replace('BTCUSDT','SUIUSDT'))
        self.db.execute('UPDATE robot_cycles SET data=?',(json.dumps(self.data),))
        reply=(ROOT/'tests/fixtures/neurobro_sui_pipe_setup_20261106.txt').read_text()
        self.assertEqual(sha(reply),'95d8ecac519801cee81850b82e624418b7920e79a779c067dec4f06a83f891aa')
        self.envelope=self.fixture(reply=reply,stale=stale,approval=approval,symbol='SUIUSDT')

    def assert_sui_levels(self,output):
        self.assertEqual((output['symbol'],output['side']),('SUIUSDT','SHORT'))
        self.assertIs(type(output['limit_entry']),D);self.assertIs(type(output['stop_loss']),D)
        self.assertEqual((output['limit_entry'],output['stop_loss'],output['take_profit']),
            (D('0.860'),D('0.874'),D('0.832')))

    def test_actual_sui_setup_crosses_native_decimal_recorder_and_cached_boundary(self):
        from worker.neuroapi import setup,setup_number
        self.sui_setup()
        result,_,stale=validate_observation(self.provider,self.envelope,self.payload,self.created,now=NOW)
        self.assertFalse(stale);self.assert_sui_levels(result['output'])
        with self.assertRaisesRegex(Review,'INVALID_NUMERIC_TYPE'):setup_number(.874)
        with self.assertRaisesRegex(Review,'ANALYSIS_CONTINUATION_NOT_REQUIRED'):
            validate_observation(self.provider,self.envelope,self.payload,self.created,now=NOW,repair=True)
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW),'RESUME_CACHED')
        cached=json.loads(self.row('api_requests')['output'],parse_float=D);self.assert_sui_levels(cached)
        self.provider.require_key=self.forbid
        answer=self.provider.ask(OP,self.body['prompt'],SETUP_SCHEMA_V4,
            lambda value:setup(value,'SUIUSDT',require_declared_rr=False,require_gross_rr=False),self.context)
        self.assert_sui_levels(answer)
        self.assertEqual(self.db.execute('SELECT count(*) FROM research_browser_responses WHERE operation=?',(OP,)).fetchone()[0],1)

    def test_actual_sui_stale_setup_retains_native_receipt_and_replacement_proof(self):
        self.sui_setup(stale=True,approval=False)
        result,_,stale=validate_observation(self.provider,self.envelope,self.payload,self.created,now=NOW+301)
        self.assertTrue(stale);self.assert_sui_levels(result['output'])
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW+301),'NOEXEC')
        self.assertTrue(received_nonexecuted(self.db,self.row('robot_candidates')))
        self.assertIsNone(self.row('robot_candidates')['plan']);self.assertIsNone(self.row('api_requests')['output'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM order_intents').fetchone()[0],1)

    def test_actual_sui_native_complete_crash_reuses_exact_canonical_decimal_output(self):
        self.sui_setup();original=self.provider._record_browser_response
        def interrupted(*args,**kwargs):original(*args,**kwargs);raise RuntimeError('native COMPLETE before CAS')
        self.provider._record_browser_response=interrupted
        with self.assertRaisesRegex(RuntimeError,'before CAS'):recover_received_analysis(self.provider,self.envelope,now=NOW)
        receipt=dict(self.db.execute('SELECT * FROM research_browser_responses WHERE operation=?',(OP,)).fetchone())
        self.assert_sui_levels(json.loads(self.row('api_requests')['output'],parse_float=D))
        self.provider._record_browser_response=original
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW+1),'RESUME_CACHED')
        self.assertEqual(dict(self.db.execute('SELECT * FROM research_browser_responses WHERE operation=?',(OP,)).fetchone()),receipt)

    def test_actual_sui_complete_crash_becomes_proof_backed_stale_replacement_after_disconnect(self):
        self.sui_setup();original=self.provider._record_browser_response
        def interrupted(*args,**kwargs):original(*args,**kwargs);raise RuntimeError('native receipt before disconnect')
        self.provider._record_browser_response=interrupted
        with self.assertRaises(RuntimeError):recover_received_analysis(self.provider,self.envelope,now=NOW)
        self.provider._record_browser_response=original
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW+400),'NOEXEC')
        self.assertTrue(received_nonexecuted(self.db,self.row('robot_candidates')))
        self.assertEqual(self.db.execute('SELECT count(*) FROM research_browser_responses WHERE operation=?',(OP,)).fetchone()[0],1)

    def test_stale_clear_reply_is_nonexecuted_and_replaceable_not_fake_hold(self):
        self.envelope=self.fixture(stale=True,approval=False)
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW+301),'NOEXEC')
        self.assertEqual(self.row('api_requests')['state'],TERMINAL)
        self.assertIsNone(self.row('api_requests')['output'])
        self.assertEqual(self.row('robot_candidates')['status'],'REJECTED')
        self.assertTrue(received_nonexecuted(self.db,self.row('robot_candidates')))
        self.assertEqual(json.loads(self.row('robot_cycles')['data'])['queue'],['ETHUSDT'])
        self.assertEqual(self.row('api_requests')['created'],self.created)

    def test_stale_long_never_creates_execution_candidate_or_intent(self):
        self.envelope=self.fixture(reply='COIN: BTCUSDT\nARAH: LONG\nENTRY: 100\nSL: 99\nTP: 102',stale=True,approval=False)
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW+301),'NOEXEC')
        self.assertEqual(self.row('robot_candidates')['status'],'REJECTED')
        self.assertIsNone(self.row('robot_candidates')['plan'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM order_intents').fetchone()[0],1)

    def test_fresh_reply_without_actual_mini_receipt_is_not_executable(self):
        self.envelope=self.fixture(approval=False)
        with self.assertRaisesRegex(Review,'ANALYSIS_MINI_APPROVAL_NOT_RETAINED'):
            recover_received_analysis(self.provider,self.envelope,now=NOW)
        self.assertIsNone(self.db.execute('SELECT * FROM research_browser_responses').fetchone())

    def test_bound_final_json_hold_needs_no_additional_dialogue(self):
        reply='{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}'
        observation=self.fixture(reply=reply,approval=False)
        with self.assertRaisesRegex(Review,'ANALYSIS_CONTINUATION_NOT_REQUIRED'):
            validate_observation(self.provider,observation,self.payload,self.created,now=NOW,repair=True)
        self.assertEqual(recover_received_analysis(self.provider,observation,now=NOW),'RESUME_CACHED')
        response=self.db.execute('SELECT assistant_sha256 FROM research_browser_responses WHERE operation=?',(OP,)).fetchone()
        self.assertEqual(response[0],sha(reply))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM order_intents WHERE candidate_id=?',(OP,)).fetchone()[0],0)

    def test_slow_reply_same_latest_closed_bar_has_no_seconds_expiry(self):
        envelope=self.fixture(finished=NOW+230,reviewed_at=NOW+220)
        result,_,stale=validate_observation(self.provider,envelope,self.payload,self.created,now=NOW+231)
        self.assertFalse(stale)
        self.assertEqual(result['output']['side'],'HOLD')
        self.assertEqual(recover_received_analysis(self.provider,envelope,now=NOW+231),'RESUME_CACHED')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM order_intents').fetchone()[0],1)

    def test_technical_hold_final_cannot_clear_unknown_even_when_stale(self):
        self.envelope=self.fixture(reply='Data screenshot belum terbaca.\nCOIN: BTCUSDT\nARAH: HOLD',stale=True,approval=False)
        with self.assertRaisesRegex(Review,'NEUROBRO_INPUT_UNREADABLE'):
            recover_received_analysis(self.provider,self.envelope,now=NOW+301)
        self.assertEqual(self.row('api_requests')['state'],'NEEDS_REVIEW')

    def test_incomplete_challenge_wrong_room_and_unmatched_followup_do_not_write(self):
        changes=(lambda p:p['rows'][-1].update(complete=False),
            lambda p:p.update(status='CHALLENGE_REQUIRED'),
            lambda p:p['room_witness'].update(same_loaded_room_verified=False),
            lambda p:p['operation_scope'].update(unmatched_intents=['unseen.intent.json']),
            lambda p:p['file_tiles'][-1]['images'][0]['decoded'].update(complete=False))
        for change in changes:
            envelope=copy.deepcopy(self.envelope);change(envelope['observation']);self.seal(envelope)
            with self.subTest(change=change),self.assertRaises(Review):
                recover_received_analysis(self.provider,envelope,now=NOW)
            self.assertIsNone(self.db.execute('SELECT * FROM research_browser_responses').fetchone())

    def test_off_and_active_actor_busy_preserve_unknown_and_do_not_send(self):
        self.db.execute('UPDATE robot_settings SET enabled=0')
        with self.assertRaises(Review):recover_received_analysis(self.provider,self.envelope,now=NOW)
        self.db.execute('UPDATE robot_settings SET enabled=1')
        report=lambda status,account,**kw:dict(status=status,**kw)
        coordinator=SimpleNamespace(neuro=self.provider,db=self.db,allowed=lambda today:True,
            store=SimpleNamespace(report=report),pause_reason=lambda:'ROBOT_OFF')
        self.provider.observe_received_analysis=lambda operation:(_ for _ in()).throw(Review('NEUROBRO_BUSY'))
        result=resume_uncertain_analysis(coordinator,DAY,{})
        self.assertEqual(result['wait_reason'],'NEUROBRO_BUSY')
        self.assertEqual(self.row('api_requests')['state'],'NEEDS_REVIEW')

    def test_orphan_pending_after_restart_recovers_same_job_without_replay(self):
        self.db.execute('DELETE FROM robot_candidates') # isolated fixture: emulate no candidate ever written
        self.data['queue'].insert(0,'BTCUSDT');self.data['seen']=[]
        self.db.execute('UPDATE robot_cycles SET data=?,state=\'ACTIVE\'',(json.dumps(self.data),))
        self.db.execute('UPDATE robot_jobs SET state=\'PENDING\'')
        self.db.execute('UPDATE api_requests SET state=\'PENDING\',failure_code=NULL')
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW),'RESUME_CACHED')
        self.assertEqual(json.loads(self.row('robot_cycles')['data'])['queue'],['BTCUSDT','ETHUSDT'])

    def test_native_insert_crash_preserves_receipt_and_restarts_idempotently(self):
        original=self.provider._record_browser_response
        def interrupted(*args,**kwargs):
            original(*args,**kwargs)
            raise RuntimeError('disconnect after actual native COMPLETE')
        self.provider._record_browser_response=interrupted
        with self.assertRaisesRegex(RuntimeError,'disconnect'):
            recover_received_analysis(self.provider,self.envelope,now=NOW)
        receipt=dict(self.db.execute('SELECT * FROM research_browser_responses').fetchone())
        self.provider._record_browser_response=original
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW+1),'RESUME_CACHED')
        self.assertEqual(dict(self.db.execute('SELECT * FROM research_browser_responses').fetchone()),receipt)

    def test_scheduler_automatically_discovers_native_complete_scheduling_crash_gap(self):
        original=self.provider._record_browser_response
        def interrupted(*args,**kwargs):
            original(*args,**kwargs)
            raise RuntimeError('crash before scheduling CAS')
        self.provider._record_browser_response=interrupted
        with self.assertRaises(RuntimeError):recover_received_analysis(self.provider,self.envelope,now=NOW)
        self.provider._record_browser_response=original
        self.provider.require_key=lambda:None
        self.provider.observe_received_analysis=self.forbid
        coordinator=SimpleNamespace(neuro=self.provider,db=self.db,allowed=lambda today:True,
            store=SimpleNamespace(report=lambda status,account,**kw:dict(status=status,**kw)),
            pause_reason=lambda:'ROBOT_OFF',analyze=self.forbid)
        with patch('worker.analysis_response_recovery.time.time',return_value=NOW+1):
            result=resume_uncertain_analysis(coordinator,DAY,{},only_operation=OP)
            self.assertIsNone(resume_uncertain_analysis(coordinator,DAY,{},only_operation=OP))
        self.assertEqual(result['wait_reason'],'ANALYSIS_RECEIVED_RESUME_PENDING')
        self.assertEqual(self.row('robot_jobs')['state'],'PENDING')
        self.assertEqual(json.loads(self.row('robot_cycles')['data'])['queue'],['BTCUSDT','ETHUSDT'])

    def test_targeted_recovery_reads_without_a_slot_but_cannot_admit_a_continuation(self):
        self.provider.continue_received_analysis=self.forbid
        self.envelope['observation']['review_receipts']=[]
        self.seal(self.envelope)
        seen=[]
        self.provider.observe_received_analysis=lambda operation:seen.append(operation) or self.envelope
        coordinator=SimpleNamespace(neuro=self.provider,db=self.db,allowed=lambda today:True,
            store=SimpleNamespace(report=lambda status,account,**kw:dict(status=status,**kw)),
            pause_reason=lambda:'ROBOT_OFF',analyze=self.forbid,execution_slots=lambda account,today:0)
        with patch('worker.analysis_response_recovery.time.time',return_value=NOW):
            self.assertIsNone(resume_uncertain_analysis(coordinator,DAY,{},only_operation=OP+'-other'))
            result=resume_uncertain_analysis(coordinator,DAY,{},only_operation=OP)
        self.assertEqual(result['wait_reason'],'ROBOT_CAPACITY_FULL')
        self.assertEqual(seen,[OP])
        self.assertEqual(self.row('api_requests')['state'],'NEEDS_REVIEW')
        self.assertIsNone(self.db.execute('SELECT * FROM research_browser_responses').fetchone())
        self.assertEqual(self.db.execute('SELECT count(*) FROM order_intents').fetchone()[0],1)

    def test_long_disconnect_after_native_insert_is_nonexecuted_on_restart(self):
        original=self.provider._record_browser_response
        def interrupted(*args,**kwargs):
            original(*args,**kwargs)
            raise RuntimeError('disconnect after native insert')
        self.provider._record_browser_response=interrupted
        with self.assertRaises(RuntimeError):recover_received_analysis(self.provider,self.envelope,now=NOW)
        receipt=dict(self.db.execute('SELECT * FROM research_browser_responses').fetchone())
        self.provider._record_browser_response=original
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW+400),'NOEXEC')
        self.assertEqual(dict(self.db.execute('SELECT * FROM research_browser_responses').fetchone()),receipt)
        self.assertEqual(self.row('api_requests')['state'],TERMINAL)
        self.assertIsNone(self.row('api_requests')['output'])
        self.assertTrue(received_nonexecuted(self.db,self.row('robot_candidates')))

    def test_observer_raw_attachment_projection_binds_actual_review(self):
        for row in self.envelope['observation']['rows']:
            if row['role']=='user':row['attachments']=['UNCONFIRMED']
        self.seal(self.envelope)
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW),'RESUME_CACHED')

    def test_bare_stale_error_without_receipt_cannot_free_replacement_budget(self):
        self.db.execute('UPDATE api_requests SET state=?,failure_code=?',(TERMINAL,REASON))
        self.db.execute('UPDATE robot_jobs SET state=?',(TERMINAL,))
        self.assertFalse(received_nonexecuted(self.db,self.row('robot_candidates')))

    def consumed_stale_setup(self):
        # Actual ETH timing offsets: a final chart was145.84s old at receipt;
        # historical cached consumption49.5s later crossed its former180s gate.
        # That recorded rejection remains proof of nonexecution after the new
        # watermark policy; it is not permission to replay that old setup.
        # Keep the isolated fixture's BTC identity; levels stay authored values.
        received=NOW+80.8399325
        recorded=received+0.1926038
        consumed=recorded+49.3139532
        reply='COIN: BTCUSDT\nARAH: SHORT\nENTRY: 2248\nTP: 2188\nSL: 2265'
        envelope=self.fixture(reply=reply,finished=received,reviewed_at=received-9.6634215)
        self.assertEqual(recover_received_analysis(self.provider,envelope,now=recorded),'RESUME_CACHED')
        self.db.execute("UPDATE api_requests SET failure_code='STALE_MARKET_CONTEXT' WHERE operation=?",(OP,))
        with patch('worker.analysis_response_recovery.time.time',return_value=consumed):
            self.db.execute('BEGIN IMMEDIATE')
            record_analysis_candidate(self.db,(OP,CYCLE,'BTCUSDT','REJECTED',None,'STALE_MARKET_CONTEXT'))
            self.db.execute("UPDATE robot_jobs SET state='COMPLETE' WHERE operation=?",(OP,))
            data=json.loads(self.row('robot_cycles')['data'])
            data['queue'].remove('BTCUSDT');data['seen'].append('BTCUSDT')
            self.db.execute('UPDATE robot_cycles SET data=? WHERE id=?',(json.dumps(data),CYCLE))
            self.db.execute('COMMIT')
        return consumed

    def test_completed_short_expired_during_cached_handoff_is_proven_unsubmitted_not_hold(self):
        self.consumed_stale_setup()
        before='\n'.join(self.db.iterdump())
        self.assertTrue(received_nonexecuted(self.db,self.row('robot_candidates')))
        self.assertEqual('\n'.join(self.db.iterdump()),before)
        api=self.row('api_requests');output=json.loads(api['output'])
        self.assertEqual((api['state'],api['failure_code']),('COMPLETE','STALE_MARKET_CONTEXT'))
        self.assertEqual((output['side'],output['limit_entry'],output['stop_loss'],output['take_profit']),
            ('SHORT',2248,2265,2188))
        self.assertEqual(self.row('robot_candidates')['status'],'REJECTED')
        self.assertIsNone(self.row('robot_candidates')['plan'])
        self.assertEqual(self.db.execute('SELECT payload FROM order_intents').fetchone()[0],'accepted immutable payload')

    def test_completed_stale_recovery_requires_bound_proof_source_and_terminal_age(self):
        self.consumed_stale_setup()
        snapshots={name:self.row(name) for name in ('api_requests','research_browser_responses','robot_candidates')}
        journal=dict(self.db.execute('SELECT * FROM analysis_response_recoveries WHERE operation=?',(OP,)).fetchone())
        changes=(
            ('api_requests','state','NEEDS_REVIEW'),
            ('api_requests','failure_code','NEUROBRO_BROWSER_OUTCOME_UNKNOWN'),
            ('api_requests','output',None),
            ('api_requests','body_hash','0'*64),
            ('research_browser_responses','assistant_sha256','0'*64),
            ('analysis_response_recoveries','proof_sha256','0'*64),
            ('analysis_response_recoveries','phase','RESUME_CACHED'),
            ('analysis_response_recoveries','updated',journal['created']),
        )
        for table,column,value in changes:
            original=(journal if table=='analysis_response_recoveries'else snapshots[table])[column]
            with self.subTest(table=table,column=column):
                self.db.execute('UPDATE '+table+' SET '+column+'=? WHERE operation=?',(value,OP))
                before='\n'.join(self.db.iterdump())
                self.assertFalse(received_nonexecuted(self.db,self.row('robot_candidates')))
                self.assertEqual('\n'.join(self.db.iterdump()),before)
                self.db.execute('UPDATE '+table+' SET '+column+'=? WHERE operation=?',(original,OP))
        self.db.execute('DELETE FROM analysis_response_recoveries WHERE operation=?',(OP,))
        self.assertFalse(received_nonexecuted(self.db,self.row('robot_candidates')))

    def test_completed_stale_recovery_never_releases_an_intent_or_changes_accepted_payload(self):
        self.consumed_stale_setup()
        self.db.execute('INSERT INTO order_intents VALUES(?,?,?,?,?)',
            (OP,OP,'BTCUSDT','NEEDS_REVIEW','unknown result must reconcile'))
        before='\n'.join(self.db.iterdump())
        self.assertFalse(received_nonexecuted(self.db,self.row('robot_candidates')))
        self.assertEqual('\n'.join(self.db.iterdump()),before)

    def test_original_scheduler_keeps_two_actual_free_slots_after_proven_stale_and_hold(self):
        self.consumed_stale_setup()
        data=json.loads(self.row('robot_cycles')['data'])
        data.update(queue=[],seen=['BTCUSDT','ETHUSDT'],round_symbols=['ETHUSDT'])
        self.db.execute('UPDATE robot_cycles SET data=? WHERE id=?',(json.dumps(data),CYCLE))
        self.db.execute('INSERT INTO robot_candidates VALUES(?,?,?,?,?,?)',
            (CYCLE+':analysis-v9:ETHUSDT',CYCLE,'ETHUSDT','HOLD',None,None))
        module,coordinator=self.coordinator();calls=[]
        coordinator.screen=self.forbid
        with patch.object(module,'day',return_value=DAY),patch.object(module.time,'time',return_value=NOW+150), \
                patch.object(module,'account_state',return_value={}), \
                patch('agent.native_pending_review.review_then_advance',return_value=None):
            with patch.object(module.top50_screening,'step',return_value={'next':'TOP50'}) as ranked:
                result=coordinator._tick()
        self.assertEqual(result,{'next':'TOP50'});ranked.assert_called_once_with(coordinator,DAY,{},2)

    def test_only_sealed_failed_candidate_can_be_replaced(self):
        self.db.execute('BEGIN IMMEDIATE')
        with self.assertRaises(Review):record_analysis_candidate(self.db,(OP,CYCLE,'BTCUSDT','HOLD',None,None))
        self.db.execute('ROLLBACK')

    def coordinator(self):
        # The captured native source retains this unused legacy import; the
        # standalone repository fixture has already removed that old constant.
        with patch('worker.account_state.MAX_REPLACEMENTS',None,create=True):
            module=native_module('worker.native_robot_recovery_fixture',ROOT/'vps_native/worker/robot.py')
        self.addCleanup(lambda:sys.modules.pop('worker.native_robot_recovery_fixture',None))
        coordinator=object.__new__(module.Coordinator)
        coordinator.db=self.db;coordinator.neuro=self.provider;coordinator.stopping=None
        coordinator.account_factory=lambda:None;coordinator.new_setup_policy=DYNAMIC_RISK_MODEL
        coordinator.allowed=lambda today:True
        coordinator.execution_slots=lambda account,today:2
        coordinator.settle_previous_research=lambda today,account:None
        coordinator.recover_invalid_screening=lambda today,account:None
        coordinator.market=SimpleNamespace(max_age=180,catalog=lambda:{'BTCUSDT':{},'ETHUSDT':{}},
            data=lambda symbol:native_context_200(NOW),fresh=lambda context,symbol:None)
        coordinator.store=SimpleNamespace(settings=lambda:dict(robot_on=True,risk_target_usdt='5'),
            entries=lambda today:0,report_account=lambda account:None,
            results=lambda cycle:list(self.db.execute('SELECT * FROM robot_candidates WHERE cycle=?',(cycle,))),
            report=lambda status,account=None,reason=None,**kw:dict(bot_status=status,reason=reason,**kw))
        coordinator.exposed_symbols=lambda account:set()
        self.provider.require_key=lambda:None
        return module,coordinator

    def test_actual_native_scheduler_drains_recovered_cached_hold_without_resend(self):
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW),'RESUME_CACHED')
        module,coordinator=self.coordinator()
        with patch.object(module,'day',return_value=DAY),patch.object(module.time,'time',return_value=NOW), \
                patch.object(module,'account_state',return_value={}), \
                patch('agent.native_pending_review.review_then_advance',return_value=None), \
                patch.object(module,'analysis_context',return_value=(self.context,None)):
            result=coordinator._tick()
        self.assertEqual(result['bot_status'],'HOLD')
        self.assertEqual(self.row('robot_jobs')['state'],'COMPLETE')
        self.assertEqual(self.row('robot_candidates')['status'],'HOLD')
        self.assertEqual(json.loads(self.row('robot_cycles')['data'])['queue'],['ETHUSDT'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM order_intents').fetchone()[0],1)

    def test_actual_native_scheduler_passes_two_free_slots_to_top50_after_stale_recovery(self):
        envelope=self.fixture(stale=True,approval=False)
        self.assertEqual(recover_received_analysis(self.provider,envelope,now=NOW+301),'NOEXEC')
        data=json.loads(self.row('robot_cycles')['data']);data['queue']=[];data['round_symbols']=['BTCUSDT']
        self.db.execute('UPDATE robot_cycles SET data=?',(json.dumps(data),))
        module,coordinator=self.coordinator();calls=[]
        coordinator.screen=self.forbid
        with patch.object(module,'day',return_value=DAY),patch.object(module.time,'time',return_value=NOW+302), \
                patch.object(module,'account_state',return_value={}), \
                patch('agent.native_pending_review.review_then_advance',return_value=None):
            with patch.object(module.top50_screening,'step',return_value={'next':'TOP50'}) as ranked:
                result=coordinator._tick()
        self.assertEqual(result,{'next':'TOP50'});ranked.assert_called_once_with(coordinator,DAY,{},2)

    def test_initial_only_material_proves_posted_attachments_and_stale_nonexecution(self):
        from agent.native_analysis_material import retain_prepared,read_prepared
        from agent.native_data_files import deliver_market_data_files
        envelope=self.fixture(approval=False);proof=envelope['observation']
        chart=proof['receipt_files']['native.intent.json']['value']['followup_chart_evidence']
        files=deliver_market_data_files(self.context,now=NOW-90)
        names=[self.payload['marker']+'-'+row['timeframe']+'-'+row['sha256'][:12]+'.png' for row in chart]+[row['name'] for row in files]
        proof['rows']=proof['rows'][:2];proof['rows'][1]['text']='COIN: BTCUSDT\nARAH: HOLD'
        proof['rows'][0]['attachments']=names
        proof['room_witness']['followup_user_rows']=[]
        proof['receipt_files']={};proof['file_tiles']=proof['file_tiles'][:1]
        tile=proof['file_tiles'][0]
        tile['images']=[dict(alt=name,visible=True,decoded=dict(complete=True,width=1300,height=700)) for name in names[:2]]
        tile['file_tile_witnesses']=[dict(names=names,witness=[dict(name=name,ready=True,matches=1) for name in names])]
        retain_prepared(self.root.name,self.payload,chart,names,files,proof['rows'][0]['text'],observed_at=NOW-60)
        proof['prepared_materials']=read_prepared(self.root.name,self.payload)
        proof['observed_at']=NOW+300;proof['finished_at']=NOW+301
        self.seal(envelope)
        self.assertEqual(recover_received_analysis(self.provider,envelope,now=NOW+302),'NOEXEC')
        self.assertTrue(received_nonexecuted(self.db,self.row('robot_candidates')))

    def test_review_receipt_is_immutable_and_idempotent_for_new_technical_deadline(self):
        original=read_reviews(self.root.name,self.payload)[0]['value']
        request=copy.deepcopy(original['request']);request['deadline_epoch']+=10
        result=persist_review(self.root.name,self.payload,request,original['response'],self.envelope['observation']['rows'],
            context=self.context,observed_at=NOW-10)
        self.assertEqual(result,original)
        self.assertEqual(len(read_reviews(self.root.name,self.payload)),1)
        self.assertFalse(any(path.name.endswith('.tmp') for path in Path(self.root.name).iterdir()))

    def retain_older_identical_reply_review(self):
        current=self.envelope['observation']['review_receipts'][0]['value']
        turns=copy.deepcopy(self.envelope['observation']['rows'])
        turns[-1]['id']='older-native-message-id'
        context=native_context_200(NOW-101)
        request=copy.deepcopy(current['request'])
        request['request_id']=digest(dict(operation=OP,request_sha256=self.request_hash,
            reply_sha256=request['reply_sha256'],phase='ANALYSIS',transcript_sha256=digest(turns)))
        response=copy.deepcopy(current['response']);response['request_id']=request['request_id']
        persist_review(self.root.name,self.payload,request,response,turns,context=context,observed_at=NOW-30)
        return next(entry for entry in read_reviews(self.root.name,self.payload)
            if entry['value']['request_id']==request['request_id'])

    def test_identical_reply_reviews_select_only_current_transcript_context_identity(self):
        old=self.retain_older_identical_reply_review()
        current=self.envelope['observation']['review_receipts'][0]
        self.envelope['observation']['review_receipts']=[old,current]
        self.seal(self.envelope)
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW),'RESUME_CACHED')
        self.assertEqual(self.row('api_requests')['state'],'COMPLETE')
        self.assertEqual(len(read_reviews(self.root.name,self.payload)),2)

    def test_older_identical_reply_does_not_become_current_approval(self):
        self.envelope['observation']['review_receipts']=[self.retain_older_identical_reply_review()]
        self.seal(self.envelope)
        with self.assertRaisesRegex(Review,'ANALYSIS_MINI_APPROVAL_NOT_RETAINED'):
            recover_received_analysis(self.provider,self.envelope,now=NOW)
        self.assertEqual(self.row('api_requests')['state'],'NEEDS_REVIEW')
        self.assertIsNone(self.db.execute('SELECT * FROM research_browser_responses').fetchone())

    def test_projected_latest_review_still_requires_exact_current_approval(self):
        from agent.native_received_analysis import _project_operation,GENERIC_KIND
        current=copy.deepcopy(self.envelope['observation']['review_receipts'][0])
        old=self.retain_older_identical_reply_review()
        before=copy.deepcopy([current,old])
        projected=_project_operation(dict(kind=GENERIC_KIND,review_receipts=before))
        self.assertEqual(projected['review_receipts'],[current])
        self.assertEqual(before,[current,old])
        proof=self.envelope['observation']
        for reviews in ([],[old]):
            projected=_project_operation(dict(kind=GENERIC_KIND,review_receipts=reviews))
            proof['review_receipts']=projected['review_receipts'];self.seal(self.envelope)
            with self.assertRaisesRegex(Review,'ANALYSIS_MINI_APPROVAL_NOT_RETAINED'):
                validate_observation(self.provider,self.envelope,self.payload,self.created,now=NOW)
            self.assertEqual(self.row('api_requests')['state'],'NEEDS_REVIEW')
        proof['review_receipts']=[current];self.seal(self.envelope)
        validate_observation(self.provider,self.envelope,self.payload,self.created,now=NOW)
        self.assertEqual(len(read_reviews(self.root.name,self.payload)),2)

    def test_clear_hold_retains_mini_clarify_without_another_size_discussion(self):
        reply='COIN: BTCUSDT\nARAH: HOLD\nHarga di dalam range; entry belum valid.'
        decision=dict(action='CLARIFY',symbols=['BTCUSDT'],question='Apakah ada setup entry selanjutnya?')
        self.envelope=self.fixture(reply=reply,mini_decision=decision)
        original=copy.deepcopy(self.envelope['observation']['review_receipts'])
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW),'RESUME_CACHED')
        self.assertEqual(self.envelope['observation']['review_receipts'],original)
        self.assertEqual(next(item['value']['response']['decision']for item in original
            if item['value']['reply_sha256']==sha(reply)),decision)
        self.assertEqual(self.row('api_requests')['state'],'COMPLETE')
        self.assertEqual(self.db.execute('SELECT count(*) FROM order_intents').fetchone()[0],1)

    def test_top50_recovery_requires_exact_mini_hold_not_json_or_clarification(self):
        from worker.analysis_response_recovery import _approval
        reply='COIN: BTCUSDT\nARAH: HOLD\nRR di harga saat ini belum sesuai.'
        for action,expected in (('NONE',False),('CLARIFY',False),('HOLD',True)):
            with self.subTest(action=action):
                kwargs={'approval':False} if action=='NONE' else {'mini_decision':
                    dict(action=action,symbols=['BTCUSDT'],question='Adakah level limit yang layak?' if action=='CLARIFY' else '')}
                proof=self.fixture(reply=reply+'\nKonteks: '+action,**kwargs)['observation']
                intent=next(item['value']for name,item in proof['receipt_files'].items() if name.endswith('.intent.json'))
                with patch('worker.analysis_response_recovery._top50_mini_review',return_value=True):
                    self.assertIs(_approval(proof,self.payload,intent['followup_context_sha256'],
                        {'side':'HOLD'}),expected)
                    if action=='CLARIFY':
                        self.assertTrue(_approval(proof,self.payload,intent['followup_context_sha256'],
                            {'side':'HOLD'},sealed_final=True))


    def test_same_identity_complete_for_authored_hold_is_repairable_conflict(self):
        self.envelope=self.fixture(reply='COIN: BTCUSDT\nARAH: HOLD\nKeputusan pasar terkini.',
            mini_decision=dict(action='COMPLETE',symbols=['BTCUSDT'],question=''))
        basis=validate_observation(self.provider,self.envelope,self.payload,self.created,now=NOW,repair=True)
        self.assertEqual(basis['reason'],'NEUROBRO_DECISION_CONFLICT')
        with self.assertRaisesRegex(Review,'NEUROBRO_DECISION_CONFLICT'):
            recover_received_analysis(self.provider,self.envelope,now=NOW)
        self.assertEqual(self.row('api_requests')['state'],'NEEDS_REVIEW')
        self.assertIsNone(self.db.execute('SELECT * FROM research_browser_responses').fetchone())

    def test_conditional_hold_with_mini_clarify_still_needs_discussion(self):
        self.envelope=self.fixture(reply='COIN: BTCUSDT\nARAH: HOLD\nJika kondisi berubah, skenario perlu dikonfirmasi.',
            mini_decision=dict(action='CLARIFY',symbols=['BTCUSDT'],question='Mohon perjelas skenario saat ini?'))
        with self.assertRaisesRegex(Review,'ANALYSIS_MINI_APPROVAL_NOT_RETAINED'):
            recover_received_analysis(self.provider,self.envelope,now=NOW)
        self.assertIsNone(self.db.execute('SELECT * FROM research_browser_responses').fetchone())

    def test_actual_xrp_inline_hold_uses_existing_clear_market_hold_review_policy(self):
        from agent.neurobro_reply import parse_analysis_reply
        reply=(ROOT/'tests/fixtures/neurobro_xrp_flattened_hold_20261105.txt').read_text()
        self.assertEqual(parse_analysis_reply(reply,'XRPUSDT')['side'],'HOLD')
        # The isolated account fixture uses BTC; preserve the actual reply form
        # while rebinding only the test symbol to its own immutable request.
        reply=reply.replace('XRPUSDT','BTCUSDT')
        decision=dict(action='CLARIFY',symbols=['BTCUSDT'],question='Mohon rekomendasi sebagai bahan diskusi?')
        self.envelope=self.fixture(reply=reply,mini_decision=decision)
        original=copy.deepcopy(next(item['value']['response']for item in self.envelope['observation']['review_receipts']
            if item['value']['reply_sha256']==sha(reply)))
        self.assertEqual(recover_received_analysis(self.provider,self.envelope,now=NOW),'RESUME_CACHED')
        self.assertEqual(next(item['value']['response']for item in self.envelope['observation']['review_receipts']
            if item['value']['reply_sha256']==sha(reply)),original)
        self.assertEqual(original['decision']['action'],'CLARIFY')
        self.assertTrue(original['needs_followup'])

    def test_native_provider_uses_only_existing_fixed_no_send_rpc(self):
        seen=[];self.provider._token='x'*40;self.provider.require_key=lambda:None
        self.provider.transport=lambda method,url,headers,body,timeout:(seen.append((method,url,body)) or (200,{},self.envelope))
        self.assertEqual(self.provider.observe_received_analysis(OP),self.envelope)
        self.assertEqual(seen, [('POST',self.native.BASE+'/v1/screening-recovery',
            dict(action='ANALYSIS_RECEIVED_OBSERVE',payload=self.payload))])
        with self.assertRaisesRegex(Review,'NEUROBRO_BROWSER_ENDPOINT_DENIED'):
            self.native.browser_request('POST',self.native.BASE+'/v1/screening-recovery',{},dict(action='SEND',payload={}))


if __name__=='__main__':unittest.main()
