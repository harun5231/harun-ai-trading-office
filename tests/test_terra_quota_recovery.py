"""Offline Terra recovery through the deployed service, SQLite and HTTP accounting."""
import hashlib
import json
import math
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent.llm import OpenAIDialogue
from agent.memory import Memory, canonical
from tests.test_agent_dialogue_service import request
from tests.test_mini_dialogue_profile import retained_module
from tests.test_mini_http_cooldown import CompletedBody
from tests.test_mini_http_rejection import ErrorBody


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def analysis():
    reply = ('BTCUSDT HOLD. Tunggu konfirmasi penutupan candle 15M.\n'
             '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}')
    value = request(phase='ANALYSIS', reply=reply)
    turns = [dict(role='user', text='Analisis BTCUSDT berdasarkan chart dan CSV.',
                  attachments=['1h.png', '15m.png', '1h.csv', '15m.csv']),
             dict(role='assistant', text=reply, complete=True)]
    operation = '2026-12-14:robot-v9:3:analysis-v9:BTCUSDT'
    identity = dict(operation=operation, request_sha256='b' * 64, phase='ANALYSIS',
                    reply_sha256=value['reply_sha256'], transcript_sha256=digest(turns))
    value.update(analysis_snapshot=True, request_id=digest(identity),
                 conversation_context=dict(native_operation=operation,
                                           native_request_sha256='b' * 64, turns=turns))
    return value


class TerraQuotaRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = retained_module()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'agent.sqlite3'
        self.key = self.path.with_name('key')
        self.key.write_text('unit-model-key-value-01234567890123456789')
        self.key.chmod(0o600)
        self.wall, self.mono = 1797219124.0, 5000.0
        self.http = Mock(side_effect=self.reject)
        for mock in (patch('agent.llm.time.time', side_effect=lambda: self.wall),
                     patch('agent.llm.time.monotonic', side_effect=lambda: self.mono),
                     patch('agent.llm.urllib.request.build_opener', return_value=SimpleNamespace(open=self.http))):
            mock.start()
            self.addCleanup(mock.stop)
        self.restart()
        self.addCleanup(lambda: self.memory.close())
        self.value = analysis()
        self.answer = dict(action='HOLD', symbols=['BTCUSDT'], question='')

    def restart(self):
        if hasattr(self, 'memory'):
            self.memory.close()
        self.memory = Memory(self.path)
        model = OpenAIDialogue(self.key, self.memory, daily_input_tokens=math.inf)
        self.engine = self.service.DialogueEngine(self.memory, self.key, model=model, clock=lambda: self.wall)

    @property
    def root(self):
        return 'delegated-model:' + self.value['request_id']

    def compose(self):
        self.value = request(phase='ANALYSIS', reply='Analisis BTCUSDT berdasarkan chart Futures terlampir.')
        self.value['phase'] = 'COMPOSE_ANALYSIS'
        self.answer = dict(action='PROMPT', symbols=[],
                           question='Mohon analisis struktur BTCUSDT berdasarkan chart Futures terlampir.')

    def reject(self, *_args, status=429, code='insufficient_quota', **_kwargs):
        raw = json.dumps({'error': {'type': code, 'code': code}}).encode()
        raise urllib.error.HTTPError('https://offline.invalid', status, 'rejected',
                                     {'x-request-id': 'req_test_' + str(self.http.call_count)}, ErrorBody(raw))

    def success(self, *_args, **_kwargs):
        body = dict(status='completed', model='gpt-6.1-terra', id='resp_offline_recovered',
                    output=[dict(type='message', content=[dict(type='output_text', text=json.dumps(self.answer))])])
        return CompletedBody(json.dumps(body).encode())

    def process(self, seconds=0):
        self.wall += seconds
        self.mono += seconds
        return self.engine.process(dict(self.value, deadline_epoch=self.wall + 80))

    def blocked(self, seconds=0):
        with self.assertRaises(self.service.DialogueError):
            self.process(seconds)

    def row(self, operation):
        return self.memory.db.execute(
            'SELECT request_hash,state,result,updated_at FROM operations WHERE operation_id=?', (operation,)
        ).fetchone()

    def first_rejection(self):
        with self.assertRaisesRegex(self.service.DialogueError, 'DIALOGUE_MODEL_NOT_SENT'):
            self.process()
        self.assertEqual(self.http.call_count, 1)
        row = self.row(self.root)
        self.assertEqual(row[:2], (digest(self.service.dialogue_operation_memo(self.value)), 'DONE'))
        self.assertEqual(json.loads(row[2]), {'_agent_not_sent': 'MODEL_INSUFFICIENT_QUOTA'})
        return row

    def child(self, parent):
        link = self.memory.get('dialogue-quota-retry-v1:' + parent)
        self.assertIsNotNone(link)
        self.assertEqual((link['kind'], link['root'], link['parent'], link['phase'], link['request_hash']),
                         ('TERRA_QUOTA_RETRY_V1', self.root, parent, self.value['phase'], self.row(self.root)[0]))
        dispatch, result = self.memory.get(link['dispatch_key']), self.memory.get(link['result_key'])
        for record in (dispatch, result):
            self.assertEqual(record['operation_id'], parent)
            self.assertEqual(record['model'], 'gpt-6.1-terra')
            self.assertEqual(record['phase'], self.value['phase'])
        self.assertEqual((result['dispatch_key'], result['http_status']), (link['dispatch_key'], 429))
        child = 'delegated-model:' + digest(link)
        self.assertEqual(self.row(child)[0], self.row(parent)[0])
        return child

    def recovered_once(self, original):
        self.http.side_effect = self.success
        self.restart()
        self.blocked(299)
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(self.memory.db.execute('SELECT requests FROM budgets').fetchone()[0], 1)
        self.assertEqual(self.memory.db.execute('SELECT COUNT(*) FROM operations').fetchone()[0], 1)
        result = self.process(1)
        self.assertEqual(result['request_id'], self.value['request_id'])
        self.assertEqual(result['decision'], self.answer)
        self.assertFalse(result['trading_authority'])
        self.assertFalse(result['needs_followup'])
        child = self.child(self.root)
        self.assertEqual(json.loads(self.row(child)[2]), result)
        self.assertEqual(self.http.call_args_list[0].args[0].data, self.http.call_args_list[1].args[0].data)
        self.assertEqual(self.process(1), result)
        self.restart()
        self.assertEqual(self.process(1), result)
        self.assertEqual(self.row(self.root), original)
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual(self.memory.db.execute('SELECT COUNT(*) FROM messages').fetchone()[0], 2)

    def test_exact_snapshot_resumes_final_hold_once_across_restart(self):
        self.recovered_once(self.first_rejection())

    def test_compose_recovers_without_replacing_the_original_archive(self):
        self.compose()
        negative = self.first_rejection()
        key = 'dialogue-compose-request-v1:' + self.root
        archive = self.memory.get(key)
        self.assertEqual(archive['original_request'], self.value)
        self.recovered_once(negative)
        self.assertEqual(self.memory.get(key), archive)

    def test_each_further_rejection_requires_another_cooldown_and_child(self):
        self.first_rejection()
        self.blocked(300)
        child = self.child(self.root)
        self.blocked(299)
        self.assertEqual(self.http.call_count, 2)
        self.http.side_effect = self.success
        self.assertEqual(self.process(1)['decision'], self.answer)
        self.assertNotEqual(self.child(child), child)
        self.assertEqual(self.http.call_count, 3)

    def test_initial_request_during_shared_cooldown_is_not_cached_as_a_rejection(self):
        self.first_rejection()
        self.compose()
        self.value['request_id'] = digest('new-compose')
        self.http.side_effect = self.success
        self.blocked(299)
        self.assertIsNone(self.row(self.root))
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(self.process(1)['decision'], self.answer)
        self.assertEqual(self.http.call_count, 2)

    def test_provider_rate_limit_uses_its_existing_shorter_delay(self):
        self.http.side_effect = lambda *a, **kw: self.reject(*a, code='rate_limit_exceeded', **kw)
        self.blocked()
        self.assertEqual(json.loads(self.row(self.root)[2]), {'_agent_not_sent': 'MODEL_RATE_LIMITED'})
        self.http.side_effect = self.success
        self.blocked(59)
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(self.process(1)['decision'], self.answer)
        self.assertEqual(self.http.call_count, 2)

    def test_unknown_child_cannot_authorize_another_attempt(self):
        self.first_rejection()
        self.http.side_effect = TimeoutError()
        self.blocked(300)
        self.assertEqual(self.row(self.child(self.root))[1], 'UNKNOWN')
        self.restart()
        self.http.side_effect = self.success
        self.blocked(300)
        self.assertEqual(self.http.call_count, 2)

    def test_other_provider_rejection_stays_terminal(self):
        self.http.side_effect = lambda *a, **kw: self.reject(*a, status=401, code='invalid_api_key', **kw)
        self.blocked()
        self.http.side_effect = self.success
        self.blocked(300)
        self.assertEqual(self.http.call_count, 1)
        self.assertIsNone(self.memory.get('dialogue-quota-retry-v1:' + self.root))

    def test_tampered_provider_record_does_not_authorize_retry(self):
        self.first_rejection()
        key, = self.memory.db.execute("SELECT key FROM metadata WHERE key GLOB 'dialogue-model-api-result:*'").fetchone()
        self.memory.put(key, dict(self.memory.get(key), operation_id='delegated-model:' + 'a' * 64))
        self.http.side_effect = self.success
        self.blocked(300)
        self.assertEqual(self.http.call_count, 1)

    def test_conflicting_accepted_response_cannot_be_retried(self):
        self.first_rejection()
        key, = self.memory.db.execute("SELECT key FROM metadata WHERE key GLOB 'dialogue-model-api-result:*'").fetchone()
        record = dict(self.memory.get(key), http_status=200, provider_response_id='resp_already_received')
        self.memory.put('dialogue-model-api-result:' + digest(record), record)
        self.http.side_effect = self.success
        self.blocked(300)
        self.assertEqual(self.http.call_count, 1)

    def test_compose_cannot_reuse_stale_market_data_after_quota_recovers(self):
        self.compose()
        self.first_rejection()
        self.http.side_effect = self.success
        self.blocked(900)
        self.assertEqual(self.http.call_count, 1)
