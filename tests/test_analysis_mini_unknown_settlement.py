import copy
from datetime import datetime, timezone
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests import test_analysis_continuation as fixture
from worker import analysis_mini_unknown_settlement as target, top50_screening as ranking
from worker.analysis_continuation import (
    _observation_semantics, active_grant, admit, record_return, retry_not_sent,
)
from worker.analysis_response_recovery import digest, resume_uncertain_analysis, sha, wire
from worker.analysis_technical_settlement import OUTCOME, STATE, technical_terminal_outcome
from worker.core import Review
from worker.futures_top50 import freeze_snapshot
from worker.neuroapi import SETUP_SCHEMA_V4


NOW, DAY, OP, CYCLE = fixture.NOW, fixture.DAY, fixture.OP, fixture.CYCLE


class _SettlementFixture:
    reply = 'Volume dan invalidasi belum memberikan keputusan akhir.'
    reason = target.REASON

    def setUp(self):
        fx = fixture.AnalysisContinuationTests()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.f, self.db, self.provider = fx.f, fx.db, fx.provider
        f = self.f
        f.body, request, f.request_hash = fx.source.request_body(OP, ranking.prompt('BTCUSDT'),
                                                                  SETUP_SCHEMA_V4, f.context)
        f.payload = dict(f.body, request_sha256=f.request_hash)
        self.db.execute('UPDATE research_browser_requests SET request_sha256=?,marker=?,request_body=?',
                        (f.request_hash, f.body['marker'], request))
        self.db.execute('UPDATE api_requests SET body_hash=?', (f.request_hash,))
        symbols = ['BTCUSDT'] + [f'TEST{i}USDT' for i in range(49)]
        market = dict(symbols=[dict(symbol=s, status='TRADING', contractType='PERPETUAL', quoteAsset='USDT')
                               for s in symbols])
        tickers = [dict(symbol=s, quoteVolume=str(1000-i), openTime=int(NOW*1000)-86_400_000,
                        closeTime=int(NOW*1000)-1) for i, s in enumerate(symbols)]
        at = datetime.fromtimestamp(NOW, timezone.utc)
        snap = freeze_snapshot(at, market, tickers, checked_at=at)
        self.binding = dict(cycle=CYCLE, operation=OP, symbol='BTCUSDT', day=DAY, rank=1, sha=snap['sha'])
        f.data['top50_rank'] = self.binding
        f.data['queue'] = []
        f.data['top50_day'] = dict(mode=ranking.MODE, snapshot=snap, next_idx=0,
                                  bindings={'1': self.binding}, outcomes={})
        self.db.execute('UPDATE robot_cycles SET data=?', (wire(f.data),))
        self.source = f.fixture(reply=self.reply, approval=False)
        self.source['observation']['room_witness']['journal_url_matches'] = True
        self.source['observation']['row_offset'] = 10
        prefix = digest(dict(operation=OP, request_sha256=self.f.request_hash))[:16]
        source_pin = self.source['capture_sha256']
        self.source.update(row_count=14, last_loaded_row_role='assistant', last_loaded_reply_complete=True,
                           capture_name=f'received-analysis-observation-{prefix}-{source_pin}.json',
                           last_loaded_reply_sha256=sha(self.source['observation']['rows'][-1]['text']))
        self.f.seal(self.source)
        self.grant = admit(self.provider, self.source, now=NOW)
        self.close(self.grant, NOW+2, reason=self.reason)

    def entry(self, name, value):
        raw = wire(value)
        return dict(name=name, sha256=sha(raw), bytes=len(raw.encode()), value=value)

    def close(self, grant, returned, *, attempt=1, reason=target.REASON):
        base = 'analysis-continuation-' + grant['grant_id'] + ('' if attempt == 1 else '.'+str(attempt))
        previous = getattr(self, 'disposition', {})
        self.admission = self.entry(base+'.admitted.json', dict(grant=grant, attempt=attempt,
            previous_not_sent_sha256=previous.get('sha256'), current_capture=grant['source_capture_name'],
            admitted_at=returned-1))
        value = dict(kind='NATIVE_ANALYSIS_CONTINUATION_NOT_SENT_V1', operation=OP,
            request_sha256=self.f.request_hash, grant_id=grant['grant_id'], reason=reason,
            exception_class='ReplyIncomplete' if reason == target.NO_PROGRESS else 'DialogueError',
            send_attempted=False, new_intent_written=False,
            upload_started=False, closed_at=returned-.5,
            admission={k: self.admission[k] for k in ('name','sha256','bytes')})
        self.disposition = self.entry(base+'.closed-not-sent.json', value)
        record_return(self.provider, grant, dict(value, disposition=self.disposition), now=returned)

    def capture(self, observed, pin):
        envelope = copy.deepcopy(self.source)
        proof = envelope['observation']
        old = proof['receipt_files']
        semantics = digest(_observation_semantics(proof))
        proof.update(observed_at=observed, finished_at=observed+1)
        grant = self.admission['value']['grant']
        native_source = dict(name=grant['source_capture_name'], sha256=grant['source_capture_sha256'],
                             bytes=grant['source_capture_bytes'], semantics_sha256=semantics)
        proof['continuation_not_sent'] = dict(kind='NATIVE_ANALYSIS_CONTINUATION_NOT_SENT_CUSTODY_V1',
            grant_id=grant['grant_id'], latest_attempt=self.admission['value']['attempt'], admission=self.admission,
            disposition=self.disposition, admitted_capture=native_source, intent_chain_sha256=digest(old),
            source_semantics_sha256=semantics, current_semantics_sha256=semantics,
            mutation_markers=dict(upload_started=False, send_attempted=False, completed=False))
        prefix = digest(dict(operation=OP, request_sha256=self.f.request_hash))[:16]
        envelope.update(capture_name=f'received-analysis-observation-{prefix}-{pin * 64}.json', capture_sha256=pin*64)
        return self.f.seal(envelope)

    def observe(self, capture, now, *, permitted=lambda: True):
        return target.observe_mini_unknown(self.provider, capture, active_grant(self.db, OP), now=now,
                                           permitted=permitted)

