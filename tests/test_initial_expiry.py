"""A rollover cannot issue yesterday's unanswered clarification or approve it."""
from copy import deepcopy
from datetime import timedelta
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from tests import test_top50_release as base
from worker.analysis_continuation import SCHEMA as GRANTS
from worker.analysis_initial_expiry import PHASE, expire, settled_outcome
from worker.analysis_response_recovery import digest, resume_uncertain_analysis, sha, UNKNOWN_TERMINAL
from worker.core import Review


class InitialExpiryTests(TestCase):
    def setUp(self):
        fixture = base.RankedCoordinatorTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.bind_failed_rank()
        self.case = fixture
        self.f, self.db = fixture.fixture, fixture.db
        self.now = base.NOW + 86400
        self.day = (base.AT + timedelta(days=1)).date().isoformat()
        envelope = self.f.fixture(reply='COIN: BTCUSDT\nARAH: HOLD', approval=False, finished=self.now - 1)
        proof = envelope['observation']
        proof.update(row_offset=5)
        proof['room_witness']['journal_url_matches'] = True
        key = digest(dict(operation=base.OP, request_sha256=self.f.request_hash))[:16]
        envelope.update(capture_name=f"received-analysis-observation-{key}-{envelope['capture_sha256']}.json",
                        same_loaded_room_verified=True, row_count=9, last_loaded_row_role='assistant',
                        last_loaded_reply_complete=True, last_loaded_reply_sha256=sha(proof['rows'][-1]['text']))
        self.env = self.f.seal(envelope)
        self.module, self.co = self.f.coordinator()
        self.f.provider.observe_received_analysis = Mock(return_value=self.env)
        self.f.provider.continue_received_analysis = Mock(side_effect=self.f.forbid)
        self.f.provider.ask = self.f.forbid

    def test_targeted_review_unblocked_even_without_slots_then_restart_at_new_rank_one(self):
        self.co.execution_slots = lambda *args: 0
        with patch('worker.analysis_response_recovery.time.time', return_value=self.now):
            result = self.co.recover_research_blocking_pending_review(self.day, {})
        self.assertEqual(result['wait_reason'], 'ANALYSIS_TECHNICAL_NOEXEC_REPLACEMENT_PENDING')
        self.assertFalse(self.co.unresolved_research())
        old = self.f.row('api_requests')
        self.assertEqual(old['state'], UNKNOWN_TERMINAL)
        self.assertEqual(old['failure_code'], 'NEUROBRO_BROWSER_OUTCOME_UNKNOWN')
        self.assertIsNone(old['output'])
        self.assertEqual(self.f.row('robot_cycles')['state'], 'COMPLETE')
        self.assertEqual(self.case.snapshot()['next_idx'], 0)
        self.assertEqual(self.f.row('robot_candidates')['status'], 'REJECTED')
        self.assertIsNone(self.db.execute('SELECT 1 FROM research_browser_responses').fetchone())
        journal = self.f.row('analysis_response_recoveries')
        self.assertEqual(journal['phase'], PHASE)
        binding = self.case.snapshot()['bindings']['1']
        self.assertEqual(settled_outcome(self.f.provider, binding, journal), 'TECHNICAL_NOEXEC')
        with self.assertRaises(Review):
            settled_outcome(self.f.provider, binding, dict(journal, proof_sha256='a'*64))
        self.f.provider.continue_received_analysis.assert_not_called()
        module, co = self.f.coordinator()
        self.case.install(module, co)
        self.assertIsNone(resume_uncertain_analysis(co, self.day, {}))
        co.analyze = Mock(return_value={'bot_status':'ANALYZING'})
        for row in self.case.rows:
            row['openTime'] += 86400000
            row['closeTime'] += 86400000
        with patch.object(base.ranking, 'instant', return_value=base.AT+timedelta(days=1)):
            base.ranking.step(co, self.day, {}, 2)
        self.assertEqual(co.analyze.call_args.args[1]['top50_rank']['rank'], 1)
        self.assertEqual(co.analyze.call_args.args[1]['top50_rank']['day'], self.day)
        self.assertEqual(self.db.execute('SELECT count(*) FROM order_intents').fetchone()[0], 1)

    def test_invalid_evidence_never_releases(self):
        for key, value in [('last_loaded_reply_complete', False), ('row_count', 11),
                           ('last_loaded_reply_sha256', 'a'*64), ('capture_name','other')]:
            with self.subTest(key=key), self.assertRaises(Review):
                expire(self.f.provider, dict(self.env, **{key:value}), now=self.now, permitted=lambda:True)
        with self.assertRaises(Review):
            expire(self.f.provider, self.env, now=self.now, permitted=lambda:False)
        for change in ('wrong_room', 'missing_attachment', 'live_grant', 'order', 'before_rollover', 'still_fresh'):
            with self.subTest(change=change):
                env = deepcopy(self.env)
                self.db.execute('SAVEPOINT test')
                if change=='wrong_room':
                    env['observation']['room_witness']['journal_url_matches']=False
                if change=='missing_attachment':
                    env['observation']['file_tiles']=[]
                if change=='live_grant':
                    self.db.execute(GRANTS)
                    self.db.execute('INSERT INTO analysis_continuation_grants VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                        ('g',base.OP,self.f.request_hash,'{}','{}','{}','{}','UNKNOWN',None,self.now,self.now))
                if change=='order':
                    self.db.execute('INSERT INTO order_intents VALUES(?,?,?,?,?)',(base.OP,base.OP,'BTCUSDT','SUBMITTED','accepted'))
                if change=='still_fresh':
                    self.db.execute('UPDATE api_requests SET created=?',(self.now-20,))
                self.db.execute('RELEASE test')
                with self.assertRaises(Review):
                    expire(self.f.provider,self.f.seal(env),now=base.NOW if change=='before_rollover' else self.now,permitted=lambda:True)
                self.db.execute("DELETE FROM order_intents WHERE id=?",(base.OP,))
                if change=='live_grant':
                    self.db.execute('DELETE FROM analysis_continuation_grants')
        self.assertEqual(self.f.row('api_requests')['state'], 'NEEDS_REVIEW')

    def test_competing_final_response_rolls_back(self):
        with patch('worker.analysis_initial_expiry.settled_outcome', side_effect=Review('changed')):
            with self.assertRaises(Review):
                expire(self.f.provider, self.env, now=self.now, permitted=lambda:True)
        self.assertEqual(self.f.row('api_requests')['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.db.execute('SELECT count(*) FROM analysis_response_recoveries').fetchone()[0], 0)
