"""Prior-day browsing custody for a screening that Mini refused to interpret."""

import copy
from datetime import datetime, timezone
import json
import unittest

from agent import native_received_analysis as observer
from agent import native_received_screening as screening
from agent.native_daily_room import JOURNAL_NAME
from agent.native_turn_batch import _write
from tests import test_native_screening_history_search as history


class ArchivedApprovedScreeningTests(unittest.TestCase):
    def test_reviewed_old_answer_permits_only_noexec_handoff_and_rejects_conflict(self):
        from agent.native_received_screening import _archived_approval_can_retire
        from agent.native_received_analysis import native_digest
        now=10000
        url='https://app.neurobro.ai/chat/'+'a'*32
        rows=[dict(role='user',text='request',attachments=[]),
              dict(role='assistant',text='COIN: SUIUSDT',complete=True,id='result')]
        prior=dict(rows=rows,room_initial_state='BOUND',room_witness={'journal_url_matches':True},
                   receipt_files={},file_tiles=[],finished_at=now-600,
                   operation_scope={'unmatched_intents':[],'user_rows':[0],'reply_row':1})
        reviews=[{'value':{'transcript_sha256':native_digest(rows),'model_operation':{'state':'DONE'},
            'response':{'needs_followup':False,'decision':{'action':'SCREENING','question':''}}}}]
        def allowed(live_rows=(),live_url='about:blank',marker_seen=False):
            return _archived_approval_can_retire(prior,rows,reviews,now=now,record={'url':url},
                live_rows=live_rows,live_url=live_url,marker_seen=marker_seen)
        self.assertTrue(allowed())
        self.assertTrue(allowed(rows[:1],url,True))
        self.assertFalse(allowed([rows[0],{**rows[1],'text':'COIN: ETHUSDT'}],url,True))
        self.assertFalse(allowed(rows+[rows[0]],url,True))
        self.assertFalse(allowed(rows,'about:blank',True))
        prior['finished_at']=now-60
        self.assertFalse(allowed())


