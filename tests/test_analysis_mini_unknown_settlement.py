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


class MiniUnknownSettlementTests(unittest.TestCase):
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
        f.data['top50_day'] = dict(mode=ranking.MODE, snapshot=snap, next_idx=0,
                                  bindings={'1': self.binding}, outcomes={})
        self.db.execute('UPDATE robot_cycles SET data=?', (wire(f.data),))
        self.source = f.fixture(reply='Volume dan invalidasi belum memberikan keputusan akhir.', approval=False)
        self.source['observation']['room_witness']['journal_url_matches'] = True
        self.source['observation']['row_offset'] = 10
        prefix = digest(dict(operation=OP, request_sha256=self.f.request_hash))[:16]
        source_pin = self.source['capture_sha256']
        self.source.update(row_count=14, last_loaded_row_role='assistant', last_loaded_reply_complete=True,
                           capture_name=f'received-analysis-observation-{prefix}-{source_pin}.json',
                           last_loaded_reply_sha256=sha(self.source['observation']['rows'][-1]['text']))
        self.f.seal(self.source)
        self.grant = admit(self.provider, self.source, now=NOW)
        self.close(self.grant, NOW+2)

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
            exception_class='DialogueError', send_attempted=False, new_intent_written=False,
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
        self.assertEqual(ranking.step(coordinator, DAY, {}, 2)['wait_reason'], 'TOP50_RANK_COMPLETE')
        self.assertEqual(ranking.step(coordinator, DAY, {}, 2)['bot_status'], 'ANALYZING')
        coordinator.analyze.assert_called_once()
        self.assertEqual(coordinator.analyze.call_args.args[2], 'TEST0USDT')
        self.assertEqual(json.loads(self.f.row('robot_cycles')['data'])['top50_day']['outcomes'], {'1':OUTCOME})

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


if __name__ == '__main__':
    unittest.main()
