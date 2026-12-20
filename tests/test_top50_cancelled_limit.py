"""Offline ranking regression for an accepted LIMIT canceled at zero fill."""
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import Mock

from agent import native_pending_review as pending
from tests import test_native_pending_review as native
from worker import top50_screening as ranking
from worker.futures_top50 import freeze_snapshot


class CancelledLimitRankTests(unittest.TestCase):
    def setUp(self):
        case = self.case = native.PendingReviewTests()
        case.setUp()
        self.addCleanup(case.tearDown)
        db, co = self.db, self.co = case.db, case.coordinator
        cycle = case.today + ':robot-v9:1'
        op = cycle + ':analysis-v9:BTCUSDT'
        case.operation = case.intent['intent_id'] = op
        plan = dict(proof='offline-native-proof:' + op, intent=case.intent)
        db.execute('UPDATE robot_candidates SET id=?,cycle=?,plan=?', (op, cycle, json.dumps(plan)))
        db.execute('UPDATE order_intents SET id=?,candidate_id=?,payload=?', (op, op, json.dumps(case.intent)))
        db.executescript('''
            CREATE TABLE robot_cycles(id TEXT PRIMARY KEY,day TEXT,entry_epoch INTEGER,state TEXT,data TEXT);
            CREATE TABLE robot_jobs(operation TEXT PRIMARY KEY,cycle TEXT,kind TEXT,symbol TEXT,state TEXT,risk_target TEXT);
        ''')
        at = datetime.fromtimestamp(case.now, timezone.utc)
        ms = int(case.now * 1000)
        symbols = ['BTCUSDT'] + ['TEST%dUSDT' % i for i in range(49)]
        catalog = [dict(symbol=s, status='TRADING', contractType='PERPETUAL', quoteAsset='USDT') for s in symbols]
        tickers = [dict(symbol=s, quoteVolume=str(100-i), openTime=ms-86400000, closeTime=ms-1)
                   for i, s in enumerate(symbols)]
        snap = freeze_snapshot(at, {'symbols': catalog}, tickers, checked_at=at)
        self.binding = dict(cycle=cycle, day=case.today, rank=1, symbol='BTCUSDT', sha=snap['sha'], operation=op)
        data = dict(queue=[], seen=['BTCUSDT'], top50_rank=self.binding, top50_day=dict(
            mode=ranking.MODE, snapshot=snap, next_idx=0, bindings={'1': self.binding}, outcomes={}))
        db.execute("INSERT INTO robot_cycles VALUES(?,?,1,'ACTIVE',?)", (cycle, case.today, json.dumps(data)))
        db.execute("INSERT INTO robot_jobs VALUES(?,?,'ANALYSIS','BTCUSDT','COMPLETE','5')", (op, cycle))
        db.execute("INSERT INTO api_requests VALUES(?,NULL,?,'COMPLETE',?,1,?,NULL)",
                   (op, 'b'*64, case.now-8000, '{"symbol":"BTCUSDT","side":"LONG"}'))
        co.save_cycle = lambda key, value, state: db.execute('UPDATE robot_cycles SET data=? WHERE id=?',
                                                            (json.dumps(value), key))
        co.analyze = Mock(side_effect=AssertionError('Repeated original analysis'))
        co.decision = 'BATALKAN'

    def step(self, slots=1):
        return ranking.step(self.co, self.case.today, {}, slots)['wait_reason']

    def test_reconciled_cancel_consumes_current_rank_once_without_repeating_io(self):
        self.assertEqual(self.step(0), 'ROBOT_CAPACITY_FULL')
        self.co.gateway.cancel_error = True
        with self.assertLogs('agent.native_pending_review', 'WARNING'):
            self.assertEqual(self.case.run_tick()['failure_code'], 'PENDING_REVIEW_OUTCOME_UNKNOWN')
        self.co.gateway.cancel_error = False
        self.co.gateway.status = 'CANCELED'
        self.case.run_tick()
        proof = self.case.claims()
        self.assertEqual(json.loads(proof[0]['result'])['resolution'], 'NATIVE_GATEWAY_RECONCILED')
        before = list(self.co.gateway.calls)
        changes = self.db.total_changes
        self.assertEqual(self.step(), 'TOP50_RANK_COMPLETE')
        self.assertEqual(self.db.total_changes, changes + 1)
        top = json.loads(self.db.execute('SELECT data FROM robot_cycles').fetchone()[0])['top50_day']
        self.assertEqual((top['next_idx'], top['outcomes']), (1, {'1': 'SETUP_VALIDATED'}))
        self.assertTrue(ranking._settled(self.co, self.binding, 'SETUP_VALIDATED'))
        self.assertEqual(self.case.claims(), proof)
        self.assertEqual(self.co.gateway.calls, before)
        self.assertEqual((self.co.ask_count, self.co.gateway.cancel_count), (1, 1))
        self.assertEqual(self.db.execute('SELECT count(*) FROM robot_entry_receipts').fetchone()[0], 0)
        self.co.analyze.assert_not_called()

    def test_only_exact_completed_zero_fill_proof_allows_advance(self):
        self.assertEqual(self.case.run_tick()['bot_status'], 'REJECTED')
        for change in (
            "UPDATE robot_candidates SET failure_code='OTHER_REJECTION'",
            "UPDATE order_intents SET payload='{}'",
            "UPDATE order_intents SET result=json_set(result,'$.filled_quantity','0.25')",
            "INSERT INTO robot_entry_receipts VALUES('hao-owned-fixture','BTCUSDT','day','time')",
            "UPDATE robot_jobs SET state='NEEDS_REVIEW'",
            "UPDATE api_requests SET body_hash='bad' WHERE operation LIKE 'pending-review-v1:%'",
            "UPDATE robot_cycles SET state='NEEDS_REVIEW'",
        ):
            with self.subTest(change=change):
                self.db.execute('SAVEPOINT tamper')
                try:
                    self.db.execute(change)
                    self.assertEqual(self.step(), 'TOP50_ANALYSIS_NEEDS_REVIEW')
                finally:
                    self.db.execute('ROLLBACK TO tamper')
                    self.db.execute('RELEASE tamper')
        with pending._journal(self.db, create=True) as journal:
            journal.execute("UPDATE pending_reviews SET state='NEEDS_REVIEW'")
            self.assertEqual(self.step(), 'TOP50_ANALYSIS_NEEDS_REVIEW')
            journal.execute("UPDATE pending_reviews SET state='COMPLETE'")
        self.assertEqual(self.step(), 'TOP50_RANK_COMPLETE')
        self.assertEqual((self.co.ask_count, self.co.gateway.cancel_count), (1, 1))
        self.co.analyze.assert_not_called()
