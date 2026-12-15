"""Exercise the native coordinator and its SQLite state without any live transports."""
import json
import sqlite3
from datetime import timedelta
from unittest import TestCase
from unittest.mock import Mock, patch

from tests import test_top50_release as release
from tests.test_agent_closed_candles_200 import native_context_200
from worker import carry_quota, top50_screening as ranking
from worker.core import DYNAMIC_RISK_MODEL, FEE_SOURCE, Review
from worker.neuroapi import SETUP_SCHEMA_V4
from worker.robot_store import RobotStore


class InterruptedAfterReply(BaseException):
    """Simulate process exit between the paid cache commit and candidate creation."""


class RepeatRoundsTests(TestCase):
    def setUp(self):
        self.case = release.RankedCoordinatorTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.db = self.case.db
        for table in ('robot_candidates', 'robot_jobs', 'api_requests', 'research_browser_requests',
                      'robot_cycles', 'order_intents'):
            self.db.execute('DELETE FROM ' + table)
        self.db.executescript(carry_quota.SCHEMA + '''
            CREATE TABLE robot_entry_receipts(id TEXT PRIMARY KEY,symbol TEXT,entry_day TEXT,confirmed_at TEXT);
            CREATE UNIQUE INDEX one_candidate ON robot_candidates(cycle,symbol);
        ''')
        self.at = release.AT
        self.account = dict(running_positions=0, running_symbols=[], open_entry_symbols=[])
        self.volume = Mock(return_value=self.case.rows)
        self.calls = []
        self.stop_after_reply = False
        self.restart()

    def restart(self):
        self.module, self.co = self.case.fixture.coordinator()
        self.case.install(self.module, self.co)
        store = RobotStore(self.db, initialize=False)
        self.co.store.entries = store.entries
        self.co.store.available_slots = store.available_slots
        # Restore the real coordinator's exposure and quota checks.
        del self.co.execution_slots, self.co.exposed_symbols
        self.co.market.get = self.volume
        self.co.neuro.analysis_presend_retry = lambda operation: None
        self.co.neuro.ask = self.offline_hold

    def context(self, market, symbol, risk, account, **kwargs):
        now = self.at.timestamp()
        ctx = native_context_200(now)
        ctx['symbol'] = symbol
        for frame in ctx['timeframes'].values():
            frame['symbol'] = symbol
        ctx['contract_rules'] = dict(symbol=symbol, source='Binance Futures /fapi/v1/exchangeInfo', observed_at=now)
        ctx['risk_constraints'] = dict(risk_model=DYNAMIC_RISK_MODEL, fee_source=FEE_SOURCE,
            fee_symbol=symbol, fee_observed_at=now, maximum_loss_at_sl_usdt=risk, target_loss_at_sl_usdt=risk)
        return ctx, None

    def offline_hold(self, operation, prompt, schema, validate, context, **kwargs):
        symbol = context['symbol']
        self.assertEqual(prompt, ranking.prompt(symbol))
        self.assertEqual(schema, SETUP_SCHEMA_V4)
        f = self.case.fixture
        body, raw, digest = f.source.request_body(operation, prompt, schema, context)
        now = self.at.timestamp()
        self.calls.append((operation, body['marker'], context['fetched_at']))
        self.db.execute('INSERT INTO research_browser_requests VALUES(?,?,?,?,?,?)',
                        (operation, f.source.BROWSER_PROVIDER, f.source.BROWSER_CONTRACT, digest, body['marker'], raw))
        self.db.execute("INSERT INTO api_requests(operation,body_hash,state,attempts,created) VALUES(?,?,'PENDING',1,?)",
                        (operation, digest, now))
        args = (self.db, operation, body['marker'], digest, ranking.trading_day(self.at), now)
        self.assertTrue(f.native.verify_dispatch(*args))
        value = dict(symbol=symbol, side='HOLD', limit_entry=None, stop_loss=None, take_profit=None, risk_reward=None)
        validate(value)
        self.db.execute("UPDATE api_requests SET state='COMPLETE',output=? WHERE operation=?", (json.dumps(value), operation))
        self.assertFalse(f.native.verify_dispatch(*args))
        if self.stop_after_reply:
            raise InterruptedAfterReply()
        return value

    def step(self):
        self.at += timedelta(seconds=45)
        m = self.module
        with patch.object(m, 'day', return_value=ranking.trading_day(self.at)), \
                patch.object(m.time, 'time', return_value=self.at.timestamp()), \
                patch.object(m, 'account_state', return_value=self.account), \
                patch('agent.native_pending_review.review_then_advance', return_value=None), \
                patch.object(m, 'analysis_context', self.context), \
                patch.object(m, 'completed_decision_fresh'), patch.object(ranking, 'instant', return_value=self.at):
            return self.co._tick()

    def complete_round(self, epoch):
        for symbol in list(self.case.catalog)[:50]:
            self.assertEqual(self.step()['bot_status'], 'HOLD')
            self.assertEqual(self.calls[-1][0], f'{release.DAY}:robot-v9:{epoch}:analysis-v9:{symbol}')
            self.assertEqual(self.step()['wait_reason'], 'TOP50_RANK_COMPLETE')
        self.assertEqual(self.case.snapshot()['next_idx'], 50)

    def test_three_passes_keep_one_snapshot_and_distinct_operations(self):
        self.complete_round(0)
        first = self.case.snapshot()
        self.assertEqual(first['outcomes'], {str(i): 'HOLD' for i in range(1, 51)})
        self.restart()
        self.complete_round(3)
        self.restart()
        self.complete_round(6)
        final = self.case.snapshot()
        self.assertEqual(final['snapshot'], first['snapshot'])
        self.assertEqual(len(final['completed_rounds']), 2)
        self.assertEqual(final['completed_rounds'][0]['bindings'], first['bindings'])
        self.assertEqual(final['completed_rounds'][1]['outcomes'], first['outcomes'])
        self.volume.assert_called_once_with('ticker/24hr')
        operations, markers, fetched = zip(*self.calls)
        self.assertEqual([len(set(values)) for values in (operations, markers, fetched)], [150, 150, 150])
        candidates = list(self.db.execute("SELECT * FROM robot_candidates"))
        self.assertEqual(len(candidates), 150)
        for candidate in candidates:
            self.assertTrue(ranking.ranked_candidate(self.co, candidate), candidate['id'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM order_intents').fetchone()[0], 0)
        self.assertEqual(self.co.store.entries(release.DAY), 0)

    def test_incomplete_journal_cannot_start_another_pass(self):
        self.complete_round(0)
        prior = self.case.snapshot()
        operation = prior['bindings']['25']['operation']
        self.db.execute("DELETE FROM api_requests WHERE operation=?", (operation,))
        self.restart()
        with self.assertRaisesRegex(Review, 'TOP50_BINDING_UNVERIFIED'):
            self.step()
        self.assertEqual(self.case.snapshot(), prior)
        self.assertEqual(len(self.calls), 50)
        self.volume.assert_called_once_with('ticker/24hr')

    def test_failure_between_archive_and_first_binding_rolls_back(self):
        self.complete_round(0)
        finished = self.case.snapshot()
        self.db.execute("""CREATE TEMP TRIGGER stop_new_cycle BEFORE INSERT ON robot_cycles
            BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'interrupted'):
            self.step()
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.case.snapshot(), finished)
        self.assertEqual(len(self.calls), 50)
        self.db.execute("DROP TRIGGER stop_new_cycle")
        self.restart()
        self.assertEqual(self.step()['bot_status'], 'HOLD')
        self.assertEqual(self.calls[-1][0], release.DAY + ':robot-v9:3:analysis-v9:BTCUSDT')

    def test_reserved_setup_keeps_its_slot_and_symbol(self):
        self.complete_round(0)
        prior = self.case.snapshot()
        binding = prior['bindings']['1']
        self.db.execute("UPDATE robot_candidates SET status='EXECUTION_BLOCKED' WHERE id=?", (binding['operation'],))
        self.db.execute("""UPDATE robot_cycles SET data=json_set(data,'$.top50_day.outcomes.1','SETUP_VALIDATED')
            WHERE id=?""", (binding['cycle'],))
        self.account['open_entry_symbols'] = ['XRPUSDT']
        self.assertEqual(self.step()['wait_reason'], 'ROBOT_CAPACITY_FULL')
        self.assertEqual(self.case.snapshot()['next_idx'], 50)
        self.account['open_entry_symbols'] = []
        self.assertEqual(self.step()['wait_reason'], 'TOP50_SYMBOL_EXPOSED')
        self.assertEqual(self.step()['bot_status'], 'HOLD')
        self.assertTrue(self.calls[-1][0].endswith(':3:analysis-v9:HYPEUSDT'))
        self.assertEqual(len(self.calls), 51)

    def test_restart_before_claim_and_after_cache_reuses_same_binding(self):
        self.complete_round(0)
        with patch.object(self.co, 'analyze', side_effect=InterruptedAfterReply):
            with self.assertRaises(InterruptedAfterReply):
                self.step()
        binding = self.case.snapshot()['bindings']['1']
        self.assertEqual(binding['operation'], release.DAY + ':robot-v9:3:analysis-v9:BTCUSDT')
        self.assertEqual(len(self.calls), 50)
        self.restart()
        self.stop_after_reply = True
        with self.assertRaises(InterruptedAfterReply):
            self.step()
        self.assertEqual(self.calls[-1][0], binding['operation'])
        self.assertEqual(self.case.snapshot()['bindings']['1'], binding)
        self.restart()
        self.stop_after_reply = False
        # The in-memory fixture has a complete API cache but no real browser receipt.
        with patch.object(self.module, 'source_evidence'):
            self.assertEqual(self.step()['bot_status'], 'HOLD')
        self.assertEqual(self.step()['wait_reason'], 'TOP50_RANK_COMPLETE')
        self.assertEqual(len(self.calls), 51)
        self.restart()
        self.assertEqual(self.step()['bot_status'], 'HOLD')
        self.assertTrue(self.calls[-1][0].endswith(':3:analysis-v9:HYPEUSDT'))
        self.volume.assert_called_once_with('ticker/24hr')

    def test_capacity_entry_epoch_and_wib_rollover(self):
        self.complete_round(0)
        finished = self.case.snapshot()
        self.account['open_entry_symbols'] = ['BTCUSDT', 'HYPEUSDT']
        self.assertEqual(self.step()['wait_reason'], 'ROBOT_CAPACITY_FULL')
        self.assertEqual(self.case.snapshot(), finished)
        self.account['open_entry_symbols'] = ['BTCUSDT']
        self.assertEqual(self.step()['wait_reason'], 'TOP50_SYMBOL_EXPOSED')
        self.assertEqual(self.case.snapshot()['outcomes'], {'1': 'EXPOSED'})
        self.account['open_entry_symbols'] = []
        self.db.execute("INSERT INTO robot_entry_receipts VALUES('one','AAAUSDT',?,'closed')", (release.DAY,))
        self.assertEqual(self.step()['bot_status'], 'HOLD')
        self.assertTrue(self.calls[-1][0].endswith(':4:analysis-v9:HYPEUSDT'))
        self.assertEqual(self.step()['wait_reason'], 'TOP50_RANK_COMPLETE')
        self.db.execute("INSERT INTO robot_entry_receipts VALUES('two','BBBUSDT',?,'closed')", (release.DAY,))
        self.assertEqual(self.step()['wait_reason'], 'ROBOT_CAPACITY_FULL')
        previous = self.case.snapshot()
        self.assertEqual(len(self.calls), 51)
        self.volume.assert_called_once_with('ticker/24hr')
        self.at = self.at.replace(hour=16, minute=59, second=30)
        close_ms = int((self.at.timestamp() + 45) * 1000) - 1
        for row in self.case.rows:
            row.update(openTime=close_ms - 86_399_999, closeTime=close_ms)
        self.case.rows[2]['quoteVolume'] = '9999'
        self.restart()
        self.assertEqual(self.step()['bot_status'], 'HOLD')
        tomorrow = ranking.trading_day(self.at)
        self.assertNotEqual(tomorrow, release.DAY)
        self.assertEqual(self.calls[-1][0], tomorrow + ':robot-v9:0:analysis-v9:TEST0USDT')
        self.assertEqual(self.volume.call_count, 2)
        self.assertEqual(self.case.snapshot(), previous)


class RepeatReceiptTests(TestCase):
    def test_terminal_noexec_can_be_audited_but_never_reopened(self):
        from tests import test_analysis_mini_unknown_settlement as recovery
        from worker.analysis_technical_settlement import _rank, technical_terminal_outcome

        # Use the native, two-observation settlement fixture. The other 49
        # ranks were skipped for exposure and have no paid operations.
        case = recovery.MiniUnknownSettlementTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        now = recovery.NOW
        self.assertEqual(case.observe(case.capture(now+905, 'c'), now+907), 'WAITING')
        self.assertEqual(case.observe(case.capture(now+958, 'd'), now+960), 'SETTLED')
        _, co = case.f.coordinator()
        co.neuro = case.provider
        co.store.entries = lambda _: 0
        co.analyze = Mock(side_effect=AssertionError('must commit a fresh binding before dispatch'))
        self.assertEqual(ranking.step(co, recovery.DAY, {}, 2)['wait_reason'], 'TOP50_FRESH_ANALYSIS_PENDING')
        self.assertIsNone(technical_terminal_outcome(case.provider, case.binding))
        # Restart, with a first fill in the meantime. Normal quota logic now
        # allows only one slot. The reanalysis still uses the reserved ID.
        from types import SimpleNamespace
        self.case = SimpleNamespace(fixture=case.f)
        self.db = case.db
        self.at = release.AT + timedelta(seconds=1020)
        self.calls = []
        self.stop_after_reply = False
        module, co = case.f.coordinator()
        co.store.entries = lambda _: 1
        co.neuro.analysis_presend_retry = lambda op: None
        co.neuro.ask = RepeatRoundsTests.offline_hold.__get__(self)
        co.execution_slots = lambda account, today: 1
        with patch.object(module, 'day', return_value=recovery.DAY), \
                patch.object(module, 'account_state', return_value={}), \
                patch('agent.native_pending_review.review_then_advance', return_value=None), \
                patch.object(module, 'analysis_context', RepeatRoundsTests.context.__get__(self)), \
                patch.object(module, 'completed_decision_fresh'), \
                patch.object(module.time, 'time', return_value=self.at.timestamp()):
            self.assertEqual(co._tick()['bot_status'], 'HOLD')
            self.assertEqual(co._tick()['wait_reason'], 'TOP50_RANK_COMPLETE')
        self.assertEqual(len(self.calls), 1)
        operation, marker, fetched = self.calls[0]
        self.assertEqual(operation, recovery.DAY + ':robot-v9:2:analysis-v9:BTCUSDT')
        self.assertNotEqual(marker, case.f.body['marker'])
        self.assertNotEqual(fetched, case.f.context['fetched_at'])
        self.assertEqual(json.loads(case.f.row('robot_cycles')['data'])['top50_day']['outcomes'], {'1': 'HOLD'})
        co.analyze = Mock(return_value={'bot_status': 'ANALYZING'})
        anchor = case.f.row('robot_cycles')
        data = json.loads(anchor['data'])
        top = data['top50_day']
        top['outcomes'].update({str(i): 'EXPOSED' for i in range(2, 51)})
        top['next_idx'] = 50
        case.db.execute('UPDATE robot_cycles SET data=? WHERE id=?', (json.dumps(data), anchor['id']))
        self.assertEqual(ranking.step(co, recovery.DAY, {}, 2)['bot_status'], 'ANALYZING')
        co.analyze.assert_called_once()
        new_cycle, selected, symbol = co.analyze.call_args.args[:3]
        self.assertEqual((new_cycle, symbol), (recovery.DAY + ':robot-v9:4', 'BTCUSDT'))
        self.assertNotEqual(selected['top50_rank']['operation'], recovery.OP)
        original = dict(case.db.execute('SELECT * FROM robot_cycles WHERE id=?', (anchor['id'],)).fetchone())
        self.assertEqual(_rank(case.db, original, recovery.OP, pending=False)[::2], (case.binding, None))
        with self.assertRaises(Review):
            _rank(case.db, original, recovery.OP, pending=True)
        self.assertIsNone(technical_terminal_outcome(case.provider, case.binding))
        self.assertEqual(case.f.row('api_requests')['state'], recovery.STATE)
        with self.assertRaises(Review):
            recovery.record_return(case.provider, case.grant, dict(kind='late_result'), now=now+970)
