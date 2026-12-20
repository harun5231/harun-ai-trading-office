"""Observe the existing actor transaction with local DOM and dialogue fixtures."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agent.native_send_availability import install_send_availability
from tests import test_native_browser_hook as fixtures


class OfficeActorPhaseTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.NativeFreshFollowupTests()
        self.case.harness()
        self.addCleanup(self.case.doCleanups)
        self.native = {'provider': 'NEUROBRO_WEB', 'status': 'BUSY', 'agent': {'phase': None}}
        self.actor = SimpleNamespace(status=Mock(return_value=self.native), _bridge=self.case.hook)
        self.original = self.actor.status
        guard = install_send_availability(self.case.hook, self.actor, '.')
        guard._publish = Mock()  # No diagnostic file in the fixture.

    def test_initial_and_followup_events_keep_dispatch_and_receipts_intact(self):
        case = self.case
        seen = []
        def observe(callback):
            def run(*args, **kwargs):
                current = self.actor.status()['office_dialogue']
                if not seen or seen[-1] != current:
                    seen.append(current)
                return callback(*args, **kwargs)
            return run
        case.bridge.after_click = observe(case.bridge.after_click)
        case.bridge._answer = observe(case.bridge._answer)
        case.bridge.page.wait_for_timeout = observe(case.bridge.page.wait_for_timeout)
        case.reasoner.request.side_effect = observe(case.reasoner.request.side_effect)
        case.refresh.side_effect = observe(case.refresh.side_effect)
        result = case.ask()
        self.assertEqual(seen, [{'phase': p, 'symbol': 'BTCUSDT'} for p in
            ('SEND', 'ANALYZE', 'REVIEW', 'COMPOSE', 'SEND', 'ANALYZE', 'REVIEW')])
        self.assertEqual(self.actor.status(), self.native)
        self.assertNotIn('office_dialogue', result)
        self.assertNotIn('office_dialogue', self.native)
        self.assertEqual((case.bridge.clicks, case.reasoner.request.call_count), (2, 2))
        self.assertEqual([event[0] for event in case.events], ['REFRESH', 'INTENT', 'COMPLETE'])

    def test_composition_and_review_exceptions_clear_without_another_send(self):
        case = self.case
        seen = []
        def fail(request):
            seen.append(self.actor.status()['office_dialogue'])
            raise RuntimeError('private')
        case.hook.prompt_cache = Mock()
        case.hook.prompt_cache.read.return_value = None
        case.reasoner.compose.side_effect = fail
        with patch('agent.native_chart_followup.material_dispatch_provenance', return_value={}), \
                self.assertRaises(fixtures.NotSubmitted):
            case.ask()
        self.assertEqual(self.actor.status(), self.native)
        self.assertEqual(case.bridge.clicks, 0)
        case.hook.prompt_cache = None
        case.reasoner.request.side_effect = fail
        with self.assertRaises(fixtures.OutcomeUnknown):
            case.ask()
        self.assertEqual(seen, [{'phase': p, 'symbol': 'BTCUSDT'} for p in ('COMPOSE', 'REVIEW')])
        self.assertEqual(self.actor.status(), self.native)
        self.assertEqual(case.bridge.clicks, 1)

    def test_bridge_replacement_old_version_and_malformed_fields_do_not_leak(self):
        self.case.hook._office_dialogue = ('SEND', 'BTCUSDT')
        self.actor._bridge = SimpleNamespace(ask=Mock(), fresh_charts=SimpleNamespace())
        status = self.actor.status
        install_send_availability(self.actor._bridge, self.actor, '.')
        self.assertIs(self.actor.status, status)
        self.assertIs(self.actor.status(), self.native)
        self.original.assert_called_once_with()
        for bad in [('SEND', None), ('SEND', 'BTCUSDT\nPRIVATE'), ('PRIVATE', 'BTCUSDT'),
                    ('REVIEW', 'BTCUSDT', 'PRIVATE'), {'phase': 'SEND', 'prompt': 'PRIVATE'}]:
            self.actor._bridge._office_dialogue = bad
            self.assertIs(self.actor.status(), self.native)
        self.actor._bridge._office_dialogue = ('REVIEW', 'ETHUSDT')
        self.assertEqual(self.actor.status()['office_dialogue'], {'phase': 'REVIEW', 'symbol': 'ETHUSDT'})
        self.native['status'] = 'CHALLENGE_REQUIRED'
        self.assertIs(self.actor.status(), self.native)

    def test_status_spanning_different_turns_omits_the_phase(self):
        self.case.hook._office_dialogue = ('SEND', 'BTCUSDT')
        def reconnect():
            self.actor._bridge = SimpleNamespace(_office_dialogue=('COMPOSE', 'ETHUSDT'))
            return self.native
        self.original.side_effect = reconnect
        self.assertIs(self.actor.status(), self.native)
