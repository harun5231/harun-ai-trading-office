"""Offline first analysis of a new WIB room, including native timeout custody."""
import copy
import json
import unittest
from unittest.mock import patch

from agent import native_analysis_terminal as terminal
from agent import native_received_analysis as observer
from agent.native_analysis_material import retain_prepared
from agent.native_daily_room import retain_prefix_snapshot
from agent.neurobro_reply import public_analysis_prompt
from tests import test_native_received_analysis as native, test_top50_release as ranked
from worker import analysis_response_recovery as recovery
from worker.core import Review
from worker.screening_response_recovery import ANALYSIS_HOLD_ENDED_RETURN_HOOK, TOP50_OPEN_ENDED_RETURN_HOOK, OFFICE_LIVE_ENDED_RETURN_HOOK


class InitialAnalysisRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.rank = ranked.RankedCoordinatorTests()
        self.rank.setUp()
        self.addCleanup(self.rank.doCleanups)
        self.rank.bind_failed_rank()
        self.f = f = self.rank.fixture
        self.browser = c = native.ReceivedAnalysisObservationTests()
        c.setUp()
        self.addCleanup(c.doCleanups)
        c.request = dict(action=observer.GENERIC_ACTION, payload=f.payload)
        c.cache.original = public_analysis_prompt
        text = c.cache.store(f.payload, f.payload['prompt'], 'f' * 64)
        c.raw.session_observation = lambda: dict(reason='CONNECTED')
        material = f.posted_terminal()['observation']['prepared_materials'][0]['value']
        names = material['attachment_names'][:2]
        retain_prepared(c.root, f.payload, material['chart_evidence'], names, [], text, observed_at=ranked.NOW-50)
        self.user = dict(role='user', text=text, attachments=['UNCONFIRMED'], display_names=names)
        self.reply = dict(role='assistant', text='BTCUSDT HOLD', complete=True, id='prior-answer')
        self.old = [('Old '+str(i), [dict(role='user', text='Previous '+str(i), attachments=[]),
                     dict(self.reply, id='prior-'+str(i))]) for i in range(30)]
        c.raw.messages = self.old[-1][1]
        binding = dict(first_prompt_sha256=observer.text_sha(text.strip()), marker=f.payload['marker'],
                       history_titles=[title for title, _ in self.old])
        with c.room.store.open() as db:
            db.execute("UPDATE daily_rooms SET state='SENT', anchors='[]', binding=?", (json.dumps(binding),))
        retain_prefix_snapshot(c.root, ranked.DAY, 'a'*32, [])

    def test_new_room_precedes_preclick_titles_within_native_budget(self):
        c = self.browser
        c.room.history.rooms = [('New BTC', [self.user, self.reply])] + self.old
        select = c.room.history.select

        def timed_select(*args, **kwargs):
            if c.raw.current + 1 >= c.raw.operation_deadline:
                raise c.native.NotSubmitted('UNAVAILABLE')
            c.raw.wait(1000)
            return select(*args, **kwargs)

        with patch.object(c.room.history, 'select', timed_select):
            result = c.invoke()
        self.assertEqual(c.room.history.selected, ['New BTC'])
        proof = result['observation']
        self.assertTrue(result['history_restored'])
        self.assertEqual(proof['room_recovery']['state'], 'SEALED')
        self.assertEqual(proof['stable_snapshot_reads'], 4)
        self.assertEqual(proof['rows'][1], self.reply)
        self.assertEqual(len(proof['file_tiles'][0]['images']), 2)
        self.assertEqual(proof['prepared_materials'][0]['value']['csv_receipts'], [])
        self.assertEqual((c.raw.fresh_calls, c.raw.clicks), (0, 0))

    def test_duplicate_title_is_only_a_hint(self):
        c = self.browser
        c.room.history.rooms = [('BTC', self.old[0][1]), ('BTC', [self.user, self.reply])]
        proof = c.invoke()['observation']
        self.assertEqual(c.room.history.selected, ['BTC', 'BTC'])
        self.assertEqual(proof['room_recovery']['state'], 'SEALED')
        self.assertEqual(proof['rows'][0]['text'], self.user['text'])
        self.assertEqual(c.raw.clicks, 0)

    def test_untrusted_chat_cannot_complete_or_retire_first_turn(self):
        c = self.browser
        prior = dict(self.user, text=self.user['text'].replace(' UTC.', ' UTC. Earlier.'))
        c.room.history.rooms = [('BTC', [prior, self.reply])]
        proof = c.invoke()['observation']
        self.assertFalse(proof['history_restored'])
        for field in ('room_recovery', 'analysis_posted_terminal', 'analysis_history_absence'):
            self.assertNotIn(field, proof)
        with c.room.store.open() as db:
            self.assertEqual(db.execute('SELECT state, anchors FROM daily_rooms').fetchone(), ('SENT', '[]'))
        self.assertEqual((c.raw.fresh_calls, c.raw.clicks), (0, 0))

    def posted(self):
        c = self.browser
        c.raw.messages = [self.user]
        c.room.history.rooms = [('BTC', [self.user])]
        receipt = self.f.posted_terminal()['observation']['analysis_ended_return']
        value = receipt['value']
        outer, inner = value['chain']
        hook = '/app/agent/native_browser_hook.py'
        outer['frames'][0]['line'] = 1259
        inner['frames'] = [dict(file='/app/browser_runtime/dom.py', function='ask', line=522),
                           dict(file=hook, function='delegated_answer', line=1119),
                           dict(file=hook, function='unknown', line=364)]
        path = c.root / receipt['name']
        path.write_text(recovery.wire(value, ascii=True))
        path.chmod(0o600)
        idle = dict(kind=terminal.IDLE_UI, prompt_sha256=observer.text_sha(self.user['text']))
        now = ranked.NOW+1000
        with patch.object(terminal, 'read_terminal_ui',
                          side_effect=lambda *a, allow_idle=False: idle if allow_idle else None), \
                patch.object(observer.time, 'time', side_effect=lambda: now):
            self.assertNotIn('analysis_posted_terminal', c.invoke()['observation'])
            now += terminal.IDLE_RECHECK_SECONDS + 1
            result = c.invoke()
        self.assertIn('analysis_posted_terminal', result['observation'])
        self.assertEqual(c.room.history.selected, ['BTC'])
        self.assertEqual(c.raw.clicks, 0)
        return result, now + 1

    def test_verified_delegated_timeout_advances_as_unknown_only(self):
        result, now = self.posted()
        recovery._retire_unknown_analysis(self.f.provider, result, now=now)
        self.assertIsNone(self.f.row('api_requests')['output'])
        self.rank.check_restart_after_noexec('UNKNOWN_NOEXEC')

    def test_previous_hook_still_requires_its_own_deadline_frames(self):
        self._check_previous_hook(TOP50_OPEN_ENDED_RETURN_HOOK, 1227, 1091, 340)

    def test_office_hook_still_requires_its_own_deadline_frames(self):
        self._check_previous_hook(OFFICE_LIVE_ENDED_RETURN_HOOK, 1243, 1103, 348)

    def _check_previous_hook(self, hook, ask, delegated, unknown):
        result, now = self.posted()
        entry = result['observation']['analysis_ended_return']
        entry['hook_source_sha256'] = hook
        with self.assertRaises((Review, ValueError)):
            recovery._retire_unknown_analysis(self.f.provider, self.f.seal(result), now=now)
        value = entry['value']
        outer,inner = value['chain']
        outer['frames'][0]['line'] = ask
        inner['frames'][1]['line'] = delegated
        inner['frames'][2]['line'] = unknown
        entry.update(sha256=recovery.digest(value), bytes=len(recovery.wire(value,ascii=True).encode()))
        recovery._retire_unknown_analysis(self.f.provider, self.f.seal(result), now=now)
        self.rank.check_restart_after_noexec('UNKNOWN_NOEXEC')

    def test_timeout_alone_or_changed_evidence_cannot_retire(self):
        source, now = self.posted()
        for change in ('timeout_only', 'different_hook', 'wrong_stack', 'reply', 'missing_chart', 'followup', 'early'):
            with self.subTest(change=change):
                result = copy.deepcopy(source)
                proof = result['observation']
                entry = proof['analysis_ended_return']
                value = entry['value']
                if change == 'timeout_only':
                    proof.pop('analysis_posted_terminal')
                elif change == 'different_hook':
                    entry['hook_source_sha256'] = ANALYSIS_HOLD_ENDED_RETURN_HOOK
                elif change == 'wrong_stack':
                    value['chain'][1]['frames'][1]['function'] = 'review'
                elif change == 'reply':
                    proof['operation_scope']['reply_complete'] = True
                elif change == 'missing_chart':
                    proof['file_tiles'][0]['images'].pop()
                elif change == 'followup':
                    value['followup_intent_sha256'] = ['a'*64]
                elif change == 'early':
                    value['clock'] = value['deadline']-1
                entry.update(sha256=recovery.digest(value), bytes=len(recovery.wire(value, ascii=True).encode()))
                with self.assertRaises((Review, ValueError)):
                    recovery._retire_unknown_analysis(self.f.provider, self.f.seal(result), now=now)
                self.assertEqual(self.f.row('api_requests')['state'], 'NEEDS_REVIEW')

    def search(self, choices):
        c = self.browser
        c.room.history.rooms = choices
        with c.room.store.open() as db:
            row = db.execute('SELECT binding FROM daily_rooms').fetchone()
            binding = dict(json.loads(row[0]), history_titles=[])
            db.execute('UPDATE daily_rooms SET binding=?, updated_at=?', (json.dumps(binding), ranked.NOW - 40))
        ret = self.f.posted_terminal()['observation']['analysis_ended_return']
        path = c.root / ret['name']
        path.write_text(recovery.wire(ret['value'], ascii=True))
        path.chmod(0o600)
        select = c.room.history.select

        def timed_select(*args, **kwargs):
            c.raw.wait(22100)
            return select(*args, **kwargs)

        c.room.history.select = timed_select
        clock = patch.object(observer.time, 'time', side_effect=lambda: ranked.NOW + 1000 + c.raw.current)
        clock.start()
        self.addCleanup(clock.stop)
        return c

    def test_restart_at_next_history_entry_without_titles(self):
        c = self.search(self.old[:2] + [('Target', [self.user, self.reply])])
        for _ in range(2):
            turn = c.invoke()
            self.assertFalse(turn['history_restored'])
            self.assertNotIn('analysis_history_absence', turn['observation'])
        final = c.invoke()
        self.assertEqual(c.room.history.selected, ['Old 0','Old 1','Target'])
        self.assertTrue(final['history_restored'])
        self.assertEqual(final['observation']['room_recovery']['state'], 'SEALED')
        self.assertEqual(c.raw.clicks, 0)

    def test_no_expiry_when_a_foreign_chat_mentions_original_stamp(self):
        old = copy.deepcopy(self.old[:2])
        stamp = self.user['text'].split('Waktu data: ')[1].split(' UTC.')[0]
        old[0][1][0]['text'] += ' ' + stamp
        c = self.search(old)
        for _ in range(4):
            self.assertNotIn('analysis_history_absence', c.invoke()['observation'])

    def test_complete_negative_search_is_nonexecuting_and_survives_restart(self):
        c = self.search(self.old[:2])
        self.assertNotIn('analysis_history_absence', c.invoke()['observation'])
        final = c.invoke()
        proof = final['observation']
        self.assertEqual(proof['errors'], [])
        self.assertFalse(final['history_restored'])
        self.assertEqual(proof['analysis_history_absence']['stable_count'], 2)
        self.assertEqual(proof['rows'], [])
        recovery._retire_unknown_analysis(self.f.provider, final, now=proof['finished_at']+1)
        self.assertIsNone(self.f.row('api_requests')['output'])
        self.rank.check_restart_after_noexec('UNKNOWN_NOEXEC')
        self.assertEqual((c.raw.fresh_calls, c.raw.clicks), (0, 0))
