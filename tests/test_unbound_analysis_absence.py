"""Exercise the worker with the actual first-turn browser projection, offline."""
import copy
import json
import unittest

from agent import native_received_analysis as observer
from agent.native_analysis_material import read_prepared
from tests import test_initial_analysis_recovery as initial, test_top50_release as ranked
from worker import analysis_response_recovery as recovery
from worker.core import Review


class UnboundAnalysisAbsenceTests(unittest.TestCase):
    def setUp(self):
        case = initial.InitialAnalysisRecoveryTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.f = f = case.f
        self.rank = case.rank
        c = case.browser
        capture = f.missing_prompt()['observation']
        rows = c.raw._turns()
        cache = c.cache.read(f.payload)
        room = capture['room']
        room.update(anchors=[], updated_at=ranked.NOW-40, first_prompt_sha256=cache['rendered_sha256'],
                    marker=f.payload['marker'], history_titles=[], identifier_reconciliation=None, url=c.raw.page.url)
        witness = observer._room_witness(room, rows, c.raw, c.root, cache, {}, payload=f.payload, generic=True)
        search = dict(kind='NATIVE_INITIAL_ANALYSIS_EXHAUSTED_V1', started_at=ranked.NOW+900,
                      finished_at=ranked.NOW+1006, choices_sha256='a'*64, choices_count=30, selected_count=30,
                      stable_count=30, target_matches=0, marker_mentions=0, stamp_mentions=0, actor_owned=True,
                      sidebar_unchanged=True, observations_sha256='b'*64)
        capture.update(room_witness=witness, rows=rows, page_url=room['url'], rendered_prompt_receipt=cache,
                       history_restored=False, operation_scope=observer._operation_scope(rows, witness, {}, payload=f.payload),
                       prepared_materials=read_prepared(c.root, f.payload), analysis_history_absence=search,
                       analysis_ended_return=f.posted_terminal()['observation']['analysis_ended_return'])
        self.result = observer._observation_result(capture, observer._save(c.root, capture), generic=True)
        self.now = ranked.NOW+1011

    def test_expired_first_search_records_only_unknown_noexec(self):
        before = self.f.row('research_browser_requests')
        recovery._retire_unknown_analysis(self.f.provider, self.result, now=self.now)
        self.assertEqual(before, self.f.row('research_browser_requests'))
        self.assertIsNone(self.f.row('api_requests')['output'])
        self.assertEqual(self.f.row('api_requests')['attempts'], 1)
        journal = self.f.db.execute('SELECT * FROM analysis_response_recoveries').fetchone()
        self.assertEqual(journal['phase'], 'UNKNOWN_NOEXEC')
        retirement = json.loads(journal['proof'])['retirement']
        self.assertEqual(retirement['delivery_outcome'], 'UNKNOWN')
        self.assertIs(retirement['canonical_result'], False)
        self.rank.check_restart_after_noexec('UNKNOWN_NOEXEC')

    def test_ambiguous_search_refuses_to_settle(self):
        mutations = [
            dict(started_at=ranked.NOW+855), dict(started_at=ranked.NOW-3601),
            dict(finished_at=ranked.NOW+999), dict(finished_at=ranked.NOW+1012),
            dict(choices_count=0, selected_count=0, stable_count=0), dict(selected_count=29),
            dict(stable_count=29), dict(marker_mentions=1), dict(stamp_mentions=1),
            dict(target_matches=1), dict(actor_owned=False), dict(sidebar_unchanged=False),
            dict(observations_sha256='invalid'), dict(choices_sha256='invalid')]
        for change in mutations:
            with self.subTest(change=change):
                result = copy.deepcopy(self.result)
                result['observation']['analysis_history_absence'].update(change)
                self.refuse(result)

    def test_ambiguous_source_refuses_to_settle(self):
        for change in ('anchored','mixed','age','draft','intent','error','stale','claim','review','partial','room'):
            with self.subTest(change=change):
                result = copy.deepcopy(self.result)
                proof = result['observation']
                if change == 'anchored':
                    proof['room']['anchors'] = ['a'*64]
                elif change == 'mixed':
                    proof['analysis_posted_terminal'] = {}
                elif change == 'age':
                    proof['room']['updated_at'] = self.now
                elif change == 'draft':
                    result['last_loaded_reply_complete'] = False
                elif change == 'intent':
                    proof['receipt_files'] = {'x.intent.json': {}}
                elif change == 'error':
                    proof['errors'] = [{'reason': 'UNAVAILABLE'}]
                elif change == 'stale':
                    proof['finished_at'] = self.now - 121
                elif change == 'claim':
                    proof['analysis_ended_return']['sha256'] = '0'*64
                elif change == 'review':
                    proof['review_receipts'] = [{}]
                elif change == 'partial':
                    proof['prepared_materials'][0]['value']['attachment_names'].pop()
                elif change == 'room':
                    proof['room_witness']['native_room_matches'] = True
                self.refuse(result)

    def refuse(self, result):
        with self.assertRaises((Review, ValueError)):
            recovery._retire_unknown_analysis(self.f.provider, self.f.seal(result), now=self.now)
        self.assertEqual(self.f.row('api_requests')['state'], 'NEEDS_REVIEW')
        self.assertIsNone(self.f.row('api_requests')['output'])
