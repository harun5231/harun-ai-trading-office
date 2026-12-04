"""Close an expired ambiguous screening with native and Mini custody."""
from datetime import datetime, timezone
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agent.neurobro_reply import ReplyIncomplete
from tests import test_generic_screening_response_recovery as generic
from worker import screening_response_recovery as recovery
from worker.core import Review


class AmbiguousScreeningRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.case = generic.GenericScreeningResponseRecoveryTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.db = self.case.db
        self.db.execute(recovery.RECEIVED_SCHEMA)
        self.db.execute('UPDATE api_requests SET created=? WHERE operation=?', (generic.NOW-1800, generic.OP))
        self.case.provider._record_browser_response = self.case.forbid
        self.envelope = self.evidence()

    def evidence(self, reply='SUIUSDT masih dipertimbangkan.\n\n```json\n{"SYMBOLS":[]}\n```', **options):
        c = self.case
        envelope = c.fixture(reply=reply, **options)
        proof = envelope['observation']
        proof.update(room_initial_state='BOUND')
        proof['room_witness']['journal_url_matches'] = True
        key = recovery._digest({'operation': generic.OP, 'request_sha256': c.request_hash})
        envelope['capture_name'] = f"received-analysis-observation-{key[:16]}-{envelope['capture_sha256']}.json"
        if proof['review_receipts']:
            review = proof['review_receipts'][0]['value']
            review['request']['conversation_context'] = dict(native_operation=generic.OP,
                native_request_sha256=c.request_hash, turns=proof['rows'])
            review['response'].update(needs_followup=True, decision=dict(action='CLARIFY', symbols=['SUIUSDT'],
                question='Mohon tegaskan coin pilihan akhir.'))
            review['model_operation']['result'] = recovery._wire(review['response'], ascii=True)

        def error(kind, base, paths):
            return dict(**{'class': kind}, reason=None, message_sha256='e'*64, message_characters=5,
                frames=[dict(file=base+file, function=function, line=index+1)
                        for index, (file, function) in enumerate(paths)])

        playwright = '/usr/local/lib/python3.12/site-packages/playwright/_impl/'
        chain = [error('OutcomeUnknown', '/app/', (('agent/native_browser_hook.py', '_ask'),
                    ('browser_runtime/dom.py', 'ask'))),
            error('TimeoutError', playwright, (('_locator.py', 'evaluate'), ('_locator.py', '_with_element'),
                ('_locator.py', 'element_handle'), ('_frame.py', 'wait_for_selector'),
                ('_connection.py', 'send'), ('_connection.py', 'wrap_api_call'))),
            error('TimeoutError', playwright, (('_connection.py', 'wrap_api_call'), ('_connection.py', '_inner_send')))]
        proof['screening_ended_return'] = dict(kind=recovery.ENDED_RETURN_KIND,
            name='native-return-failure-'+c.request_hash+'.json',
            producer_source_sha256=recovery.ENDED_RETURN_PRODUCER,
            hook_source_sha256=recovery.ANALYSIS_HOLD_ENDED_RETURN_HOOK,
            value=dict(schema_version=1, operation=generic.OP, request_sha256=c.request_hash,
                phase='INITIAL', accepted_reply_sha256=None, followup_intent_sha256=[],
                clock=100.0, deadline=900.0, at=generic.NOW-1600, chain=chain))
        return self.seal(envelope)

    def seal(self, envelope):
        proof = envelope['observation']
        for entry in [proof['screening_ended_return'], *proof['review_receipts']]:
            raw = recovery._wire(entry['value'], ascii=True)
            entry.update(sha256=recovery._sha(raw), bytes=len(raw.encode()))
        return self.case.seal(envelope)

    def recover(self, envelope=None, *, now=generic.NOW):
        return recovery.recover_received_screening(self.case.provider, envelope or self.envelope,
            catalog=self.case.forbid, max_age=180, now=now)

    def assert_refused(self, envelope=None, *, reason=None):
        before = tuple(self.db.iterdump())
        with self.assertRaisesRegex((Review, ReplyIncomplete), reason or '.*'):
            recovery.recover_received_screening(self.case.provider, envelope or self.envelope,
                catalog=self.case.catalog, max_age=180, now=generic.NOW)
        self.assertEqual(tuple(self.db.iterdump()), before)

    def test_expired_empty_final_closes_without_selection_and_bounds_same_day_retry(self):
        case = self.case
        original = case.row('api_requests')
        finance = case.finances()
        case.provider.observe_received_screening = lambda _: self.envelope
        case.provider.review_received_screening = case.forbid
        coordinator = SimpleNamespace(db=self.db, neuro=case.provider, allowed=lambda _: True,
            market=SimpleNamespace(catalog=case.forbid, max_age=180),
            store=SimpleNamespace(report=lambda state, account, **kwargs: kwargs['wait_reason']))
        with patch.object(recovery.time, 'time', return_value=generic.NOW):
            self.assertEqual(recovery.resume_uncertain_screening(coordinator, generic.DAY, {}),
                recovery.AMBIGUOUS_RETRY)
        journal = case.row('screening_response_recoveries')
        seal = json.loads(journal['proof'])['retirement']
        proof = self.envelope['observation']
        self.assertEqual((journal['phase'], seal['kind']), ('NOEXEC', recovery.AMBIGUOUS_NOEXEC))
        self.assertEqual(seal['review_sha256'], proof['review_receipts'][0]['sha256'])
        self.assertEqual(seal['ended_return_sha256'], proof['screening_ended_return']['sha256'])
        self.assertFalse(seal['canonical_result'])
        self.assertEqual(json.loads(journal['preimage'])['api_requests'], original)
        self.assertEqual(case.row('api_requests'), {**original, 'state': recovery.RECEIVED_INELIGIBLE_TERMINAL,
            'failure_code': recovery.AMBIGUOUS_REASON})
        self.assertEqual(case.row('robot_jobs')['state'], 'REQUEST_REJECTED')
        self.assertIsNone(case.row('research_browser_responses'))
        self.assertEqual(case.finances(), finance)
        cycle = json.loads(case.row('robot_cycles')['data'])
        self.assertEqual(cycle['seen'], case.data['seen'])
        for offset, due in ((59, 0), (60, 1), (86400, 0)):
            with patch.object(recovery.time, 'time', return_value=generic.NOW+offset):
                self.assertEqual(recovery.received_screening_replacement_due(self.db, generic.CYCLE, cycle), due)

    def test_after_rollover_old_cycle_closes_and_restart_does_not_replay(self):
        now = datetime(2026, 11, 5, 17, 1, tzinfo=timezone.utc).timestamp()
        self.envelope['observation'].update(observed_at=now-2, finished_at=now-1)
        self.seal(self.envelope)
        self.assertEqual(self.recover(now=now), 'NOEXEC')
        cycle = self.case.row('robot_cycles')
        self.assertEqual(cycle['state'], 'COMPLETE')
        self.assertNotIn('replacement_due', json.loads(cycle['data']))
        restarted = sqlite3.connect(':memory:', isolation_level=None)
        restarted.row_factory = sqlite3.Row
        self.addCleanup(restarted.close)
        self.db.backup(restarted)
        self.case.provider.db = restarted
        before = tuple(restarted.iterdump())
        self.assertEqual(self.recover(now=now+86400), 'NOEXEC')
        self.assertEqual(tuple(restarted.iterdump()), before)

    def test_early_capture_is_held_until_original_dispatch_window_elapsed(self):
        self.db.execute('UPDATE api_requests SET created=? WHERE operation=?', (generic.NOW-900, generic.OP))
        self.envelope['observation']['screening_ended_return']['value']['at'] = generic.NOW-850
        self.assert_refused(self.seal(self.envelope), reason='SCREENING_UNKNOWN_DISPATCH_WINDOW')

    def test_nonempty_fresh_missing_review_and_other_shapes_never_retire(self):
        self.assert_refused(self.evidence(reply='{"SYMBOLS":["SUIUSDT"]}'))
        self.assert_refused(self.evidence(approval=False))
        self.assert_refused(self.evidence(followup=True))
        self.assert_refused(self.evidence(reply='CSV tidak terbaca.\n\n{"SYMBOLS":[]}'))
        self.db.execute('UPDATE api_requests SET created=? WHERE operation=?', (generic.NOW-90, generic.OP))
        self.assert_refused()

    def test_wrong_room_changed_path_or_late_native_followup_never_retire(self):
        for mutate in (
                lambda proof: proof['room_witness'].update(journal_url_matches=False),
                lambda proof: proof['operation_scope'].update(unmatched_intents=['foreign']),
                lambda proof: proof['screening_ended_return']['value'].update(followup_intent_sha256=['a'*64]),
                lambda proof: proof['screening_ended_return']['value']['chain'][1]['frames'][0].update(file='/wrong/_locator.py'),
                lambda proof: proof['review_receipts'][0]['value']['model_operation'].update(updated_at=generic.NOW-1700),
                lambda proof: proof['review_receipts'][0]['value']['model_operation'].update(state='UNKNOWN')):
            with self.subTest(mutate=mutate):
                envelope = self.evidence()
                mutate(envelope['observation'])
                self.assert_refused(self.seal(envelope))

    def test_order_descendant_blocks_retirement(self):
        self.db.execute('INSERT INTO order_intents VALUES(?,?,?,?,?)',
            ('screening-child', generic.OP, 'SUIUSDT', 'NEEDS_REVIEW', 'immutable-accepted-payload'))
        self.assert_refused()


if __name__ == '__main__':
    unittest.main()
