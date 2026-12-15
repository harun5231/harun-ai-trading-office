"""Drive the owner poll and the actual dispatch boundaries without a network."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

from agent.native_send_availability import OBSERVATION, REFRESH_SECONDS, install_send_availability


class NotSubmitted(Exception):
    pass


class OutcomeUnknown(Exception):
    pass


class NativeSendRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.now = 1000
        self.page = NS(url='https://app.neurobro.ai/chat/original', is_closed=lambda: False,
                       locator=lambda selector: self, reload=Mock())
        self.ui = ['LIMIT_REACHED', True]
        self.status = Mock(return_value='CONNECTED')
        self.ask = Mock(return_value='real callback')
        self.rows = [dict(role='assistant', complete=True, text='HOLD')]
        self.room = NS(full_turns=lambda: self.rows, _connection=None)
        self.actor = NS(stopping=NS(is_set=Mock(return_value=False)),
                        sessions=NS(active=Mock(return_value=False)), _mode=Mock(return_value='AUTOMATION'))
        self.bridge = NS(ask=self.ask, bridge=NS(page=self.page, status=self.status),
                         daily_room=self.room, fresh_charts=NS(),
                         native=NS(NotSubmitted=NotSubmitted, OutcomeUnknown=OutcomeUnknown))
        self.guard = install_send_availability(self.bridge, self.actor, self.root)
        self.guard.clock = self.guard.wall = lambda: self.now

    def evaluate(self, script, *, timeout):
        return self.ui

    def poll(self, *, allowed=True):
        return self.bridge.status(maintenance_allowed=lambda: allowed)

    def read(self):
        return json.loads((self.root / OBSERVATION).read_text())

    def test_owner_detects_limit_and_recovers_same_day_without_sending_a_probe(self):
        self.assertEqual(self.poll(), 'CONNECTED')
        self.assertEqual(self.read()['state'], 'LIMIT_REACHED')
        with self.assertRaisesRegex(NotSubmitted, 'UNAVAILABLE'):
            self.bridge.ask('original')
        with self.assertRaises(OutcomeUnknown):
            self.bridge.fresh_charts.send_availability.before_send(followup=True)
        self.assertEqual(self.read()['blocked_sends'], 2)
        self.now += 20
        self.ui = None
        self.poll()
        with self.assertRaises(NotSubmitted):
            self.bridge.ask('original')
        self.ui = ['READY', False]
        self.now += 20
        self.poll()
        diag = self.read()
        self.assertEqual((diag['state'], diag['limited_at'], diag['recovered_at']), ('READY', 1000, 1040))
        self.assertEqual(self.rows[-1]['text'], 'HOLD')
        self.ask.assert_not_called()
        self.page.reload.assert_not_called()
        self.assertEqual(self.bridge.ask('original'), 'real callback')
        self.ask.assert_called_once_with('original')

    def test_stale_limit_uses_bounded_idle_reload_but_never_infers_recovery(self):
        self.poll()
        self.now += REFRESH_SECONDS - 1
        self.poll()
        self.page.reload.assert_not_called()
        self.now += 1
        self.page.reload.side_effect = TimeoutError
        self.poll()
        self.assertEqual(self.read()['state'], 'UNVERIFIED')
        self.assertEqual(self.read()['refresh_count'], 1)
        self.ui = None
        with self.assertRaises(NotSubmitted):
            self.bridge.ask('not ready')
        self.ui = ['LIMIT_REACHED', True]
        self.poll()
        self.page.reload.assert_called_once_with(wait_until='domcontentloaded', timeout=7000)
        self.now += REFRESH_SECONDS
        self.poll()
        self.assertEqual(self.page.reload.call_count, 2)
        self.ask.assert_not_called()
        self.ui = ['READY', False]
        self.poll()
        self.assertFalse(self.guard.blocked)

    def test_owner_inactive_or_chat_in_use_never_reloads(self):
        self.poll()
        self.now += REFRESH_SECONDS
        self.poll(allowed=False)
        self.bridge.status()
        for gate, unsafe, normal in ((self.actor.stopping.is_set, True, False),
                                    (self.actor.sessions.active, True, False),
                                    (self.actor._mode, 'MANUAL', 'AUTOMATION')):
            gate.return_value = unsafe
            self.poll()
            gate.return_value = normal
        self.room._connection = object()
        self.poll()
        self.room._connection = None
        self.rows.append(dict(role='user', complete=True))
        self.poll()
        self.rows[-1] = dict(role='assistant', complete=False)
        self.poll()
        self.rows.pop()
        self.ui = ['LIMIT_REACHED', False]
        self.poll()
        self.ui = ['LIMIT_REACHED', True]
        self.page.url += '-other'
        self.poll()
        self.page.reload.assert_not_called()
        self.now += REFRESH_SECONDS
        self.poll()
        self.page.reload.assert_called_once()

    def test_login_and_challenge_still_take_precedence_over_quota(self):
        for status in ('CHALLENGE_REQUIRED', 'LOGIN_REQUIRED', 'UNAVAILABLE'):
            self.status.return_value = status
            self.assertEqual(self.poll(), status)
            with self.assertRaisesRegex(NotSubmitted, status):
                self.bridge.ask('unavailable')
            with self.assertRaises(OutcomeUnknown):
                self.guard.before_send(followup=True)
        self.page.reload.assert_not_called()
        self.ask.assert_not_called()

    def test_stale_diagnostic_never_controls_a_new_session(self):
        (self.root / OBSERVATION).write_text('{"state":"LIMIT_REACHED"}')
        self.ui = ['READY', False]
        self.poll()
        self.assertEqual(self.read()['state'], 'READY')
        self.assertIsNone(self.read()['limited_at'])
        self.assertEqual((self.root / OBSERVATION).stat().st_mode & 0o777, 0o600)
        self.ui = ['LIMIT_REACHED', True]
        with self.assertRaises(NotSubmitted):
            self.bridge.ask('limit just reached')
        self.ask.assert_not_called()

    def test_ordinary_quota_dialog_is_not_a_reset_or_a_send(self):
        self.status.return_value='UNAVAILABLE'
        self.bridge.bridge._session_observation={'reason':'VISIBLE_BLOCKING_DIALOG'}
        target=Mock()
        target.evaluate.return_value=True
        self.page.locator=lambda _:target
        self.assertEqual(self.poll(),'UNAVAILABLE')
        self.assertEqual([c.args[1] for c in target.evaluate.call_args_list],[False,True])
        self.assertTrue(self.guard.blocked)
        self.assertEqual(self.read()['state'],'LIMIT_REACHED')
        self.poll()
        self.assertEqual([c.args[1] for c in target.evaluate.call_args_list],[False,True,False])
        self.status.return_value='CONNECTED'
        self.page.locator=lambda _:self
        self.ui=None
        self.poll()
        with self.assertRaises(NotSubmitted):self.bridge.ask('original')
        self.ask.assert_not_called()
        self.ui=['READY',False]
        self.now+=10
        self.poll()
        self.assertFalse(self.guard.blocked)
        self.assertEqual(self.read()['recovered_at'],1010)
        self.page.reload.assert_not_called()
        self.ask.assert_not_called()

    def test_modal_never_acts_on_manual_challenge_or_active_operation(self):
        self.status.return_value='UNAVAILABLE'
        self.bridge.bridge._session_observation={'reason':'VISIBLE_BLOCKING_DIALOG'}
        target=Mock()
        target.evaluate.return_value=True
        self.page.locator=lambda _:target
        self.poll(allowed=False)
        self.actor.sessions.active.return_value=True
        self.poll()
        self.actor.sessions.active.return_value=False
        self.actor._mode.return_value='MANUAL'
        self.poll()
        self.actor._mode.return_value='AUTOMATION'
        self.room._connection=object()
        self.poll()
        self.room._connection=None
        self.bridge.bridge._session_observation={'reason':'CHALLENGE_VISIBLE'}
        self.poll()
        target.evaluate.assert_not_called()
        self.ask.assert_not_called()