class MiniUnknownSettlementTests(_SettlementFixture, unittest.TestCase):
    def test_renewed_clock_does_not_stop_noexec_at_fixed_original_bound(self):
        early = self.capture(NOW+500, 'a')
        self.assertEqual(self.observe(early, NOW+502), 'WAITING')
        source = self.capture(NOW+906, 'b')
        renewed = retry_not_sent(self.provider, source, now=NOW+908)
        self.assertGreater(renewed['expires_at'], NOW+950)
        self.close(renewed, NOW+910, attempt=2)
        first = self.capture(NOW+911, 'c')
        self.assertEqual(self.observe(first, NOW+913), 'WAITING')
        self.assertEqual(self.observe(self.capture(NOW+955, 'd'), NOW+957), 'WAITING')
        self.assertEqual(self.observe(self.capture(NOW+957, 'c'), NOW+959), 'WAITING')
        self.assertEqual(self.observe(self.capture(NOW+957, 'e'), NOW+959), 'SETTLED')
        self.assertIsNone(active_grant(self.db, OP))
        self.assertEqual(self.f.row('api_requests')['state'], STATE)
        self.assertIsNone(self.f.row('api_requests')['output'])
        self.assertIsNone(self.db.execute('SELECT 1 FROM research_browser_responses').fetchone())
        self.assertIsNone(self.db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(OP,)).fetchone())
        self.assertEqual(technical_terminal_outcome(self.provider, self.binding), OUTCOME)
        audit = self.db.execute('SELECT state,response FROM analysis_continuation_returns ORDER BY sequence').fetchall()
        self.assertEqual([r['state'] for r in audit], ['NOT_SENT','CLOCK_RENEWED_AFTER_PROVED_NOT_SENT','NOT_SENT'])
        self.assertEqual(json.loads(audit[-1]['response'])['reason'], target.REASON)
        with self.assertRaises(Review):
            record_return(self.provider, renewed, dict(kind='late_result'), now=NOW+960)
        late = dict(operation=OP, marker=self.f.payload['marker'], request_sha256=self.f.request_hash,
            response_id='late-native-long', assistant_text='COIN: BTCUSDT\nARAH: LONG\nENTRY: 100\nTP: 104\nSL: 98',
            output=dict(symbol='BTCUSDT', side='LONG', limit_entry=100, take_profit=104, stop_loss=98, risk_reward=2),
            chart_evidence=self.source['observation']['receipt_files']['native.intent.json']['value']['followup_chart_evidence'])
        with self.assertRaises(Review):
            self.provider._record_browser_response(OP, self.f.body, self.f.request_hash, late, SETUP_SCHEMA_V4,
                self.f.forbid, self.f.context, received_at=NOW+960, recovery=True)

        _, coordinator = self.f.coordinator()
        coordinator.neuro = self.provider
        coordinator.store.entries = lambda _: 0
        coordinator.analyze = Mock(return_value={'bot_status': 'ANALYZING'})
        self.assertEqual(ranking.step(coordinator, DAY, {}, 2)['wait_reason'], 'TOP50_FRESH_ANALYSIS_PENDING')
        coordinator.analyze.assert_not_called()
        self.assertEqual(ranking.step(coordinator, DAY, {}, 2)['bot_status'], 'ANALYZING')
        coordinator.analyze.assert_called_once()
        cycle, selected, symbol = coordinator.analyze.call_args.args[:3]
        self.assertEqual((cycle, symbol), (DAY + ':robot-v9:2', 'BTCUSDT'))
        top = json.loads(self.f.row('robot_cycles')['data'])['top50_day']
        self.assertEqual((top['next_idx'], top['outcomes']), (0, {}))
        self.assertEqual(top['technical_retries'], {selected['top50_rank']['operation']: self.binding})
        self.assertIsNone(technical_terminal_outcome(self.provider, self.binding))

    def test_runtime_holdoff_precedes_existing_retry_and_wrong_receipt_fails_closed(self):
        envelope = self.capture(NOW+500, 'a')
        self.provider.observe_received_analysis = lambda operation: envelope
        self.provider.continue_received_analysis = Mock(side_effect=self.f.forbid)
        coordinator = SimpleNamespace(neuro=self.provider, db=self.db, allowed=lambda _: True,
            store=SimpleNamespace(report=lambda status, account, **kwargs: kwargs))
        with patch('worker.analysis_response_recovery.time.time', return_value=NOW+502):
            self.assertEqual(resume_uncertain_analysis(coordinator, DAY, {}, only_operation=OP)['wait_reason'],
                             'ANALYSIS_MINI_UNKNOWN_RECOVERY_PENDING')
        self.provider.continue_received_analysis.assert_not_called()
        wrong = copy.deepcopy(envelope)
        wrong['observation']['continuation_not_sent']['mutation_markers']['upload_started'] = True
        with self.assertRaises(Review):
            self.observe(self.f.seal(wrong), NOW+502)
        self.assertEqual(active_grant(self.db, OP)['state'], 'NOT_SENT')

    def test_current_review_takes_precedence_over_observation_but_same_reply_alone_does_not(self):
        envelope = self.capture(NOW+500, 'a')
        proof = envelope['observation']
        reviewed = dict(reply_sha256=self.grant['reply_sha256'], transcript_sha256=digest(proof['rows']))
        proof['review_receipts'] = [dict(value=reviewed)]
        self.assertIsNone(self.observe(self.f.seal(envelope), NOW+502))
        self.assertEqual(active_grant(self.db, OP)['state'], 'NOT_SENT')
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='analysis_mini_unknown_observations'").fetchone())
        reviewed['transcript_sha256'] = 'e'*64
        self.assertFalse(target._current_review(proof, self.grant))

    def test_owner_risk_can_change_while_the_noexec_observation_is_pending(self):
        self.db.execute("UPDATE robot_settings SET risk='7' WHERE id=1")
        self.assertEqual(self.observe(self.capture(NOW+910, 'a'), NOW+912), 'WAITING')
        self.db.execute("UPDATE robot_settings SET risk='9' WHERE id=1")
        self.assertEqual(self.observe(self.capture(NOW+958, 'b'), NOW+960), 'SETTLED')
        self.assertEqual(tuple(self.db.execute('SELECT enabled,risk FROM robot_settings').fetchone()), (1, '9'))
        journal = self.db.execute('SELECT preimage FROM analysis_response_recoveries').fetchone()
        self.assertEqual(json.loads(journal['preimage'])['robot_settings']['risk'], '9')
        self.assertEqual(technical_terminal_outcome(self.provider, self.binding), OUTCOME)