class ArchivedScreeningRefusalTests(unittest.TestCase):
    def setUp(self):
        self.scenario = history.ScreeningHistorySearchTests()
        self.scenario.setUp()
        self.addCleanup(self.scenario.doCleanups)
        self.case = self.scenario.case
        self.payload = self.scenario.fixture.payload
        self.scenario.epoch = datetime(2026, 11, 5, 16, 55, tzinfo=timezone.utc).timestamp()
        self.complete = self.scenario.complete
        self.complete[-1]['text'] = 'SOLUSDT menarik karena likuiditas. Area pemantauan 123.\n{"SYMBOLS":["SOLUSDT"]}'
        self.case.raw.messages = copy.deepcopy(self.complete)
        self.scenario.bind(self.case.raw._turns())
        self.journal = (self.case.root / JOURNAL_NAME).read_bytes()
        self.scenario.keep_only_reads(self.case.raw)

    def retain_failure(self, *, reason='DIALOGUE_PRICE_PROPOSAL_REFUSED', phase='INITIAL'):
        def error(kind, message, trace):
            return {'class': kind, 'reason': message or None, 'message_sha256': observer.text_sha(message),
                'message_characters': len(message), 'frames': [dict(file=file, function=function, line=1)
                    for file, function in trace]}

        dom = '/app/browser_runtime/dom.py'
        hook = '/app/agent/native_browser_hook.py'
        client = '/app/agent/dialogue_client.py'
        chain = [error('OutcomeUnknown', '', [(hook, '_ask'), (dom, 'ask')]),
            error('DialogueError', reason, [(dom, 'ask'), (hook, 'delegated_answer'), (hook, 'review'),
                (client, 'request'), (client, '_request')])]
        _write(self.case.root, 'native-return-failure-' + self.payload['request_sha256'] + '.json',
            dict(schema_version=1, operation=self.payload['operation'], request_sha256=self.payload['request_sha256'],
                phase=phase, accepted_reply_sha256=None, followup_intent_sha256=[], clock=1, deadline=10,
                at=self.scenario.epoch-1, chain=chain))

    def capture(self):
        result, proof = self.scenario.observe()
        self.assertTrue(proof['operation_scope']['verified'])
        self.assertEqual(proof['rows'][-1]['text'], self.complete[-1]['text'])
        self.assertEqual(proof['review_receipts'], [])
        self.assertEqual(proof['receipt_files'], {})
        return result

    def test_prior_day_complete_reply_survives_reload_without_another_interpretation(self):
        self.retain_failure()
        original = self.capture()
        index = self.case.root / screening._ended_capture_index(self.payload)
        self.assertTrue(index.exists())
        self.scenario.epoch += 3600
        self.case.raw.messages = copy.deepcopy(self.complete[:-1])
        self.case.raw.messages[1]['id'] = 'presentation-rehydrated'
        self.case.raw.messages.append({**self.complete[-1], 'id': 'assistant-rehydrating',
            'complete': False, 'text': 'SOLUSDT menarik'})
        self.case.room.history.select = self.scenario.forbidden
        resumed, proof = self.scenario.observe()
        self.assertTrue(resumed['retained_screening_end'])
        self.assertEqual(resumed['capture_sha256'], original['capture_sha256'])
        self.assertEqual(proof, original['observation'])
        with self.assertRaises(ValueError):
            self.scenario.fixture.review(resumed)
        self.assertEqual((self.case.root / JOURNAL_NAME).read_bytes(), self.journal)

    def test_existing_archive_without_index_survives_newer_failed_captures(self):
        self.retain_failure()
        original = self.capture()
        index = self.case.root / screening._ended_capture_index(self.payload)
        index.unlink()
        raw = json.loads((self.case.root / original['capture_name']).read_bytes())
        for attempt in range(10):
            observer._save(self.case.root, {**raw, 'stage': 'BOUND_ROOM_RESTORE',
                'errors': [{'reason': 'NEUROBRO_DAILY_ROOM_HISTORY_DEADLINE'}], 'attempt': attempt})
        self.scenario.epoch += 3600
        self.case.raw.messages = copy.deepcopy(self.complete[:-2])
        self.case.room.history.select = self.scenario.forbidden
        resumed, proof = self.scenario.observe()
        self.assertTrue(resumed['retained_screening_end'])
        self.assertEqual(resumed['capture_sha256'], original['capture_sha256'])
        self.assertEqual(proof, original['observation'])

    def test_complete_live_reply_with_rehydrated_ids_corroborates_the_same_archive(self):
        self.retain_failure()
        original = self.capture()
        self.scenario.epoch += 3600
        self.case.raw.messages[1]['id'] = 'presentation-rehydrated'
        self.case.raw.messages[-1]['id'] = 'author-presentation-rehydrated'
        self.case.room.history.select = self.scenario.forbidden
        resumed, proof = self.scenario.observe()
        self.assertTrue(resumed['retained_screening_end'])
        self.assertEqual(resumed['capture_sha256'], original['capture_sha256'])
        self.assertEqual(proof, original['observation'])

    def test_same_day_or_a_conflicting_live_tail_never_uses_the_archive(self):
        self.retain_failure()
        self.capture()
        self.scenario.epoch += 180
        self.case.raw.messages = copy.deepcopy(self.complete[:-1])
        received, _ = self.scenario.observe()
        self.assertNotIn('retained_screening_end', received)

        self.scenario.epoch += 3600
        for name, messages in (
                ('changed_user', self.complete[:-2] + [{**self.complete[-2], 'id': 'different-user'}]),
                ('changed_prompt', self.complete[:-2] + [{**self.complete[-2], 'text': 'Different user turn'}]),
                ('changed_text', self.complete[:-1] + [{**self.complete[-1], 'text': 'ETHUSDT', 'complete': False}]),
                ('changed_complete', self.complete[:-1] + [{**self.complete[-1], 'text': 'ETHUSDT'}]),
                ('duplicate', self.complete + self.complete[-2:])):
            with self.subTest(name=name):
                self.case.raw.messages = copy.deepcopy(messages)
                received, _ = self.scenario.observe()
                self.assertNotIn('retained_screening_end', received)

    def test_other_failure_cannot_open_the_unreviewed_archive(self):
        self.retain_failure(reason='DIALOGUE_MODEL_UNAVAILABLE')
        self.capture()
        index = self.case.root / screening._ended_capture_index(self.payload)
        self.assertFalse(index.exists())
        self.scenario.epoch += 3600
        self.case.raw.messages = copy.deepcopy(self.complete[:-2])
        received, _ = self.scenario.observe()
        self.assertNotIn('retained_screening_end', received)
