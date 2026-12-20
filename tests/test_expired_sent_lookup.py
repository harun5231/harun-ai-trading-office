"""A retained failed seal is never a live observation or a new Send."""
from unittest import TestCase
from unittest.mock import patch

from agent import native_received_analysis as observer
from tests import test_sent_analysis_chain as chain


class ArchivedRoomTests(TestCase):
    use_worker = False

    def setUp(self):
        self.fixture = chain.SentAnalysisChainTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.c = self.fixture.c
        append = self.fixture.append
        if self.use_worker:
            from worker.neuroapi import SETUP_SCHEMA_V4
            self.fixture.test.payload['output_schema'] = SETUP_SCHEMA_V4
        from agent.native_analysis_receipt import persist_review
        symbol = 'BTCUSDT' if self.use_worker else 'ZECUSDT'
        def retain(root, p, request, response, *args, **kwargs):
            response['decision']['question'] = f'Bagaimana struktur {symbol}?'
            return persist_review(root, p, request, response, *args, **kwargs)
        with patch.object(self.fixture, 'append', side_effect=lambda: append(symbol)), \
                patch('agent.native_analysis_receipt.persist_review', side_effect=retain):
            self.fixture.reviewed_pair()
        self.then = 1793871126 + 1800
        self.now = self.then + 86400
        with self.c.room.store.open() as db:
            db.execute('UPDATE daily_rooms SET updated_at=?', (self.then - 1000,))
        with patch.object(observer, '_seal_sent_room', side_effect=ValueError('RECEIVED_ANALYSIS_SENT_ROOM_UNVERIFIED')), \
                patch.object(observer.time, 'time', return_value=self.then):
            self.original = self.fixture.test.invoke()
        self.c.raw.messages = []
        self.c.raw.page.url = 'https://app.neurobro.ai/'

    def missing(self, now=None, reason='NEUROBRO_DAILY_ROOM_NOT_FOUND'):
        with patch.object(self.c.room, 'restore', side_effect=observer.DailyRoomUnavailable(reason)), \
                patch.object(observer.time, 'time', return_value=now or self.now):
            return self.fixture.test.invoke()

    def test_original_evidence_verifies_after_rollover_without_rewriting_the_room(self):
        for _ in range(2):
            result = self.missing()
            lookup = result.pop('expired_sent_lookup')
            self.assertEqual(result, self.original)
            self.assertEqual(lookup['historical_capture_sha256'], self.original['capture_sha256'])
            self.assertEqual(lookup['observed_at'], self.now)
            self.assertEqual(lookup['errors'][0]['reason'], 'NEUROBRO_DAILY_ROOM_NOT_FOUND')
            self.assertEqual(result['observation']['observed_at'], self.then)
            self.assertFalse(result['operation_completed'])
            self.assertEqual(self.fixture.journal(), ('SENT', self.fixture.before))
            self.assertEqual(self.c.raw.clicks, 0)

    def later_capture(self, edit=lambda doc: None):
        import json
        original = self.c.root / self.original['capture_name']
        capture = json.loads(original.read_bytes())
        capture.update(observed_at=self.then+120, finished_at=self.then+121)
        capture['rows'][-1]['id'] = '11111111-1234-4111-8111-000000000000'
        capture['rows'].extend([
            dict(role='user', text='Pesan tidak terkait', attachments=[]),
            dict(role='assistant', text='Balasan lain', complete=True, id='33333333-4444-4000-8000-555555555555')])
        edit(capture)
        return observer._save(self.c.root, capture)

    def test_later_unowned_pair_is_only_evidence_of_consistency(self):
        extra = self.later_capture()
        result = self.missing()
        history = result.pop('expired_sent_history')
        self.assertEqual(history['capture_sha256'], extra['capture_sha256'])
        self.assertEqual(history['historical_capture_sha256'], self.original['capture_sha256'])
        self.assertEqual(history['owned_end'] + 2, history['rows'])
        del result['expired_sent_lookup']
        self.assertEqual(result, self.original)
        self.assertNotIn('Balasan lain', str(result))
        self.assertEqual(self.fixture.journal(), ('SENT', self.fixture.before))

    def test_unconfirmed_later_media_never_supplies_chart_or_reply_evidence(self):
        def extra(doc):
            doc['rows'][-2]['attachments'] = ['UNCONFIRMED']
        self.later_capture(extra)
        result = self.missing()
        self.assertEqual(result['expired_sent_history']['owned_end'], len(self.fixture.before) + 4)
        del result['expired_sent_history'], result['expired_sent_lookup']
        self.assertEqual(result, self.original)
        self.assertNotIn('Balasan lain', str(result))
        self.assertEqual(self.c.raw.clicks, 0)

    def test_changed_prefix_or_possible_owned_followup_blocks_expiry(self):
        for change in (lambda d: d['rows'][-3].update(text='Revisi isi sebelumnya'),
                       lambda d: d['rows'][-2].update(text=d['rows'][-4]['text']),
                       lambda d: d['rows'][-2].update(text=self.fixture.payload['marker']),
                       lambda d: d['rows'][-2].update(attachments=['new.png']),
                       lambda d: d['rows'][-2].update(attachments=['UNCONFIRMED', 'new.png']),
                       lambda d: d['rows'][-2].update(attachments=['UNCONFIRMED'],text=self.fixture.payload['marker']),
                       lambda d: d['rows'][-1].update(id=d['rows'][-3]['id']),
                       lambda d: d['rows'][-1].update(complete=False),
                       lambda d: d['rows'].pop(),
                       lambda d: d['file_tiles'].pop(),
                       lambda d: d['receipt_files'].clear()):
            with self.subTest(change=change):
                extra = self.later_capture(change)
                self.assertNotIn('expired_sent_lookup', self.missing())
                (self.c.root / extra['capture_name']).unlink()
        self.assertEqual(self.c.raw.clicks, 0)

    def test_reject_wrong_day_other_room_failure_or_changed_journal(self):
        self.assertNotIn('expired_sent_lookup', self.missing(now=self.then + 60))
        self.assertNotIn('expired_sent_lookup', self.missing(reason='OTHER'))
        with self.c.room.store.open() as db:
            db.execute('UPDATE daily_rooms SET updated_at=updated_at+1')
        self.assertNotIn('expired_sent_lookup', self.missing())
        self.assertEqual(self.fixture.journal(), ('SENT', self.fixture.before))

    def test_modified_or_missing_receipts_never_release(self):
        path = self.c.root / self.original['capture_name']
        pin = path.read_bytes()
        path.chmod(0o644)
        self.assertNotIn('expired_sent_lookup', self.missing())
        path.chmod(0o600)
        path.write_bytes(pin+b' ')
        self.assertNotIn('expired_sent_lookup', self.missing())
        path.write_bytes(pin)
        self.fixture.intent_file().unlink()
        self.assertNotIn('expired_sent_lookup', self.missing())
        self.assertEqual(self.fixture.journal(), ('SENT', self.fixture.before))
        self.assertEqual(self.c.raw.clicks, 0)