class RetryGuards(_SettlementFixture, unittest.TestCase):
    # The EVAA conditional wording on the fixture's bound symbol. Numeric
    # JSON cannot turn a retrace and failed reclaim into a live entry.
    reply = ('Entry perlu menunggu retrace. ENTRY: $0,5030 selepas harga naik semula '
             'ke kawasan $0,5010-$0,5040 dan gagal reclaim. '
             'SL: $0,5210 - di atas swing/wick sekitar $0,5172. TP: $0,4670, kemudian $0,4520.\n'
             '{"COIN":"BTCUSDT","ARAH":"SHORT","ENTRY":"0.5030","SL":"0.5210"}')

    def setUp(self):
        super().setUp()
        self.assertEqual(self.observe(self.capture(NOW+905, 'c'), NOW+907), 'WAITING')
        self.assertEqual(self.observe(self.capture(NOW+958, 'd'), NOW+960), 'SETTLED')
        _, self.co = self.f.coordinator()
        self.co.analyze = Mock(side_effect=self.f.forbid)

    def state(self):
        return json.loads(self.f.row('robot_cycles')['data'])['top50_day']

    def step(self, available=1):
        return ranking.step(self.co, DAY, {}, available)['wait_reason']

    def test_proved_technical_stop_never_overrides_exposure_or_full_capacity(self):
        before = self.state()
        self.assertEqual(self.step(available=0), 'ROBOT_CAPACITY_FULL')
        self.assertEqual(self.state(), before)
        self.co.exposed_symbols = lambda account: {'BTCUSDT'}
        self.assertEqual(self.step(), 'TOP50_SYMBOL_EXPOSED')
        self.assertEqual(self.state()['outcomes'], {'1': OUTCOME})
        self.assertEqual(self.state()['bindings']['1'], self.binding)

    def test_new_entry_or_exposure_before_resume_stops_dispatch(self):
        self.assertEqual(self.step(), 'TOP50_FRESH_ANALYSIS_PENDING')
        current = self.state()
        self.co.store.entries = lambda _: 2
        self.assertEqual(self.step(), 'ROBOT_CAPACITY_FULL')
        self.co.store.entries = lambda _: 1
        self.co.exposed_symbols = lambda account: {'BTCUSDT'}
        self.assertEqual(self.step(), 'TOP50_BOUND_SYMBOL_EXPOSED')
        self.assertEqual(self.state(), current)
        self.assertIsNone(self.db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(OP,)).fetchone())

    def test_restart_rechecks_original_proof_and_rejects_tampering(self):
        self.assertEqual(self.step(), 'TOP50_FRESH_ANALYSIS_PENDING')
        original = self.state()
        self.db.execute("UPDATE analysis_response_recoveries SET proof_sha256='broken'")
        with self.assertRaises(Review):
            self.step()
        self.assertEqual(self.state(), original)
        self.assertEqual(len(list(self.db.execute('SELECT * FROM api_requests'))), 1)

    def test_retry_identity_must_remain_linked_to_its_proved_original(self):
        self.assertEqual(self.step(), 'TOP50_FRESH_ANALYSIS_PENDING')
        data = json.loads(self.f.row('robot_cycles')['data'])
        active = data['top50_day']
        retry = active['bindings']['1']['operation']
        active['technical_retries'][retry]['rank'] = 2
        self.db.execute('UPDATE robot_cycles SET data=? WHERE id=?', (json.dumps(data), CYCLE))
        with self.assertRaisesRegex(Review, 'TOP50_BINDING_UNVERIFIED'):
            self.step()

    def test_second_failure_defers_explicitly_without_another_attempt(self):
        self.assertEqual(self.step(), 'TOP50_FRESH_ANALYSIS_PENDING')
        retry = self.state()['bindings']['1']
        with patch.object(ranking, '_terminal', return_value=OUTCOME) as validated:
            self.assertEqual(self.step(), 'TOP50_TECHNICAL_RETRY_DEFERRED')
            validated.assert_called_once_with(self.co, retry)
        self.assertEqual(self.state()['outcomes'], {'1': OUTCOME})
        self.assertEqual(self.state()['next_idx'], 1)
        self.assertEqual(self.state()['technical_retries'], {retry['operation']: self.binding})

    def test_day_change_before_reservation_rolls_back_both_bindings(self):
        initial = self.state()
        self.co.allowed = lambda today: not self.db.in_transaction
        self.co.pause_reason = lambda: 'ROBOT_DAY_CHANGED'
        self.assertEqual(self.step(), 'ROBOT_DAY_CHANGED')
        self.assertEqual(self.state(), initial)
        self.assertEqual(self.db.execute("SELECT count(*) FROM robot_cycles").fetchone()[0], 1)


