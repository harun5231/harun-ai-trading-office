"""Exercise the VPS worker HTTP methods without sockets, providers or tickets."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
NOW = 1797412345
ORIGIN = 'https://office.example'
VISIBLE = 'application/json;profile=harun-visible'


def load_worker():
    # The native image supplies these two modules and owns grant validation.
    control = SimpleNamespace(session_status=None,
        login_grant=lambda transport: transport('POST', '/v1/login/grant', {}))
    with patch.dict(sys.modules, {
            'worker.neurobrowser_control': control,
            'worker.research_provider': SimpleNamespace(create_provider=None, selected_provider=None)}):
        spec = spec_from_file_location('worker._native_login_test', ROOT/'vps_native/worker/api_service.py')
        worker = module_from_spec(spec)
        spec.loader.exec_module(worker)
        worker.time = SimpleNamespace(time=lambda: NOW)
        return worker


def research(status='CHALLENGE_REQUIRED', age=10):
    return dict(provider='NEUROBRO_WEB', status=status, profile_persistent=True,
                checked_at=datetime.fromtimestamp(NOW-age, timezone.utc).isoformat())


class NativeLoginTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.worker = load_worker()
        self.state = research()

    def request(self, *, token='C', origin=ORIGIN, accept=VISIBLE, post=None):
        controller = SimpleNamespace(directory=self.directory, office=lambda: dict(
            research=self.state, robot={'robot_on': True}, research_owner_action={'action': 'VERIFY'}))
        handler = self.worker.handler(controller, 'R'*32, 'C'*32, ORIGIN)
        endpoint = handler.__new__(handler)
        endpoint.headers = {'Authorization': 'Bearer '+token*32, 'Origin': origin, 'Accept': accept}
        endpoint.reply = lambda code, body: (code, body)
        if post is None:
            endpoint.path = '/office/status'
            return endpoint.do_GET()
        endpoint.path = '/neurobro/login/start'
        endpoint.headers.update({'Content-Type': 'application/json', 'Content-Length': str(len(post))})
        endpoint.connection = Mock()
        endpoint.rfile = io.BytesIO(post)
        return endpoint.do_POST()

    def notice(self, **kwargs):
        code, value = self.request(**kwargs)
        self.assertEqual(code, 200)
        self.assertEqual(value['robot'], {'robot_on': True})
        self.assertEqual(value['research'], self.state)
        return value['research_owner_action']

    def test_one_visible_claim_across_concurrent_tabs_and_restart(self):
        self.assertEqual(self.request(token='x')[0], 403)
        self.assertEqual(list(self.directory.iterdir()), [])
        for kwargs in (dict(token='R'), dict(origin=None), dict(origin='https://other.example'),
                       dict(accept='application/json')):
            self.assertFalse(self.notice(**kwargs)['notify'])
        with ThreadPoolExecutor(max_workers=6) as group:
            notices = list(group.map(lambda _: self.notice(), range(12)))
        self.assertEqual(sum(n['notify'] for n in notices), 1)
        first = notices[0]
        self.assertEqual(first['action'], 'VERIFY')
        self.assertRegex(first['incident_id'], '^[a-f0-9]{64}$')
        self.assertEqual({n['incident_id'] for n in notices}, {first['incident_id']})
        self.assertIn('LOGIN NEURO', first['instructions'])
        self.assertIn('SELESAI LOGIN', first['instructions'])
        self.worker = load_worker()
        for state in ('CHALLENGE_REQUIRED', 'LOGIN_IN_PROGRESS', 'UNAVAILABLE', 'BUSY', 'CHALLENGE_REQUIRED'):
            self.state = research(state, 7)
            value = self.notice()
            self.assertEqual(value['incident_id'], first['incident_id'])
            self.assertFalse(value['notify'])
        self.assertFalse((self.directory/'ledger.sqlite3').exists())

    def test_only_newer_connected_rearms_next_challenge(self):
        first = self.notice()
        self.assertTrue(first['notify'])
        self.state = research(age=6)
        self.assertFalse(self.notice()['notify'])
        for age in (7, 6, -300, 220):
            self.state = research('CONNECTED', age)
            self.assertFalse(self.notice()['notify'])
        self.state = research('CONNECTED', 4)
        self.assertIsNone(self.notice())
        self.worker = load_worker()
        for age in (4, 10):
            self.state = research(age=age)
            self.assertIsNone(self.notice())
        self.state = research(age=2)
        next_notice = self.notice()
        self.assertTrue(next_notice['notify'])
        self.assertNotEqual(first['incident_id'], next_notice['incident_id'])

    def test_outage_or_untrusted_status_never_issues_a_challenge(self):
        for state in (None, research(age=90), research(age=-1), research('UNAVAILABLE'),
                      research('LOGIN_IN_PROGRESS'), research('LOGIN_REQUIRED'), research('BUSY'),
                      dict(research(), provider='NEUROAPI'), dict(research(), profile_persistent=False),
                      dict(research(), checked_at=None), dict(research(), checked_at='invalid')):
            self.state = state
            self.assertIsNone(self.notice())
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_uncertain_claim_history_never_reissues_or_breaks_account(self):
        self.assertTrue(self.notice()['notify'])
        path = self.directory/'neurobro-owner-notice.json'
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.write_bytes(b'invalid')
        self.assertIsNone(self.notice())
        self.assertEqual(path.read_bytes(), b'invalid')

    def test_actor_busy_keeps_409_transport_and_ambiguous_grants_get_no_retry(self):
        browser = SimpleNamespace(BASE='http://private.invalid', helper_token=lambda: 'x'*40)
        cases = [(409, b'{"error":"BROWSER_BUSY"}', 409),
                 (409, b'{"error":"BROWSER_BUSY","extra":true}', 503),
                 (409, b'{"error":"BROWSER_BUSY","error":"BROWSER_BUSY"}', 503),
                 (503, b'{"error":"BROWSER_BUSY"}', 503),
                 (409, b'x'*17000, 503),
                 (401, b'{}', 503), (None, None, 503)]
        for status, body, expected in cases:
            with self.subTest(status=status, body_size=len(body or b'')), \
                    patch.dict(sys.modules, {'worker.neurobrowser': browser}), \
                    patch('urllib.request.build_opener') as opener:
                call = opener.return_value.open
                call.side_effect = (TimeoutError() if status is None else
                    HTTPError(browser.BASE, status, 'details', {}, io.BytesIO(body)))
                code, payload = self.request(post=b'{}')
                self.assertEqual(code, expected)
                self.assertEqual(payload, {'error': 'NEUROBRO_LOGIN_BUSY' if expected==409
                                           else 'NEUROBRO_LOGIN_UNAVAILABLE'})
                call.assert_called_once()
                request = call.call_args.args[0]
                self.assertEqual(request.full_url, browser.BASE+'/v1/login/grant')
                self.assertEqual(request.data, b'{}')
                self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_only_office_status_opts_into_visible_profile_preflight(self):
        handler = self.worker.handler(SimpleNamespace(), 'R'*32, 'C'*32, ORIGIN)
        endpoint = handler.__new__(handler)
        endpoint.headers = {'Origin': ORIGIN}
        endpoint.send_response = Mock()
        endpoint.end_headers = Mock()
        for path in ('/office/status', '/neurobro/login/start', '/robot/settings'):
            headers = {}
            endpoint.send_header = headers.__setitem__
            endpoint.path = path
            endpoint.do_OPTIONS()
            self.assertEqual(headers['Access-Control-Allow-Origin'], ORIGIN)
            self.assertEqual('Accept' in headers['Access-Control-Allow-Headers'], path=='/office/status')

    def test_original_validation_and_access_controls_preserved(self):
        with patch.object(self.worker, 'login_grant', return_value={'valid': True}) as grant:
            self.assertEqual(self.request(token='R', post=b'{}')[0], 403)
            self.assertEqual(self.request(origin=None, post=b'{}')[0], 403)
            self.assertEqual(self.request(post=b'{"bad":1}')[0], 400)
            grant.assert_not_called()
            self.assertEqual(self.request(post=b'{}'), (200, {'valid': True}))
            grant.assert_called_once_with(transport=self.worker.login_transport)


if __name__ == '__main__':
    unittest.main()
