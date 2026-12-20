"""Detached model of an unread candidate requiring four long native reads."""
import copy
import json
import unittest
from unittest.mock import patch

from agent import native_received_analysis as observer
from tests import test_initial_analysis_recovery as initial, test_top50_release as ranked
from worker import analysis_response_recovery as recovery


class SlowHistoryTests(unittest.TestCase):
    def setUp(self):
        self.case = case = initial.InitialAnalysisRecoveryTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        c = case.browser
        with c.room.store.open() as db:
            db.execute('UPDATE daily_rooms SET updated_at=?', (ranked.NOW-40,))
        receipt = case.f.posted_terminal()['observation']['analysis_ended_return']
        path = c.root / receipt['name']
        path.write_text(recovery.wire(receipt['value'], ascii=True))
        path.chmod(0o600)
        c.room.history.rooms = copy.deepcopy(case.old[:22])
        long_rows = c.room.history.rooms[18][1]
        for n in range(14):
            long_rows.extend([dict(role='user', text='Older question '+str(n), attachments=[]),
                              dict(role='assistant', text='Prior discussion', id='old-'+str(n), complete=True)])
        current = c.room.original_turns

        def timed_read():
            rows = current()
            c.raw.wait(1800 if len(rows) == 30 else 350)
            return rows

        c.room.original_turns = timed_read

    def search(self):
        c = self.case.browser
        now = ranked.NOW+1000
        with patch.object(observer.time, 'time', side_effect=lambda: now+c.raw.current):
            for _ in range(12):
                result = c.invoke()
                if 'analysis_history_absence' in result['observation']:
                    return result
                now += 25
        return result

    def test_slow_complete_room_earns_all_four_local_reads(self):
        c = self.case.browser
        result = self.search()
        proof = result['observation']
        cursor = json.loads(next(c.root.glob('initial-analysis-history-*')).read_bytes())
        missing = set(range(22)) - set(map(int, cursor['seen']))
        self.assertEqual(missing, set(), f"stable={len(cursor['seen'])}, missing={missing}")
        self.assertEqual(proof['analysis_history_absence']['stable_count'], 22)
        recovery._retire_unknown_analysis(self.case.f.provider, result, now=proof['finished_at']+1)
        self.case.rank.check_restart_after_noexec('UNKNOWN_NOEXEC')
        self.assertEqual((c.raw.clicks, c.raw.fresh_calls), (0, 0))

    def test_incomplete_foreign_reply_cannot_retire(self):
        c = self.case.browser
        c.room.history.rooms[18][1][-1]['complete'] = False
        result = self.search()
        self.assertNotIn('analysis_history_absence', result['observation'])
        self.assertEqual(self.case.f.row('api_requests')['state'], 'NEEDS_REVIEW')
        self.assertEqual((c.raw.clicks, c.raw.fresh_calls), (0, 0))

    def test_disjoint_slow_histories_can_each_finish(self):
        c = self.case.browser
        older = copy.deepcopy(c.room.history.rooms[18][1][2:])
        for index in (2, 10):
            c.room.history.rooms[index][1].extend(copy.deepcopy(older))
        result = self.search()
        search = result['observation']['analysis_history_absence']
        self.assertEqual((search['stable_count'], search['choices_count']), (22, 22))
        self.assertEqual((c.raw.clicks, c.raw.fresh_calls), (0, 0))

    def test_repeated_contents_cannot_close_a_gap(self):
        c = self.case.browser
        c.room.history.rooms[18] = ('Duplicate', copy.deepcopy(c.room.history.rooms[2][1]))
        c.room.history.rooms[18][1][-1]['id'] = 'rotated-assistant'
        result = self.search()
        self.assertNotIn('analysis_history_absence', result['observation'])
        self.assertEqual(self.case.f.row('api_requests')['state'], 'NEEDS_REVIEW')
        self.assertEqual((c.raw.clicks, c.raw.fresh_calls), (0, 0))

    def test_unknown_unanswered_room_needs_independent_evidence(self):
        c = self.case.browser
        c.room.history.rooms[18][1].pop()
        result = self.search()
        self.assertNotIn('analysis_history_absence', result['observation'])
        self.assertEqual(self.case.f.row('api_requests')['state'], 'NEEDS_REVIEW')
        self.assertEqual((c.raw.clicks, c.raw.fresh_calls), (0, 0))

    def test_partial_timestamp_stays_suspect_across_rotations(self):
        c = self.case.browser
        stamp = self.case.user['text'].split('Waktu data: ')[1].split(' UTC.')[0]
        c.room.history.rooms[18][1][-2]['text'] = 'Fragment ' + stamp
        result = self.search()
        self.assertNotIn('analysis_history_absence', result['observation'])
        self.assertEqual(self.case.f.row('api_requests')['state'], 'NEEDS_REVIEW')
        self.assertEqual((c.raw.clicks, c.raw.fresh_calls), (0, 0))

    def singleton(self, label, row_id='historical-1'):
        c = self.case.browser
        c.room.history.rooms[18] = ('Archived room', [
            dict(role='assistant', text='An earlier conversation', complete=True, id=row_id)])
        menu = c.room.history.rows
        def dated_menu():
            choices = menu()
            choices[18]['label'] = label
            return choices
        c.room.history.rows = dated_menu
        return c

    def test_dated_single_assistant_only_counts_as_foreign_after_second_visit(self):
        c = self.singleton('31 Okt 2026')
        final = self.search()
        self.assertGreaterEqual(c.room.history.selected.count('Archived room'), 2)
        self.assertEqual(final['observation']['analysis_history_absence']['stable_count'], 22)
        self.assertGreaterEqual(final['row_count'], 2)
        self.assertEqual(final['last_loaded_row_role'], 'assistant')
        self.assertTrue(final['last_loaded_reply_complete'])
        self.assertFalse(final['same_loaded_room_verified'])
        self.assertEqual(final['observation']['rows'], [])
        recovery._retire_unknown_analysis(self.case.f.provider, final, now=final['observation']['finished_at']+1)
        self.case.rank.check_restart_after_noexec('UNKNOWN_NOEXEC')
        self.assertEqual((c.raw.clicks, c.raw.fresh_calls), (0, 0))

    def test_relative_date_does_not_prove_prior_conversation(self):
        self.singleton('Kemarin')
        self.assertNotIn('analysis_history_absence', self.search()['observation'])

    def test_missing_id_does_not_count_as_earlier_conversation(self):
        self.singleton('31 Okt 2026', '')
        self.assertNotIn('analysis_history_absence', self.search()['observation'])

    def test_changing_id_cannot_close_a_gap(self):
        c = self.singleton('31 Okt 2026')
        select = c.room.history.select
        def changed(row, **kw):
            if row['text'] == 'Archived room':
                c.room.history.rooms[18][1][0]['id'] += 'x'
            return select(row, **kw)
        c.room.history.select = changed
        self.assertNotIn('analysis_history_absence', self.search()['observation'])
