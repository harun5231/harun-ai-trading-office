"""The bounded browser observer searches for the original operation, never sends it."""
import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from agent import native_received_analysis as observer
from agent import native_received_screening as screening
from agent.native_daily_room import DailyRoom, JOURNAL_NAME, identities, retain_prefix_snapshot
from agent.native_prompt_composition import PromptCompositionCache
from agent.native_screening_recovery import NATIVE_DOM_SHA256
from tests import test_received_screening_rounds as rounds
from tests.test_native_daily_room import History
from tests.test_native_received_analysis import ReadBridge
from worker.account_state import screening_contract


class ScreeningHistorySearchTests(unittest.TestCase):
    def setUp(self):
        self.fixture = rounds.ReceivedScreeningRoundsTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.case = self.fixture.case
        self.complete = copy.deepcopy(self.case.raw.messages)
        self.prefix = self.complete[:-2]
        self.epoch = 1795710900
        clock = patch.object(observer.time, 'time', side_effect=lambda: self.epoch + self.case.raw.current)
        clock.start()
        self.addCleanup(clock.stop)
        self.case.raw.session_observation = lambda: {'reason': self.case.status, 'counts': {}}
        self.bind(self.prefix)
        self.case.raw.messages = copy.deepcopy(self.prefix)
        self.journal = (self.case.root / JOURNAL_NAME).read_bytes()

    def bind(self, rows, *, day='2026-11-05', room_id='a' * 32, state='BOUND', binding=None):
        with self.case.room.store.open() as db:
            db.execute('UPDATE daily_rooms SET anchors=?, state=? WHERE day=?',
                       (json.dumps(identities(rows)), state, day))
            if binding is not None:
                db.execute('UPDATE daily_rooms SET binding=? WHERE day=?', (json.dumps(binding), day))
        retain_prefix_snapshot(self.case.root, day, room_id, rows)

    def forbidden(self, *args, **kwargs):
        self.fail('history recovery tried to render, send, create, upload, or call Mini')

    def keep_only_reads(self, raw):
        raw.ask = raw._upload = raw._answer = raw._fresh_conversation = self.forbidden
        raw.composer.fill = raw.button.click = self.forbidden

    def observe(self):
        result = self.fixture.invoke()
        proof = result['observation']
        self.assertEqual([proof[key] for key in ('model_calls', 'provider_messages', 'uploads', 'orders_sent')], [0]*4)
        self.assertFalse(result['operation_completed'])
        return result, proof

    def test_matching_prefix_reopens_history_until_original_cached_prompt_is_visible(self):
        raw = self.case.raw
        self.case.room.history.rooms = [('Analisis RUNE', self.prefix)]
        self.case.native.user_prompt = self.forbidden

        def readonly_status(*, maintenance_allowed):
            self.assertFalse(maintenance_allowed())
            return 'CONNECTED'

        raw.status = readonly_status

        def wait(milliseconds):
            raw.wait(milliseconds)
            if 0.75 <= raw.current < 1.0:
                raw.messages = copy.deepcopy(self.complete)

        raw.page.wait_for_timeout = wait
        result, proof = self.observe()
        self.assertEqual(self.case.room.history.selected, ['Analisis RUNE'])
        self.assertEqual(result['error_count'], 0)
        self.assertTrue(proof['operation_scope']['verified'])
        self.assertEqual(proof['rows'][0]['text'], self.complete[-2]['text'])
        self.assertEqual(proof['screening_history_search']['outcome'], 'TARGET_OBSERVED')
        self.assertEqual((self.case.root / JOURNAL_NAME).read_bytes(), self.journal)

    def test_prepended_older_page_keeps_the_same_exact_request_at_a_new_offset(self):
        older_marker = 'HARUN_' + '1' * 32
        owned = copy.deepcopy(self.complete)
        owned[0]['text'] += '\n\n' + older_marker
        self.bind(owned[:-2], binding=dict(first_prompt_sha256=observer.text_sha(owned[0]['text']),
            marker=older_marker, history_titles=['Analisis RUNE']))
        self.journal = (self.case.root / JOURNAL_NAME).read_bytes()
        older = [dict(role='user', text='Pertanyaan sebelumnya.'),
            dict(role='assistant', text='Balasan sebelumnya.', complete=True, id='old-page-reply')]
        reopened = older + owned
        reopened[3]['id'] = 'rehydrated-bound-assistant'
        self.case.room.history.rooms = [('Analisis RUNE', reopened)]
        self.keep_only_reads(self.case.raw)
        self.case.native.user_prompt = self.forbidden

        result, proof = self.observe()

        self.assertEqual(result['error_count'], 0)
        self.assertTrue(proof['room_witness']['same_loaded_room_verified'])
        self.assertTrue(proof['operation_scope']['verified'])
        self.assertEqual(proof['row_offset'], len(older) + len(self.prefix))
        self.assertEqual(proof['rows'], self.case.raw._turns()[-2:])
        self.assertEqual(proof['stable_snapshot_reads'], 4)
        self.assertEqual(proof['screening_history_search']['outcome'], 'TARGET_OBSERVED')
        self.assertFalse(proof['screening_history_search']['strict_prefix_verified'])
        self.assertEqual((self.case.root / JOURNAL_NAME).read_bytes(), self.journal)

    def test_prepended_window_needs_every_original_row_directly_before_one_request(self):
        from agent.native_screening_recovery import _room_record

        payload = self.fixture.payload
        record = _room_record(self.case.root, payload['operation'][:10])
        cached = self.case.cache.read(payload)
        older = [dict(role='user', text='Older question.'),
            dict(role='assistant', text='Older answer.', complete=True, id='older-reply')]
        target = self.complete[-2:]
        prefix = copy.deepcopy(self.prefix)
        wrong_user = [{**prefix[0], 'id': 'different-user-id'}, *prefix[1:]]
        wrong_reply = [prefix[0], {**prefix[1], 'text': 'Changed historical reply.'}, *prefix[2:]]
        wrong_order = [prefix[1], prefix[0], *prefix[2:]]
        moved = [*prefix, dict(role='user', text='Intervening user turn.')]
        for label, rows, url in (
                ('exact shifted', older + prefix + target, record['url']),
                ('wrong user ID', older + wrong_user + target, record['url']),
                ('changed reply', older + wrong_reply + target, record['url']),
                ('wrong order', older + wrong_order + target, record['url']),
                ('moved target', older + moved + target, record['url']),
                ('duplicate', older + prefix + target + target, record['url']),
                ('missing', older + prefix, record['url']),
                ('wrong room', older + prefix + target, 'https://app.neurobro.ai/other')):
            with self.subTest(label=label):
                found = screening.history_target(rows, record, cached, payload, self.case.root, url, 'BOUND')
                self.assertIs(found['target'], True if label == 'exact shifted' else None)
                self.assertFalse(found['strict_prefix_verified'])
                self.assertNotIn('terminal_ancestor', found)

    def test_missing_prompt_creates_strict_read_only_negative_proof_and_restart_checkpoint(self):
        original = self.case.raw
        self.case.room.history.rooms = [('Analisis RUNE', self.prefix)]
        result, proof = self.observe()
        search = proof['screening_history_search']
        self.assertTrue(result['history_restored'])
        self.assertEqual(proof['operation_scope']['reason'], 'INITIAL_PROMPT_NOT_FOUND')
        self.assertEqual(proof['rows'], [])
        self.assertEqual(proof['stable_snapshot_reads'], 4)
        self.assertEqual(search['outcome'], 'TARGET_ABSENT')
        self.assertTrue(search['strict_prefix_verified'])
        self.assertTrue(search['history_reselected'])
        self.assertEqual(search['marker_mentions'], 0)
        self.assertEqual(search['anchors_count'], len(self.prefix))
        self.assertGreaterEqual(original.current, 5)
        capture = json.loads((self.case.root / result['capture_name']).read_bytes())
        self.assertEqual(search['rows_sha256'], observer.native_digest(capture['rows']))
        self.assertEqual((self.case.root / JOURNAL_NAME).read_bytes(), self.journal)

        # A fresh process and WIB day still use the original operation/day.
        raw = ReadBridge(self.prefix)
        raw.current = original.current + 1
        raw.status = original.status
        raw.session_observation = original.session_observation
        self.keep_only_reads(raw)
        self.case.raw = raw
        history = History(raw)
        history.rooms = [('Analisis RUNE', self.complete)]
        room = DailyRoom(raw, self.case.native, self.case.root, history=history)
        self.case.room = room
        self.case.delegated.daily_room = room
        self.case.delegated.bridge = raw
        _, second = self.observe()
        self.assertTrue(second['history_search_cooldown'])
        self.assertEqual(history.selected, [])
        self.epoch += 86400
        result, proof = self.observe()
        self.assertEqual(result['error_count'], 0)
        self.assertEqual(proof['room']['day'], '2026-11-05')
        self.assertTrue(proof['operation_scope']['verified'])
        self.assertEqual(proof['screening_history_search']['outcome'], 'TARGET_OBSERVED')

    def retained_terminal_predecessor(self):
        operation = self.fixture.payload['operation'].rsplit(':', 2)[0] + ':8:1'
        body = {key: value for key, value in self.fixture.payload.items() if key != 'request_sha256'}
        body.update(operation=operation, marker='HARUN_' + observer.text_sha(operation)[:32])
        prior = {**body, 'request_sha256': observer.digest(body)}
        rendered = self.case.cache.store(prior, body['prompt'], 'b'*64)
        prefix = self.prefix + [dict(role='user', text=rendered, attachments=[])]
        self.bind(prefix, state='SENT')
        self.journal = (self.case.root / JOURNAL_NAME).read_bytes()
        anchors = identities(prefix)
        ui = screening.terminal_body_ui(rendered + '\n15.24\n'
            'Neurobro tidak dapat menjawab pertanyaan ini\nTanyakan apa saja\n\n'
            'Neurobro bisa keliru. Bukan nasihat keuangan.', rendered, prior['marker'])
        proof = dict(kind=screening.TERMINAL_ERROR_KIND, schema_version=1, operation=operation,
            request_sha256=prior['request_sha256'], marker=prior['marker'],
            payload_sha256=observer.native_digest(prior), native_source_sha256=NATIVE_DOM_SHA256,
            room=dict(day='2026-11-05', room_id='a'*32, url=self.case.raw.page.url),
            rendered_prompt_sha256=observer.text_sha(rendered), row_count=len(anchors),
            user_row=len(anchors)-1, row_identities=anchors, user_identity_sha256=anchors[-1],
            rows_identity_sha256=observer.native_digest(anchors),
            prefix_identity_sha256=observer.native_digest(anchors[:-1]),
            terminal_ui=ui, observed_at=self.epoch-5, stable_snapshot_reads=4)
        path = self.case.root / screening.retain_terminal_error(self.case.root, proof, rendered)
        reopened = copy.deepcopy(prefix)
        reopened[1]['id'] = 'rehydrated-old-assistant'
        reopened.append(dict(role='assistant', complete=True, id='late-predecessor',
            text='{"SYMBOLS":["SOLUSDT"]}'))
        return proof, path, reopened

    def test_late_predecessor_reply_proves_only_target_absence_in_owned_room(self):
        predecessor, _, reopened = self.retained_terminal_predecessor()
        raw = self.case.raw
        self.keep_only_reads(raw)
        self.case.room.history.rooms = [('Analisis RUNE', reopened)]
        result, proof = self.observe()
        search = proof['screening_history_search']
        self.assertEqual(self.case.room.history.selected, ['Analisis RUNE'])
        self.assertEqual(result['error_count'], 0)
        self.assertTrue(result['history_restored'])
        self.assertGreaterEqual(raw.current, 5)
        self.assertEqual(proof['stable_snapshot_reads'], 4)
        self.assertEqual(search['outcome'], 'TARGET_ABSENT_AFTER_TERMINAL_ANCESTOR')
        self.assertTrue(search['strict_prefix_verified'])
        self.assertEqual(search['rows_count'], search['anchors_count'] + 1)
        self.assertEqual(search['target_matches'], 0)
        self.assertEqual(search['marker_mentions'], 0)
        self.assertEqual(search['terminal_ancestor'], {
            **{key: predecessor[key] for key in ('operation','request_sha256','rendered_prompt_sha256',
                'rows_identity_sha256','user_identity_sha256')},
            'assistant_sha256': observer.text_sha(reopened[-1]['text'])})
        self.assertEqual(proof['rows'], [])
        self.assertEqual(proof['operation_scope']['reason'], 'INITIAL_PROMPT_NOT_FOUND')
        self.assertFalse(proof['operation_scope']['verified'])
        self.assertEqual((self.case.root / JOURNAL_NAME).read_bytes(), self.journal)

    def test_foreign_incomplete_or_unproved_late_tail_does_not_prove_absence(self):
        from agent.native_screening_recovery import _room_record

        _, path, reopened = self.retained_terminal_predecessor()
        payload = self.fixture.payload
        record = _room_record(self.case.root, payload['operation'][:10], allow_sent=True)
        cached = self.case.cache.read(payload)

        def classify(rows, url=record['url']):
            return screening.history_target(rows, record, cached, payload, self.case.root, url, 'SENT')

        for name, changed, url in (
                ('incomplete', reopened[:-1]+[{**reopened[-1], 'complete': False}], record['url']),
                ('extra user', reopened[:-1]+[dict(role='user', text='Unrelated user')], record['url']),
                ('foreign', reopened, 'https://app.neurobro.ai/other'),
                ('duplicate assistant ID', reopened[:-1]+[{**reopened[-1], 'id': reopened[1]['id']}], record['url']),
                ('quoted target marker', reopened[:-1]+[{**reopened[-1], 'text': payload['marker']}], record['url']),
                ('unbound marker', reopened[:-1]+[dict(role='user', text='Partial '+payload['marker'])], record['url'])):
            with self.subTest(name=name):
                result = classify(changed, url)
                self.assertIsNone(result['target'])
                self.assertNotIn('terminal_ancestor', result)
        path.unlink()
        result = classify(reopened)
        self.assertIsNone(result['target'])
        self.assertNotIn('terminal_ancestor', result)

    def test_historical_assistant_ids_can_rehydrate_repeatedly_during_sampling(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures' /
            'native_daily_prefix_assistant_ids_20261126.json').read_text())
        self.assertEqual(fixture['operation'], '2026-11-26:robot-v9:0:screening:1:2')
        self.assertEqual(fixture['submitted_state'], 'UNKNOWN')
        raw = self.case.raw
        self.case.room.history.rooms = [('Analisis RUNE', self.complete)]
        changes = []

        def wait(milliseconds):
            raw.wait(milliseconds)
            if self.case.room.history.selected and len(changes) < 3:
                changes.append(raw.current)
                raw.messages[1]['id'] = f'rehydrated-assistant-{len(changes)}'

        raw.page.wait_for_timeout = wait
        result, proof = self.observe()
        self.assertEqual(len(changes), 3)
        self.assertEqual(result['error_count'], 0)
        self.assertTrue(proof['operation_scope']['verified'])
        self.assertEqual(proof['stable_snapshot_reads'], 4)

    def test_wrong_room_with_exact_prompt_does_not_authorize_result(self):
        changed = copy.deepcopy(self.complete)
        changed[1]['text'] = 'Changed historical reply with same first prompt.'
        self.case.room.history.rooms = [('Analisis RUNE', changed)]
        result, proof = self.observe()
        self.assertGreater(result['error_count'], 0)
        self.assertNotIn('screening_history_search', proof)
        self.assertFalse(proof.get('operation_scope', {}).get('verified', False))

    def test_partial_history_with_matching_target_cannot_authorize_result(self):
        self.case.room.history.rooms = [('Other title', self.complete[-4:])]
        result, proof = self.observe()
        self.assertGreater(result['error_count'], 0)
        self.assertFalse(proof.get('operation_scope', {}).get('verified', False))

    def test_marker_seen_in_an_unbound_view_prevents_absent_retirement_proof(self):
        partial = self.complete[-2:]
        self.case.raw.messages = copy.deepcopy(partial)
        self.case.room.history.rooms = [('Analisis RUNE', self.prefix)]
        result, proof = self.observe()
        self.assertEqual(result['error_count'], 0)
        self.assertEqual(proof['screening_history_search']['outcome'], 'INCONCLUSIVE')
        self.assertFalse(proof['operation_scope']['verified'])

    def test_duplicate_target_is_distinct_from_missing_and_never_accepted(self):
        self.case.room.history.rooms = [('Analisis RUNE', self.complete + self.complete[-2:])]
        _, proof = self.observe()
        self.assertEqual(proof['operation_scope']['reason'], 'INITIAL_PROMPT_NOT_UNIQUE')
        self.assertEqual(proof['screening_history_search']['target_matches'], 2)
        self.assertFalse(proof['operation_scope']['verified'])

    def test_pending_original_reply_waits_without_another_history_selection(self):
        partial = self.complete[:-1] + [{**self.complete[-1], 'complete': False}]
        self.case.room.history.rooms = [('Analisis RUNE', partial)]
        _, proof = self.observe()
        self.assertEqual(proof['operation_scope']['reason'], 'SCREENING_REPLY_NOT_COMPLETE')
        self.assertFalse(proof['operation_scope']['verified'])
        self.case.raw.messages = copy.deepcopy(self.complete)
        _, proof = self.observe()
        self.assertTrue(proof['operation_scope']['verified'])
        self.assertEqual(self.case.room.history.selected, ['Analisis RUNE'])

    def test_retained_complete_reply_and_review_reuse_original_capture_after_dom_loss(self):
        self.case.raw.messages = copy.deepcopy(self.complete)
        client = self.fixture.install_review()
        self.fixture.review(self.fixture.invoke())
        original, original_proof = self.observe()
        self.assertEqual(client.calls, 1)
        self.assertTrue(original_proof['review_receipts'])
        self.case.raw.messages = copy.deepcopy(self.prefix)
        self.case.room.history.select = self.forbidden
        resumed, proof = self.observe()
        self.assertEqual(resumed['capture_name'], original['capture_name'])
        self.assertEqual(resumed['capture_sha256'], original['capture_sha256'])
        self.assertEqual(proof, original_proof)
        self.assertEqual(client.calls, 1)

    def test_expired_technical_response_survives_partial_history_and_later_failed_captures(self):
        # Source shape from 46075052688, without retaining private chat text.
        self.complete[-1]['text'] = ('SOLUSDT adalah kandidat. Data yang diperoleh belum cukup.\n'
            '{"SYMBOLS":["SOLUSDT"]}')
        self.case.raw.messages = copy.deepcopy(self.complete)
        client = self.fixture.install_review()
        with self.assertRaisesRegex(ValueError, 'NEUROBRO_INPUT_UNREADABLE'):
            self.fixture.review(self.fixture.invoke())
        self.assertEqual(client.calls, 1)
        ended = dict(hook_source_sha256=screening.ANALYSIS_COMPOSE_RETURN_FAILURE_HOOK,
            value=dict(phase='INITIAL', accepted_reply_sha256=None, followup_intent_sha256=[],
                at=observer.time.time(), chain=[{}, {'class':'ReplyIncomplete', 'reason':'NEUROBRO_INPUT_UNREADABLE'}]))
        with patch.object(screening, 'read_ended_return', return_value=ended):
            original, _ = self.observe()
            capture = json.loads((self.case.root / original['capture_name']).read_bytes())
            index = self.case.root / screening._ended_capture_index(self.fixture.payload)
            self.assertTrue(index.exists())
            self.epoch += 3600
            self.case.raw.messages = copy.deepcopy(self.prefix[-2:])
            self.case.room.history.select = self.forbidden
            with patch('os.scandir', side_effect=self.forbidden):
                resumed, _ = self.observe()
            self.assertTrue(resumed['retained_screening_end'])
            self.assertEqual(resumed['capture_name'], original['capture_name'])

            # The previous runtime lacks an index. Failed reload artifacts
            # must not push the authentic capture out of the read window.
            index.unlink()
            for attempt in range(12):
                observer._save(self.case.root, {**capture, 'stage':'BOUND_ROOM_RESTORE',
                    'errors':[{'reason':'NEUROBRO_DAILY_ROOM_HISTORY_DEADLINE'}], 'attempt':attempt})
            resumed, proof = self.observe()
            self.assertTrue(resumed['retained_screening_end'])
            self.assertEqual(resumed['capture_sha256'], original['capture_sha256'])
            self.assertEqual(proof, original['observation'])
        self.assertEqual(client.calls, 1)
        self.assertEqual((self.case.root / JOURNAL_NAME).read_bytes(), self.journal)

    def test_authentication_required_does_not_select_history(self):
        self.case.status = 'CHALLENGE_REQUIRED'
        self.case.room.history.select = self.forbidden
        result, proof = self.observe()
        self.assertEqual(result['status'], 'CHALLENGE_REQUIRED')
        self.assertFalse(result['history_restore_attempted'])
        self.assertNotIn('screening_history_search', proof)

    def make_unbound_initial(self):
        operation = '2026-11-05:robot-v9:0:screening:0:1'
        prompt, schema = screening_contract(1)
        body = dict(operation=operation, provider='NEUROBRO_WEB',
                    contract_version='neurobro-browser-decision-v2', prompt=prompt,
                    output_schema=schema, context=None, marker='HARUN_' + observer.text_sha(operation)[:32])
        payload = dict(body, request_sha256=observer.digest(body))
        cache = PromptCompositionCache(self.case.native, self.case.root)
        rendered = cache.store(payload, prompt, 'a'*64)
        self.fixture.payload = payload
        self.fixture.request['payload'] = payload
        self.bind([], state='SENT', binding=dict(marker=payload['marker'],
            first_prompt_sha256=observer.text_sha(rendered.replace('\r\n', '\n').strip()), history_titles=[]))
        return rendered

    def test_unbound_initial_exhaustion_is_only_unknown_and_has_no_result(self):
        self.make_unbound_initial()
        self.case.room.history.rooms = [('Earlier chat', self.prefix)]
        result, proof = self.observe()
        self.assertEqual(result['error_count'], 0)
        self.assertTrue(result['history_restore_attempted'])
        self.assertFalse(result['history_restored'])
        self.assertEqual(proof['screening_history_search']['outcome'], 'UNBOUND_INITIAL_EXHAUSTED')
        self.assertEqual(proof['operation_scope']['reason'], 'INITIAL_PROMPT_NOT_FOUND')
        self.assertEqual(proof['room']['anchors'], [])
        self.assertEqual(proof['rows'], [])

    def test_unbound_partial_marker_never_counts_as_exhausted(self):
        self.make_unbound_initial()
        marker = self.fixture.payload['marker']
        self.case.raw.messages = [dict(role='user', text='Partial old display ' + marker, attachments=[])]
        self.case.room.history.rooms = [('Earlier chat', self.prefix)]
        result, proof = self.observe()
        self.assertGreater(result['error_count'], 0)
        self.assertNotIn('screening_history_search', proof)


if __name__ == '__main__':
    unittest.main()