class ArchivedWorkerTests(TestCase):
    use_worker = True
    missing = ArchivedRoomTests.missing

    def setUp(self):
        from tests import test_initial_expiry as initial
        ArchivedRoomTests.setUp(self)
        case = self.case = initial.InitialExpiryTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.f.context = self.fixture.payload['context']
        case.case.bind_failed_rank()
        self.assertEqual(case.f.payload, self.fixture.payload)
        case.db.execute('UPDATE api_requests SET created=?', (self.then - 1810,))
        self.envelope = self.missing()
        case.f.provider.observe_received_analysis.return_value = self.envelope

    def test_first_pass_expiry(self):
        from worker.analysis_initial_expiry import _verify, settled_outcome
        from worker.analysis_response_recovery import _snapshot, UNKNOWN_TERMINAL
        p = self.fixture.payload
        op = p['operation']
        before = _snapshot(self.case.db, op, op.split(':analysis-v9:')[0])
        proof = _verify(self.case.f.provider, before, self.envelope, self.now)
        self.assertEqual(proof['original_outcome'], 'UNKNOWN')
        with patch('worker.analysis_response_recovery.time.time',return_value=self.now):
            result = self.case.co.recover_research_blocking_pending_review(self.case.day, {})
        self.assertEqual(result['wait_reason'], 'ANALYSIS_TECHNICAL_NOEXEC_REPLACEMENT_PENDING')
        self.assertEqual(self.case.f.row('api_requests')['state'], UNKNOWN_TERMINAL)
        journal = self.case.f.row('analysis_response_recoveries')
        self.assertEqual(journal['phase'], 'INITIAL_EXPIRED_NOEXEC')
        self.assertEqual(settled_outcome(self.case.f.provider, proof['binding'], journal), 'TECHNICAL_NOEXEC')
        self.case.f.provider.continue_received_analysis.assert_not_called()

    def test_never_admit_or_execute_or_settle_from_an_invalid_lookup(self):
        from copy import deepcopy
        from worker.analysis_initial_expiry import expire
        from worker.analysis_response_recovery import validate_observation
        from worker.core import Review
        f = self.case.f
        for repair in (False, True):
            with self.assertRaises(Review):
                validate_observation(f.provider, self.envelope, self.fixture.payload, self.then-1810,
                                     now=self.now, retained=True, repair=repair)
        for key, value in [('capture_name','wrong'),('shared_sha256','a'*64),
                           ('historical_capture_sha256','b'*64),('history_restored',True),
                           ('observed_at', self.then+60),('status','CHALLENGE_REQUIRED'),
                           ('errors',[]),('operation_completed',True),('provider_messages',1)]:
            wrong = deepcopy(self.envelope)
            wrong['expired_sent_lookup'][key] = value
            with self.subTest(key=key), self.assertRaises(Review):
                expire(f.provider, wrong, now=self.now, permitted=lambda:True)
        with self.assertRaises(Review):
            expire(f.provider, self.envelope, now=self.now+121, permitted=lambda:True)
        self.assertEqual(f.row('api_requests')['state'], 'NEEDS_REVIEW')
        self.assertIsNone(f.row('api_requests')['output'])
        self.assertIsNone(self.case.db.execute('SELECT 1 FROM research_browser_responses').fetchone())
        self.assertEqual(self.case.db.execute('SELECT count(*) FROM order_intents').fetchone()[0], 1)
        self.case.f.provider.continue_received_analysis.assert_not_called()
