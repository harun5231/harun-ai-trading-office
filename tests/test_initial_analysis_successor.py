"""Read-only fixtures for exhausted first searches and actual next-ranked admission."""
import copy
import json
import unittest
from unittest.mock import patch

from agent import native_daily_room as daily, native_received_analysis as observer
from agent.neurobro_reply import public_analysis_prompt
from tests import test_initial_analysis_recovery as initial, test_top50_release as ranked
from tests.test_native_received_analysis import ReadBridge
from tests.test_native_daily_room import native, History
from worker import analysis_response_recovery as recovery


class FirstAnalysisSuccessorTests(unittest.TestCase):
    def setUp(self):
        case = initial.InitialAnalysisRecoveryTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        c = case.browser
        self.f = case.f
        c.room.history.rooms = copy.deepcopy(case.old[:2])
        with c.room.store.open() as db:
            db.execute('UPDATE daily_rooms SET updated_at=?', (ranked.NOW-40,))
        receipt = case.f.posted_terminal()['observation']['analysis_ended_return']
        path = c.root / receipt['name']
        path.write_text(daily.canonical(receipt['value']))
        path.chmod(0o600)
        with patch.object(observer.time, 'time', side_effect=lambda: ranked.NOW+1000+c.raw.current):
            result = c.invoke()
        self.assertIn('analysis_history_absence', result['observation'], str(result['observation']['errors']))
        self.assertEqual((c.raw.clicks, c.raw.fresh_calls), (0, 0))
        self.file = c.root / result['capture_name']
        recovery._retire_unknown_analysis(case.f.provider, result, now=ranked.NOW+1012)
        case.rank.check_restart_after_noexec('UNKNOWN_NOEXEC')
        body, _, pin = case.f.source.request_body(ranked.CYCLE+':analysis-v9:HYPEUSDT',
            ranked.ranking.prompt('HYPEUSDT'), ranked.SETUP_SCHEMA_V4, dict(case.f.context, symbol='HYPEUSDT'))
        self.next = dict(body, request_sha256=pin)
        self.previous = case.user, case.reply
        api = native()
        api.user_prompt = public_analysis_prompt
        self.raw = ReadBridge()
        history = History(self.raw)
        history.rooms = copy.deepcopy(c.room.history.rooms)
        self.raw.messages = copy.deepcopy(history.rooms[-1][1])
        self.room = daily.DailyRoom(self.raw, api, c.root, wall_clock=lambda: ranked.NOW+1080, history=history)

    def fresh(self, payload):
        with self.room.operation(payload):
            self.room.fresh()

    def test_distinct_rank_uses_empty_selection_after_restart(self):
        self.fresh(self.next)
        with self.room.store.open() as db:
            state, binding = db.execute('SELECT state,binding FROM daily_rooms').fetchone()
        self.assertEqual(state, 'PREPARED')
        self.assertEqual(json.loads(binding)['marker'], self.next['marker'])
        self.assertEqual((self.raw.fresh_calls, self.raw.clicks), (1, 0))
        self.assertTrue(self.file.exists())

    def test_old_operation_and_changed_history_do_not_clear_selection(self):
        with self.assertRaises(ValueError):
            self.fresh(self.f.payload)
        self.raw.messages = list(self.previous)
        with self.assertRaises(ValueError):
            self.fresh(self.next)
        self.raw.messages = copy.deepcopy(self.room.history.rooms[-1][1])
        self.room.history.rooms.reverse()
        with self.assertRaises(ValueError):
            self.fresh(self.next)
        self.room.history.rooms.reverse()
        self.file.write_bytes(b'{}')
        with self.assertRaises(ValueError):
            self.fresh(self.next)
        self.assertEqual((self.raw.fresh_calls, self.raw.clicks), (0, 0))
        with self.room.store.open() as db:
            self.assertEqual(db.execute('SELECT state FROM daily_rooms').fetchone(), ('SENT',))


if __name__ == '__main__':
    unittest.main()
