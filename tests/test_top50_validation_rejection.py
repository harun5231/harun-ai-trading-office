"""A consumed ranked answer cannot authorize an order or repeat its Send."""
import json
import unittest
from unittest.mock import Mock, patch

from tests import test_top50_stale_completion as receipt
from worker import top50_screening as ranking
from worker.core import Review


class RankedValidationRejectionTests(unittest.TestCase):
    def setUp(self):
        case = self.case = receipt.RankedStaleCompletionTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.f, self.db = case.f, case.db
        self.module, self.co = case.f.coordinator()
        self.co.analyze = Mock(return_value={'next': 'rank35'})

    def reject(self, *, side='LONG', received=receipt.BOUNDARY - 10):
        self.case.direct(side=side, received=received)
        self.db.execute("UPDATE robot_candidates SET failure_code='VALIDATION_REJECTED'")
        self.db.execute("UPDATE api_requests SET failure_code='VALIDATION_REJECTED'")

    def tick(self, now=receipt.BOUNDARY + 90):
        with patch.object(self.module, 'day', return_value=receipt.DAY), \
                patch.object(self.module.time, 'time', return_value=now), \
                patch.object(self.module, 'account_state', return_value={}), \
                patch('agent.native_pending_review.review_then_advance', return_value=None):
            return self.co._tick()

    def test_direct_rejection_only_advances_once_without_replaying_or_altering_the_setup(self):
        self.reject()
        tables = ('robot_jobs', 'api_requests', 'robot_candidates', 'research_browser_requests',
                  'research_browser_responses', 'order_intents')
        before = {name: list(self.db.execute('SELECT * FROM ' + name)) for name in tables}
        self.assertEqual(self.tick()['wait_reason'], 'TOP50_RANK_COMPLETE')
        self.co.analyze.assert_not_called()
        day = json.loads(self.f.row('robot_cycles')['data'])['top50_day']
        self.assertEqual(day['next_idx'], 34)
        self.assertEqual(day['outcomes']['34'], 'VALIDATION_REJECTED')
        self.assertEqual(self.tick(), {'next': 'rank35'})
        self.co.analyze.assert_called_once()
        self.assertEqual(self.co.analyze.call_args.args[2], 'RANK35USDT')
        self.assertTrue(ranking._settled(self.co, self.case.binding, 'VALIDATION_REJECTED'))
        self.assertEqual({name: list(self.db.execute('SELECT * FROM ' + name)) for name in tables}, before)

    def test_wait_for_a_new_chart_window_and_recheck_after_restart(self):
        self.reject(side='SHORT')
        self.assertEqual(self.tick(receipt.BOUNDARY - 1)['wait_reason'], 'TOP50_ANALYSIS_NEEDS_REVIEW')
        self.co.analyze.assert_not_called()
        self.module, self.co = self.f.coordinator()
        self.co.analyze = Mock(side_effect=self.f.forbid)
        self.assertEqual(self.tick(receipt.BOUNDARY)['wait_reason'], 'TOP50_RANK_COMPLETE')
        self.co.analyze.assert_not_called()

    def test_already_stale_at_receipt_requires_existing_stale_proof(self):
        self.reject(received=receipt.BOUNDARY + 1)
        self.assertIsNone(ranking._terminal(self.co, self.case.binding))

    def test_rejected_hold_does_not_become_a_setup_rejection(self):
        self.reject(side='HOLD')
        self.assertIsNone(ranking._terminal(self.co, self.case.binding))

    def test_unverified_or_executable_record_never_consumes_rank(self):
        self.reject()
        self.db.execute('CREATE TABLE analysis_continuation_grants(operation TEXT, state TEXT)')
        self.db.execute('CREATE TABLE analysis_response_recoveries(operation TEXT, phase TEXT)')
        for statement in (
            "INSERT INTO analysis_response_recoveries SELECT operation,'CONSUMED' FROM api_requests",
            "INSERT INTO analysis_response_recoveries SELECT operation,'PREPARED' FROM api_requests",
            "UPDATE robot_candidates SET plan='{}'",
            "UPDATE robot_jobs SET state='PENDING'",
            "UPDATE api_requests SET attempts=2",
            "UPDATE api_requests SET failure_code='LOCAL_PROCESSING_FAILED'",
            "UPDATE api_requests SET output='{}'",
            "UPDATE research_browser_requests SET request_sha256='bad'",
            "UPDATE research_browser_responses SET assistant_sha256='bad'",
            "UPDATE robot_cycles SET data=json_set(data,'$.seen',json('[]'))",
            "UPDATE robot_cycles SET data=json_set(data,'$.queue',json('[\"BTCUSDT\"]'))",
            "INSERT INTO analysis_continuation_grants SELECT operation,'UNKNOWN' FROM api_requests",
            "INSERT INTO analysis_continuation_grants SELECT operation,'CLOSED' FROM api_requests",
            "UPDATE order_intents SET candidate_id=(SELECT operation FROM api_requests)",
            "UPDATE order_intents SET id=(SELECT operation FROM api_requests)",
        ):
            with self.subTest(statement=statement):
                self.db.execute('SAVEPOINT probe')
                try:
                    self.db.execute(statement)
                    try:
                        outcome = ranking._terminal(self.co, self.case.binding)
                    except Review:
                        outcome = None
                    self.assertIsNone(outcome)
                finally:
                    self.db.execute('ROLLBACK TO probe')
                    self.db.execute('RELEASE probe')
