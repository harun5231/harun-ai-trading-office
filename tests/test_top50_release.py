"""Detached integration; no live market, browser, Mini, or order calls."""
from datetime import datetime, timezone, timedelta
import json
import unittest
from unittest.mock import Mock, patch

from worker import top50_screening as ranking
from worker.futures_top50 import freeze_snapshot
from worker.analysis_response_recovery import (
    _retire_unknown_analysis, recover_received_analysis, received_nonexecuted,
)
from worker.core import Review
from agent.native_data_files import deliver_market_data_files, render_short_prompt, final_json_prompt
from worker.neuroapi import SETUP_SCHEMA_V4
from tests import test_analysis_response_recovery as native

NOW, DAY, CYCLE, OP = native.NOW,native.DAY,native.CYCLE,native.OP
AT = datetime.fromtimestamp(NOW, timezone.utc)

class RankedCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.fixture=native.AnalysisResponseRecoveryTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.db=self.fixture.db
        symbols=['BTCUSDT','HYPEUSDT']+[f'TEST{i}USDT' for i in range(50)]
        self.catalog={s:dict(symbol=s,status='TRADING',contractType='PERPETUAL',quoteAsset='USDT') for s in symbols}
        self.rows=[dict(symbol=s,quoteVolume=str(500-i),openTime=int(NOW*1000)-86_400_000,closeTime=int(NOW*1000)-1)
                   for i,s in enumerate(symbols)]

    def install(self, module, coordinator):
        coordinator.market.catalog=lambda:self.catalog
        coordinator.market.get=Mock(return_value=self.rows)
        coordinator.neuro.require_key=lambda:None
        coordinator.screen=Mock(side_effect=AssertionError('old screening would use credits'))
        coordinator.store.event=Mock()
        coordinator.store.entries=lambda today:0
        coordinator.account_factory=lambda:None

    def tick(self,module,coordinator,at=AT):
        with patch.object(module,'day',return_value=DAY),patch.object(module.time,'time',return_value=at.timestamp()), \
                patch.object(module,'account_state',return_value={}), \
                patch('agent.native_pending_review.review_then_advance',return_value=None), \
                patch.object(ranking,'instant',return_value=at):
            return coordinator._tick()

    def snapshot(self):
        return json.loads(self.fixture.row('robot_cycles')['data'])['top50_day']
    def bind(self):
        snap=freeze_snapshot(AT,{'symbols':list(self.catalog.values())},self.rows,checked_at=AT)
        data=json.loads(self.fixture.row('robot_cycles')['data'])
        binding=dict(operation=OP,cycle=CYCLE,symbol='BTCUSDT',rank=1,day=DAY,sha=snap['sha'])
        data['top50_rank']=binding
        data['top50_day']=dict(mode=ranking.MODE,snapshot=snap,next_idx=0,bindings={'1':binding},outcomes={})
        self.db.execute('UPDATE robot_cycles SET data=? WHERE id=?',(json.dumps(data),CYCLE))
    def park(self,side='HOLD'):
        self.db.execute("INSERT INTO api_requests(operation,body_hash,state,attempts,created) VALUES(?,?,'COMPLETE',1,?)",
                        (OP,'a'*64,NOW))

    def bind_failed_rank(self):
        f=self.fixture
        f.body, request, f.request_hash=f.source.request_body(
            OP, ranking.prompt('BTCUSDT'), SETUP_SCHEMA_V4, f.context)
        f.payload=dict(f.body, request_sha256=f.request_hash)
        self.db.execute('UPDATE research_browser_requests SET request_sha256=?,marker=?,request_body=?',
                        (f.request_hash, f.body['marker'], request))
        self.db.execute('UPDATE api_requests SET body_hash=?', (f.request_hash,))
        f.data.update(queue=[], round_symbols=[], screen=-1)
        self.db.execute('UPDATE robot_cycles SET data=?',(json.dumps(f.data),))
        self.bind()
        f.envelope=f.fixture(approval=False)

    def check_restart_after_noexec(self,outcome):
        module,co=self.fixture.coordinator()
        self.install(module,co)
        co.neuro.ask=co.neuro.observe_received_analysis=self.fixture.forbid
        co.analyze=Mock(return_value={'bot_status':'ANALYZING'})
        restart=AT+timedelta(seconds=1050)
        self.assertEqual(self.tick(module,co,restart)['wait_reason'],'TOP50_RANK_COMPLETE')
        self.assertEqual(self.snapshot()['outcomes'],{'1':outcome})
        self.assertEqual(self.tick(module,co,restart)['bot_status'],'ANALYZING')
        co.analyze.assert_called_once()
        self.assertEqual(co.analyze.call_args.args[2],'HYPEUSDT')
        self.assertEqual(self.fixture.row('robot_candidates')['status'],'REJECTED')
        self.assertTrue(received_nonexecuted(self.db,self.fixture.row('robot_candidates')))
        self.assertEqual(self.db.execute('SELECT count(*) FROM order_intents').fetchone()[0],1)

    def test_ranked_posted_terminal_after_restart_without_legacy_batch(self):
        self.bind_failed_rank()
        f=self.fixture
        _retire_unknown_analysis(f.provider,f.posted_terminal(),now=NOW+1011)
        self.assertEqual(f.row('api_requests')['failure_code'],'NEUROBRO_BROWSER_OUTCOME_UNKNOWN')
        self.assertIsNone(f.row('api_requests')['output'])
        self.check_restart_after_noexec('UNKNOWN_NOEXEC')

    def test_ranked_absence_on_old_day_cannot_consume_new_rank(self):
        self.bind_failed_rank()
        f=self.fixture
        proof=f.missing_prompt()
        proof['observation'].update(observed_at=NOW+86400,finished_at=NOW+86410)
        _retire_unknown_analysis(f.provider,f.seal(proof),now=NOW+86411)
        self.assertEqual(f.row('robot_cycles')['state'],'COMPLETE')
        self.assertEqual(self.snapshot()['next_idx'],0)
        self.assertTrue(received_nonexecuted(self.db,f.row('robot_candidates')))

    def test_unknown_rank_refuses_wrong_anchor_even_with_legacy_symbol(self):
        self.bind_failed_rank()
        f=self.fixture
        data=json.loads(f.row('robot_cycles')['data'])
        data['round_symbols']=['BTCUSDT']
        data['top50_day']['bindings']['1']['sha']='0'*64
        self.db.execute('UPDATE robot_cycles SET data=?',(json.dumps(data),))
        with self.assertRaises(Review):
            _retire_unknown_analysis(f.provider,f.missing_prompt(),now=NOW+1011)
        self.assertEqual(f.row('api_requests')['state'],'NEEDS_REVIEW')

    def test_ranked_stale_recovered_setup_advances_only_with_proof(self):
        self.bind_failed_rank()
        f=self.fixture
        reply='COIN: BTCUSDT\nARAH: LONG\nENTRY: 100\nSL: 99\nTP: 102'
        self.assertEqual(recover_received_analysis(f.provider,f.fixture(reply=reply,stale=True),
                                                   now=NOW+301),'NOEXEC')
        _,co=f.coordinator()
        self.db.execute('SAVEPOINT tampered')
        self.db.execute("UPDATE analysis_response_recoveries SET proof_sha256='bad'")
        with self.assertRaises(Review):
            ranking._terminal(co,self.snapshot()['bindings']['1'])
        self.db.execute('ROLLBACK TO tampered')
        self.db.execute('RELEASE tampered')
        self.check_restart_after_noexec('TECHNICAL_NOEXEC')

    def test_ranked_cached_reply_that_expired_before_sizing_advances(self):
        self.bind_failed_rank()
        self.fixture.consumed_stale_setup()
        self.check_restart_after_noexec('TECHNICAL_NOEXEC')

    def test_actual_native_recovery_drains_bound_hold_then_hype(self):
        self.bind()
        self.assertEqual(recover_received_analysis(self.fixture.provider,self.fixture.envelope,now=NOW),'RESUME_CACHED')
        module,co=self.fixture.coordinator()
        self.install(module,co)
        co.neuro.ask=self.fixture.forbid
        co.neuro.observe_received_analysis=self.fixture.forbid
        preserved=self.fixture.row('research_browser_responses')
        self.assertEqual(self.tick(module,co)['bot_status'],'HOLD')
        self.assertEqual(self.fixture.row('robot_candidates')['status'],'HOLD')
        self.assertEqual(self.fixture.row('research_browser_responses'),preserved)
        self.assertEqual(self.snapshot()['next_idx'],0)
        module2,restarted=self.fixture.coordinator()
        self.install(module2,restarted)
        restarted.analyze=Mock(return_value={'bot_status':'ANALYZING'})
        self.assertEqual(self.tick(module2,restarted)['wait_reason'],'TOP50_RANK_COMPLETE')
        self.assertEqual(self.snapshot()['next_idx'],1)
        self.assertEqual(self.tick(module2,restarted)['bot_status'],'ANALYZING')
        self.assertEqual(restarted.analyze.call_args.args[2],'HYPEUSDT')
        self.assertEqual(self.snapshot()['next_idx'],1)
        self.assertEqual(self.snapshot()['outcomes'],{'1':'HOLD'})
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM order_intents').fetchone()[0],1)
        restarted.screen.assert_not_called()
        restarted.market.get.assert_not_called()

    def test_rank_one_queues_exact_native_operation_and_uses_zip_prompt(self):
        for table in ('robot_candidates','robot_jobs','api_requests','research_browser_requests','robot_cycles'):
            self.db.execute('DELETE FROM '+table)
        module,co=self.fixture.coordinator()
        self.install(module,co)
        co.context_witness=lambda *args:{'fixture':True}
        co.neuro.analysis_presend_retry=lambda op:None
        fixture=self.fixture
        def native_ask(op,prompt,schema,validate,context,**kwargs):
            self.assertEqual(op,OP)
            self.assertEqual(prompt,ranking.prompt('BTCUSDT'))
            self.assertIn('"ARAH":"HOLD"',prompt)
            body,serialized,request_hash=fixture.source.request_body(op,prompt,SETUP_SCHEMA_V4,context)
            payload={**body,'request_sha256':request_hash}
            from agent.native_data_files import CONTEXT_SEPARATOR, SCHEMA_SEPARATOR
            original=prompt+CONTEXT_SEPARATOR+'fixture'+SCHEMA_SEPARATOR+body['marker']
            files=deliver_market_data_files(payload['context'],now=NOW)
            self.assertEqual([(item['timeframe'],item['closed_count']) for item in files],[('15m',200),('1h',200)])
            rendered=render_short_prompt(payload,original,files,now=NOW)
            self.assertTrue(rendered.startswith(prompt))
            final=final_json_prompt(payload,rendered)
            from agent.neurobro_reply import public_analysis_prompt
            self.assertEqual(final,public_analysis_prompt(payload))
            self.assertNotIn(payload['marker'],final)
            self.assertNotIn('Acuan percakapan',final)
            value=dict(symbol='BTCUSDT',side='HOLD',limit_entry=None,stop_loss=None,take_profit=None,risk_reward=None)
            validate(value)
            self.park()
            return value
        co.neuro.ask=Mock(side_effect=native_ask)
        with patch.object(module,'analysis_context',return_value=(fixture.context,None)), \
                patch.object(module,'completed_decision_fresh',return_value=None) as native_proof:
            result=self.tick(module,co)
        self.assertEqual(result['bot_status'],'HOLD')
        native_proof.assert_called_once()
        self.assertEqual(self.snapshot()['snapshot']['ranking'][0][0],'BTCUSDT')
        self.assertEqual(self.snapshot()['next_idx'],0)
        self.assertEqual(self.tick(module,co)['wait_reason'],'TOP50_RANK_COMPLETE')
        self.assertEqual(self.snapshot()['next_idx'],1)
        co.neuro.ask.assert_called_once()
        co.market.get.assert_called_once_with('ticker/24hr')

    def test_valid_long_reaches_existing_risk_and_creates_no_fixture_order(self):
        for table in ('robot_candidates','robot_jobs','api_requests','research_browser_requests','robot_cycles'):
            self.db.execute('DELETE FROM '+table)
        module,co=self.fixture.coordinator()
        self.install(module,co)
        co.context_witness=lambda *args:{'fixture':True}
        co.neuro.analysis_presend_retry=lambda op:None
        def ready(*a,**kw):
            self.park()
            return dict(symbol='BTCUSDT',side='LONG',limit_entry=100,stop_loss=99,take_profit=102,risk_reward=2)
        co.neuro.ask=Mock(side_effect=ready)
        co.gateway=Mock()
        co.gateway.submit.side_effect=AssertionError('No real or test order belongs in this fixture')
        with patch.object(module,'analysis_context',return_value=(self.fixture.context,object())), \
                patch.object(module,'completed_decision_fresh',return_value=None), \
                patch.object(module,'risk_check',return_value={'symbol':'BTCUSDT','entry':'100','sl':'99','tp':'102'}) as risk, \
                patch.object(module,'serialize_rules',return_value={}), patch.object(module,'preflight'), \
                patch.object(module,'stamp'), patch.object(module,'verify'):
            self.assertEqual(self.tick(module,co)['bot_status'],'READY_FOR_EXECUTION')
            self.assertEqual(self.tick(module,co)['wait_reason'],'TOP50_RANK_COMPLETE')
            risk.assert_called_once()
        self.assertEqual(self.fixture.row('robot_candidates')['status'],'READY_FOR_EXECUTION')
        self.assertEqual(self.snapshot()['next_idx'],1)
        co.gateway.submit.assert_not_called()
        co.neuro.ask.assert_called_once()
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM order_intents').fetchone()[0],1)

    def test_verified_input_failure_never_counts_as_hold(self):
        self.bind()
        self.db.execute("UPDATE robot_jobs SET state='COMPLETE' WHERE operation=?",(OP,))
        self.db.execute("UPDATE robot_candidates SET failure_code='CANDLE_COUNT_INVALID' WHERE id=?",(OP,))
        module,co=self.fixture.coordinator()
        self.install(module,co)
        self.assertIsNone(ranking._terminal(co,self.snapshot()['bindings']['1']))
        self.assertEqual(self.snapshot()['next_idx'],0)

    def test_rollover_freezes_clean_ranking_and_no_schema_migration(self):
        self.bind()
        before=self.db.execute('SELECT sql FROM sqlite_schema ORDER BY name').fetchall()
        module,co=self.fixture.coordinator()
        self.install(module,co)
        co.analyze=Mock(return_value={'bot_status':'ANALYZING'})
        next_day=AT+timedelta(days=1)
        with patch.object(ranking,'instant',return_value=next_day):
            self.assertEqual(ranking.step(co,ranking.trading_day(next_day),{},2)['bot_status'],'ANALYZING')
        co.screen.assert_not_called()
        self.assertEqual(self.db.execute('SELECT sql FROM sqlite_schema ORDER BY name').fetchall(),before)
        self.assertEqual(self.snapshot()['next_idx'],0)
        other=json.loads(self.db.execute('SELECT data FROM robot_cycles WHERE day=?',(ranking.trading_day(next_day),)).fetchone()[0])
        self.assertEqual(other['top50_day']['next_idx'],0)
        self.assertEqual(other['top50_rank']['symbol'],'BTCUSDT')

    def test_legacy_screen_method_cannot_send_or_claim_new(self):
        module,co=self.fixture.coordinator()
        co.neuro.ask=self.fixture.forbid
        co.claim=self.fixture.forbid
        result=co.screen(CYCLE,{'screen':-1},2,{},DAY,True)
        self.assertEqual(result['wait_reason'],'LEGACY_SCREENING_DISABLED')

    def test_missing_ticker_coverage_does_not_fall_back_to_screening(self):
        for table in ('robot_candidates','robot_jobs','api_requests','research_browser_requests','robot_cycles'):
            self.db.execute('DELETE FROM '+table)
        module,co=self.fixture.coordinator()
        self.install(module,co)
        co.market.get.return_value=self.rows[:-1]
        co.neuro.ask=self.fixture.forbid
        self.assertEqual(self.tick(module,co)['wait_reason'],'TOP50_MARKET_DATA_UNAVAILABLE')
        co.screen.assert_not_called()
        self.assertEqual(self.db.execute('SELECT count(*) FROM robot_jobs').fetchone()[0],0)

    def test_only_public_get_ticker_supported_with_no_parameters(self):
        from worker.market import Market
        from worker.core import Review
        transport=Mock(return_value=(200,{},self.rows))
        market=Market(transport=transport)
        self.assertEqual(market.get('ticker/24hr'),self.rows)
        transport.assert_called_once_with('GET','https://fapi.binance.com/fapi/v1/ticker/24hr',timeout=15)
        for endpoint, params in (('ticker/24hr','symbol=BTCUSDT'),('order','')):
            with self.assertRaises(Review):market.get(endpoint,params)

    def test_exposed_symbol_is_not_analyzed_but_hype_is_eligible(self):
        for table in ('robot_candidates','robot_jobs','api_requests','research_browser_requests','robot_cycles'):
            self.db.execute('DELETE FROM '+table)
        module,co=self.fixture.coordinator()
        self.install(module,co)
        co.exposed_symbols=lambda account:{'BTCUSDT'}
        co.analyze=Mock(return_value={'bot_status':'ANALYZING'})
        self.assertEqual(self.tick(module,co)['wait_reason'],'TOP50_SYMBOL_EXPOSED')
        self.assertEqual(self.snapshot()['outcomes'],{'1':'EXPOSED'})
        self.assertEqual(self.tick(module,co)['bot_status'],'ANALYZING')
        self.assertEqual(co.analyze.call_args.args[2],'HYPEUSDT')
        co.screen.assert_not_called()
