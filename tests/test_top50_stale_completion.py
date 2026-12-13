"""Replay native COMPLETE receipts without a second Send, model call or order."""
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import Mock, patch

from tests import test_analysis_response_recovery as fx
from worker import analysis_response_recovery as recovery, top50_screening as ranking
from worker.core import Review
from worker.futures_top50 import freeze_snapshot
from worker.neuroapi import SETUP_SCHEMA_V4, setup

CYCLE, DAY, NOW, OP = fx.CYCLE, fx.DAY, fx.NOW, fx.OP
STALE = 'STALE_MARKET_CONTEXT'
# Request to receipt took 197 s, crossing the next 15m boundary by 6 s.
BOUNDARY = NOW + 300


class RankedStaleCompletionTests(unittest.TestCase):
    def setUp(self):
        f = self.f = fx.AnalysisResponseRecoveryTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.db = db = f.db
        symbols = [f'RANK{i}USDT' for i in range(1, 51)]
        symbols[33] = 'BTCUSDT'
        market = dict(symbols=[dict(symbol=s, status='TRADING', contractType='PERPETUAL', quoteAsset='USDT')
                               for s in symbols])
        tickers = [dict(symbol=s, quoteVolume=str(1000-i), openTime=int(NOW*1000)-86_400_000,
                        closeTime=int(NOW*1000)-1) for i, s in enumerate(symbols)]
        at = datetime.fromtimestamp(NOW, timezone.utc)
        snap = freeze_snapshot(at, market, tickers, checked_at=at)
        self.binding = dict(cycle=CYCLE, operation=OP, symbol='BTCUSDT', day=DAY, rank=34, sha=snap['sha'])
        f.data.update(queue=[], seen=['BTCUSDT'], top50_rank=self.binding,
            top50_day=dict(mode=ranking.MODE, snapshot=snap, next_idx=33,
                bindings={'34':self.binding}, outcomes={str(i):'EXPOSED' for i in range(1,34)}))
        db.execute("UPDATE robot_cycles SET state='ACTIVE', data=?", (json.dumps(f.data),))
        f.body, serialized, f.request_hash = f.source.request_body(
            OP, ranking.prompt('BTCUSDT'), SETUP_SCHEMA_V4, f.context)
        f.payload = dict(f.body, request_sha256=f.request_hash)
        db.execute('UPDATE research_browser_requests SET request_body=?,request_sha256=?',
                   (serialized, f.request_hash))
        db.execute('UPDATE api_requests SET body_hash=?', (f.request_hash,))

    def direct(self, *, side='HOLD', received=BOUNDARY+6):
        f = self.f
        created = BOUNDARY-191
        self.db.execute("UPDATE api_requests SET state='PENDING', created=?,failure_code=NULL", (created,))
        reply = 'COIN: BTCUSDT\nARAH: ' + side
        if side == 'SHORT':
            reply += '\nENTRY: 100\nTP: 98\nSL: 101'
        if side == 'LONG':
            reply += '\nENTRY: 100\nTP: 102\nSL: 99'
        result, _, _ = recovery.validate_observation(f.provider,f.fixture(reply=reply),f.payload,f.created,now=NOW)
        for chart in result['chart_evidence']:
            chart['captured_at'] = fx.utc(created+45)
        f.provider._record_browser_response(OP,f.body,f.request_hash,result,SETUP_SCHEMA_V4,
            lambda value: setup(value,'BTCUSDT',require_declared_rr=False,require_gross_rr=False),
            f.context,received_at=received)
        f.provider.record_validation(OP,Review(STALE))
        self.db.execute("UPDATE robot_candidates SET failure_code=?", (STALE,))
        self.db.execute("UPDATE robot_jobs SET state='COMPLETE'")

    def prove(self, historical=False):
        return recovery.ranked_nonexecution(self.f.provider,self.binding,
            self.f.row('robot_candidates'),self.f.row('api_requests'),historical=historical)

    def assert_blocked(self, **kw):
        before = self.db.total_changes
        with self.assertRaises(Review):
            self.prove(**kw)
        self.assertEqual(self.db.total_changes,before)

    def test_direct_hold_consumes_only_bound_rank_and_resumes_at_current_epoch(self):
        self.direct()
        f = self.f
        before = {t:f.row(t) for t in ('robot_candidates','robot_jobs','api_requests',
                                     'research_browser_requests','research_browser_responses')}
        self.assert_blocked(historical=True)
        module,co = f.coordinator()
        co.execution_slots = lambda account,today: 1
        co.store.entries = lambda today: 1
        co.analyze = Mock(return_value={'next':'rank35'})
        with patch.object(module,'day',return_value=DAY),patch.object(module.time,'time',return_value=BOUNDARY+50), \
                patch.object(module,'account_state',return_value={}), \
                patch('agent.native_pending_review.review_then_advance',return_value=None):
            self.assertEqual(co._tick()['wait_reason'],'TOP50_RANK_COMPLETE')
            co.analyze.assert_not_called()
            self.assert_blocked()
            self.assertEqual(co._tick(),{'next':'rank35'})
        co.analyze.assert_called_once()
        self.assertEqual(co.analyze.call_args.args[0], DAY+':robot-v9:1')
        self.assertEqual(co.analyze.call_args.args[2], 'RANK35USDT')
        day = json.loads(f.row('robot_cycles')['data'])['top50_day']
        self.assertEqual(day['next_idx'],34)
        self.assertEqual(day['outcomes']['34'],'TECHNICAL_NOEXEC')
        self.assertEqual({t:f.row(t) for t in before},before)
        self.assertEqual(self.db.execute('SELECT count(*) FROM order_intents').fetchone()[0],1)
        self.db.execute("UPDATE robot_cycles SET data=json_set(data,'$.top50_day.outcomes.34','HOLD') WHERE id=?", (CYCLE,))
        self.assert_blocked(historical=True)
        self.db.execute("UPDATE robot_cycles SET data=json_set(data,'$.top50_day.outcomes.34','TECHNICAL_NOEXEC') WHERE id=?", (CYCLE,))
        self.db.execute('PRAGMA query_only=1')
        self.assertEqual(self.prove(historical=True),'TECHNICAL_NOEXEC')

    def test_direct_stale_long_and_short_can_only_end_as_noexec(self):
        for side in ('LONG','SHORT'):
            with self.subTest(side=side):
                self.direct(side=side)
                self.assertEqual(self.prove(),'TECHNICAL_NOEXEC')
                self.assertEqual(json.loads(self.f.row('api_requests')['output'])['side'],side)
                self.db.execute('DELETE FROM research_browser_responses')
                self.db.execute('UPDATE api_requests SET output=NULL')

    def test_later_clock_never_converts_a_fresh_receipt_into_stale_proof(self):
        self.direct(received=BOUNDARY-1)
        with patch.object(recovery.time,'time',return_value=BOUNDARY+86400):
            self.assert_blocked()

    def test_direct_path_refuses_unbound_tampered_or_ambiguous_state(self):
        self.direct()
        self.db.execute(recovery.SCHEMA)
        self.db.execute('CREATE TABLE analysis_continuation_grants(operation TEXT,state TEXT)')
        self.assertEqual(self.prove(),'TECHNICAL_NOEXEC')
        for statement in [
            "UPDATE api_requests SET state='PENDING'",
            "UPDATE api_requests SET failure_code=NULL",
            "UPDATE api_requests SET attempts=2",
            "UPDATE api_requests SET body_hash='bad'",
            "UPDATE api_requests SET output='{}'",
            "UPDATE robot_jobs SET state='PENDING'",
            "UPDATE robot_jobs SET symbol='ETHUSDT'",
            "UPDATE robot_candidates SET plan='{}'",
            "UPDATE robot_candidates SET failure_code='OTHER'",
            "UPDATE robot_candidates SET status='HOLD'",
            "DELETE FROM research_browser_responses",
            "UPDATE research_browser_responses SET assistant_sha256='bad'",
            "UPDATE research_browser_responses SET chart_evidence='[]'",
            "UPDATE research_browser_requests SET marker='wrong'",
            "UPDATE robot_cycles SET data=json_set(data,'$.seen',json('[]'))",
            "UPDATE robot_cycles SET data=json_set(data,'$.queue',json('[\"BTCUSDT\"]'))",
            "UPDATE robot_cycles SET data=json_set(data,'$.top50_rank.rank',35)",
            "INSERT INTO analysis_response_recoveries SELECT operation,body_hash,'bad','{}','{}','CONSUMED',created,created FROM api_requests",
            "INSERT INTO analysis_continuation_grants SELECT operation,'GRANTED' FROM api_requests",
            "INSERT INTO analysis_continuation_grants SELECT operation,'CLOSED' FROM api_requests",
            "UPDATE order_intents SET candidate_id=(SELECT operation FROM api_requests)",
            "UPDATE order_intents SET id=(SELECT operation FROM api_requests)",
        ]:
            with self.subTest(statement=statement):
                self.db.execute('SAVEPOINT change')
                try:
                    self.db.execute(statement)
                    self.assert_blocked()
                finally:
                    self.db.execute('ROLLBACK TO change')
                    self.db.execute('RELEASE change')

    def test_recovered_setup_still_requires_a_sealed_consumed_proof(self):
        self.f.consumed_stale_setup()
        self.assertEqual(self.prove(),'TECHNICAL_NOEXEC')
        self.db.execute("UPDATE analysis_response_recoveries SET proof_sha256='bad'")
        self.assert_blocked()
        self.db.execute('DELETE FROM analysis_response_recoveries')
        self.assert_blocked()

    def test_recovered_hold_rechecks_original_approval_and_consumption_clock(self):
        f = self.f
        self.assertEqual(recovery.recover_received_analysis(f.provider,f.fixture(),now=NOW),'RESUME_CACHED')
        f.provider.record_validation(OP,Review(STALE))
        with patch.object(recovery.time,'time',return_value=BOUNDARY+1):
            self.db.execute('BEGIN IMMEDIATE')
            recovery.record_analysis_candidate(self.db,(OP,CYCLE,'BTCUSDT','REJECTED',None,STALE))
            self.db.execute("UPDATE robot_jobs SET state='COMPLETE'")
            self.db.execute('UPDATE robot_cycles SET data=?',(json.dumps(f.data),))
            self.db.execute('COMMIT')
        self.assertEqual(self.prove(),'TECHNICAL_NOEXEC')
        self.db.execute('UPDATE analysis_response_recoveries SET updated=created')
        self.assert_blocked()
        self.db.execute('DELETE FROM analysis_response_recoveries')
        self.assert_blocked()