class NoProgressTests(_SettlementFixture, unittest.TestCase):
    reason = target.NO_PROGRESS
    reply = ('Tidak ada bagian lampiran yang tampak tidak terbaca. '
             'Harga pada dua screenshot juga berbeda sedikit karena diambil pada momen berbeda. '
             'Keputusan tetap HOLD - lonjakan dan wick BTC masih terlalu tajam untuk entry scalp yang terkonfirmasi. '
             '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}')

    def reviewed(self, at, pin):
        envelope = self.capture(at, pin)
        sealed = self.f.fixture(reply=self.reply, approval=True, reviewed_at=NOW+1,
            mini_decision=dict(action='HOLD', symbols=['BTCUSDT'], question=''))
        envelope['observation']['review_receipts'] = sealed['observation']['review_receipts']
        return self.f.seal(envelope)

    def resume(self, envelope, at):
        self.provider.observe_received_analysis = lambda operation: envelope
        self.provider.continue_received_analysis = Mock(side_effect=self.f.forbid)
        co = SimpleNamespace(neuro=self.provider, db=self.db, allowed=lambda _: True,
            store=SimpleNamespace(report=lambda status, account, **kwargs: kwargs))
        with patch('worker.analysis_response_recovery.time.time', return_value=at):
            status = resume_uncertain_analysis(co, DAY, {}, only_operation=OP)
        self.provider.continue_received_analysis.assert_not_called()
        return status['wait_reason']

    def test_approved_stale_hold_keeps_native_answer_and_releases_exactly_one_rank(self):
        from worker.analysis_response_recovery import received_nonexecuted, TERMINAL
        self.assertEqual(self.resume(self.reviewed(NOW+965, 'c'), NOW+967),
                         'ANALYSIS_RECEIVED_STALE_REPLACEMENT_PENDING')
        self.assertEqual(self.f.row('api_requests')['state'], TERMINAL)
        self.assertEqual(self.f.row('research_browser_responses')['assistant_text'], self.reply)
        self.assertTrue(received_nonexecuted(self.db, self.f.row('robot_candidates')))
        self.assertIsNone(active_grant(self.db, OP))
        self.assertEqual(self.db.execute('SELECT count(*) FROM analysis_continuation_returns').fetchone()[0], 1)
        self.assertIsNone(self.db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(OP,)).fetchone())
        _, co = self.f.coordinator()
        co.neuro = self.provider
        co.store.entries = lambda _: 0
        co.analyze = Mock(return_value={'bot_status':'ANALYZING'})
        self.assertEqual(ranking.step(co, DAY, {}, 2)['wait_reason'], 'TOP50_RANK_COMPLETE')
        self.assertEqual(ranking.step(co, DAY, {}, 2)['bot_status'], 'ANALYZING')
        co.analyze.assert_called_once()
        self.assertEqual(co.analyze.call_args.args[2], 'TEST0USDT')
        self.assertEqual(json.loads(self.f.row('robot_cycles')['data'])['top50_day']['outcomes'], {'1':OUTCOME})
        self.db.execute("UPDATE analysis_response_recoveries SET proof_sha256='invalid'")
        self.assertFalse(received_nonexecuted(self.db, self.f.row('robot_candidates')))

    def test_current_hold_uses_fresh_cached_path_without_duplicate(self):
        self.assertEqual(self.resume(self.reviewed(NOW+10, 'c'), NOW+12), 'ANALYSIS_RECEIVED_RESUME_PENDING')
        self.assertEqual(self.f.row('api_requests')['state'], 'COMPLETE')
        self.assertEqual(json.loads(self.f.row('api_requests')['output'])['side'], 'HOLD')

    def test_malformed_custody_never_releases_approved_stale_turn(self):
        for key in ('send_attempted', 'upload_started', 'completed'):
            with self.subTest(key=key):
                bad = self.reviewed(NOW+965, 'c')
                bad['observation']['continuation_not_sent']['mutation_markers'][key] = True
                self.assertEqual(self.resume(self.f.seal(bad), NOW+967), 'ANALYSIS_RESPONSE_RECOVERY_UNVERIFIED')
                self.assertEqual(active_grant(self.db, OP)['state'], 'NOT_SENT')
                self.assertIsNone(self.db.execute('SELECT 1 FROM research_browser_responses').fetchone())

    def test_lost_return_with_already_approved_hold_keeps_the_original_unknown(self):
        from worker.analysis_continuation import recover_lost_not_sent
        # Represent the worker losing HTTP after the actor durably closed.
        self.db.execute("UPDATE analysis_continuation_grants SET state='UNKNOWN', result=NULL")
        self.db.execute("UPDATE analysis_continuation_returns SET state='UNKNOWN', response=NULL")
        self.assertTrue(recover_lost_not_sent(self.provider, self.reviewed(NOW+965, 'c'), now=NOW+967))
        self.assertEqual(active_grant(self.db, OP)['state'], 'NOT_SENT')
        self.assertEqual(self.resume(self.reviewed(NOW+980, 'd'), NOW+982),
                         'ANALYSIS_RECEIVED_STALE_REPLACEMENT_PENDING')
        history = self.db.execute('SELECT state FROM analysis_continuation_returns ORDER BY sequence')
        self.assertEqual([r['state'] for r in history],
                         ['UNKNOWN', 'NATIVE_NOT_SENT_RECEIPT_RECONCILED', 'NOT_SENT'])

    def test_ambiguous_reply_requires_two_observations_and_never_becomes_hold(self):
        self.assertEqual(self.resume(self.capture(NOW+800, 'a'), NOW+802),
                         'ANALYSIS_CLARIFICATION_RECOVERY_PENDING')
        self.assertEqual(self.resume(self.capture(NOW+910, 'b'), NOW+912),
                         'ANALYSIS_CLARIFICATION_RECOVERY_PENDING')
        self.assertEqual(self.resume(self.capture(NOW+951, 'c'), NOW+953),
                         'ANALYSIS_CLARIFICATION_RECOVERY_PENDING')
        self.assertEqual(self.resume(self.capture(NOW+960, 'd'), NOW+962),
                         'ANALYSIS_TECHNICAL_NOEXEC_REPLACEMENT_PENDING')
        self.assertEqual(technical_terminal_outcome(self.provider, self.binding), OUTCOME)
        self.assertIsNone(self.db.execute('SELECT 1 FROM research_browser_responses').fetchone())
        self.assertIsNone(active_grant(self.db, OP))
        journal = self.f.row('analysis_response_recoveries')
        self.assertEqual(journal['phase'], target.NO_PROGRESS_PHASE)
        proof = json.loads(journal['proof'])
        self.assertEqual(proof['continuation_reason'], self.reason)
        self.assertNotIn('mini_outcome', proof)
        # A provable market HOLD must not be debated again, even when
        # the missing Mini review itself can only be retired as technical.
        _, co = self.f.coordinator()
        co.analyze = Mock(side_effect=self.f.forbid)
        self.assertEqual(ranking.step(co, DAY, {}, 2)['wait_reason'], 'TOP50_RANK_COMPLETE')
        self.assertEqual(json.loads(self.f.row('robot_cycles')['data'])['top50_day']['outcomes'], {'1': OUTCOME})
        with self.assertRaises(Review):
            record_return(self.provider, self.grant, dict(kind='late_result'), now=NOW+965)

    def test_approval_arriving_between_observations_wins_over_technical_expiry(self):
        self.assertEqual(self.resume(self.capture(NOW+910, 'b'), NOW+912),
                         'ANALYSIS_CLARIFICATION_RECOVERY_PENDING')
        self.assertEqual(self.resume(self.reviewed(NOW+960, 'd'), NOW+962),
                         'ANALYSIS_RECEIVED_STALE_REPLACEMENT_PENDING')
        self.assertEqual(self.f.row('research_browser_responses')['assistant_text'], self.reply)


class TechnicalNoProgressTests(_SettlementFixture, unittest.TestCase):
    reason = target.NO_PROGRESS
    reply = ('Lampiran CSV belum terbaca. '
             '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}')

    def test_actual_unreadability_despite_mini_hold_never_becomes_market_hold(self):
        sealed = self.f.fixture(reply=self.reply, approval=True, reviewed_at=NOW+1,
            mini_decision=dict(action='HOLD', symbols=['BTCUSDT'], question=''))
        for at, pin, expected in ((NOW+905, 'c', 'WAITING'), (NOW+958, 'd', 'SETTLED')):
            envelope = self.capture(at, pin)
            envelope['observation']['review_receipts'] = sealed['observation']['review_receipts']
            self.assertTrue(target._current_review(envelope['observation'], self.grant))
            self.assertEqual(self.observe(self.f.seal(envelope), at+2), expected)
        self.assertIsNone(self.db.execute('SELECT 1 FROM research_browser_responses').fetchone())
        self.assertEqual(technical_terminal_outcome(self.provider, self.binding), OUTCOME)
        _, co = self.f.coordinator()
        co.analyze = Mock(side_effect=self.f.forbid)
        self.assertEqual(ranking.step(co, DAY, {}, 2)['wait_reason'], 'TOP50_FRESH_ANALYSIS_PENDING')
        self.assertEqual(json.loads(self.f.row('robot_cycles')['data'])['top50_day']['next_idx'], 0)


class ConfirmationOnlyHoldTests(_SettlementFixture, unittest.TestCase):
    reason = target.NO_PROGRESS
    reply = ('Tunggu candle 15M lalu retest; level dari CSV saja belum cukup untuk menentukan entry saat ini. '
             '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}')
    reviewed = NoProgressTests.reviewed
    resume = NoProgressTests.resume

    def test_stale_approved_confirmation_only_hold_is_nonexecuting(self):
        from worker.analysis_response_recovery import received_nonexecuted
        self.assertEqual(self.resume(self.reviewed(NOW+965,'c'), NOW+967),
                         'ANALYSIS_RECEIVED_STALE_REPLACEMENT_PENDING')
        self.assertTrue(received_nonexecuted(self.db, self.f.row('robot_candidates')))
        self.assertIsNone(self.db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(OP,)).fetchone())


if __name__ == '__main__':
    unittest.main()
