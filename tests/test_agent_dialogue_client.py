import copy
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agent import dialogue_client as c
from agent import dialogue_service as d
from agent.llm import OpenAIDialogue
from agent.memory import Memory
from agent.native_analysis_receipt import digest, persist_review, prefix
from agent import native_chart_followup as followup
from agent.native_market_context import convert_native_market_context
from tests.test_agent_closed_candles_200 import native_context_200


def request(index=0):
    text='BTCUSDT'
    return {'schema_version':1,'request_id':hashlib.sha256(str(index).encode()).hexdigest(),
        'conversation_id':'native-cycle:uds','phase':'SCREENING','reply':text,
        'reply_sha256':hashlib.sha256(text.encode()).hexdigest(),'market_context':None,
        'gate':{'robot_on':True,'native_dispatch_verified':True},'deadline_epoch':time.time()+80}


def top50_review_request(reply='BTCUSDT. Perlu kejelasan kondisi chart sebelum keputusan.'):
    now = time.time()
    prompt = (Path(__file__).resolve().parents[1] / 'worker/top50_analysis_prompt.txt').read_text().strip()
    payload = {'operation': '2026-12-10:robot-v9:0:analysis-v9:BTCUSDT', 'request_sha256': 'a' * 64,
               'context': native_context_200(now), 'prompt': prompt.replace('[COIN]', 'BTCUSDT')}
    turns = [{'role': 'user', 'id': 'user-a', 'text': 'Analisa BTCUSDT.', 'attachments': ['chart.png']},
             {'role': 'assistant', 'id': 'assistant-a', 'text': reply, 'complete': True}]
    value = dict(request(), phase='ANALYSIS', analysis_snapshot=True, reply=reply,
                 reply_sha256=hashlib.sha256(reply.encode()).hexdigest(),
                 conversation_id='neurobro:2026-12-10:0123456789abcdef0123456789abcdef',
                 conversation_context={'native_operation': payload['operation'],
                                       'native_request_sha256': payload['request_sha256'], 'turns': turns},
                 market_context=convert_native_market_context(payload['context'], now=now))
    value['request_id'] = digest(dict(operation=payload['operation'], request_sha256=payload['request_sha256'],
        reply_sha256=value['reply_sha256'], phase=value['phase'], transcript_sha256=digest(turns)))
    return payload, value, turns


class DialogueClientTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='harun-dialogue-')
        self.base=Path(self.temp.name)
        self.socket=self.base/'dialogue.sock'
        self.token=self.base/'token';self.token.write_text('unit-dialogue-token-'+'x'*40);self.token.chmod(0o600)
        self.key=self.base/'model.key';self.key.write_text('unit-model-key-012345678901234567890');self.key.chmod(0o600)
        self.memory=Memory(self.base/'agent.sqlite3')
        self.calls=[]
        def transport(payload):
            self.calls.append(payload)
            return {'status':'completed','output':[{'type':'message','content':[{'type':'output_text',
                'text':json.dumps({'action':'SCREENING','symbols':['BTCUSDT'],'question':''})}]}]}
        model=OpenAIDialogue(self.key,self.memory,transport=transport)
        self.engine=d.DialogueEngine(self.memory,self.key,model=model)
        # Production CLI fixes UIDs 10002/10001. These local-only constructors
        # let the actual Linux UDS protocol run under the workspace account.
        self.server=d.DialogueServer(self.socket,self.engine,self.token,
            server_uid=os.geteuid(),caller_uid=os.getegid()).start()
        self.client=c.DialogueClient(self.socket,self.token,
            caller_uid=os.geteuid(),server_uid=os.geteuid())

    def tearDown(self):
        self.server.close()
        self.memory.close()
        self.temp.cleanup()

    def raw(self,wire):
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as connection:
            connection.settimeout(3);connection.connect(str(self.socket));connection.sendall(wire)
            parts=[]
            while True:
                try:raw=connection.recv(4096)
                except ConnectionResetError:
                    if parts:break
                    raise
                if not raw:break
                parts.append(raw)
            raw=b''.join(parts)
        header,body=raw.split(b'\r\n\r\n',1)
        return header,json.loads(body)

    def test_actual_linux_uds_http_roundtrip_and_idempotent_replay(self):
        value=request()
        first=self.client.request(value)
        self.assertEqual(first['decision']['symbols'],['BTCUSDT'])
        self.assertEqual(self.client.request(value),first)
        self.assertEqual(len(self.calls),1)
        self.assertFalse(first['trading_authority'])
        self.assertEqual(stat.S_IMODE(self.socket.lstat().st_mode),0o660)

    def seed_native_analysis_review(self):
        payload, value, turns = top50_review_request()
        research = self.base / 'profile' / 'research'
        research.mkdir(mode=0o700, parents=True)
        room = SimpleNamespace(store=SimpleNamespace(root=research), _connection=object(),
                               _payload=payload, conversation_id=value['conversation_id'])
        delegated = SimpleNamespace(daily_room=room, client=self.client, ask=lambda: None, fresh_charts=SimpleNamespace())
        with patch.object(followup, 'importlib', SimpleNamespace(import_module=lambda name: None)), \
                patch.object(followup, 'ActorCharts'), \
                patch('agent.native_browser_hook.install_native_bridge', return_value=delegated):
            self.assertIs(followup.install_actor_bridge(object(), actor=object(), archive_root=research,
                                                       expected_playwright_version='1.55.0'), delegated)

        def clarify(model_request):
            self.calls.append(model_request)
            return {'status': 'completed', 'output': [{'type': 'message', 'content': [{'type': 'output_text',
                'text': json.dumps({'action': 'CLARIFY', 'symbols': [],
                                    'question': 'Apakah bahan chart dapat dibaca?'})}]}]}

        self.engine.model.transport = clarify
        result = self.client.request(value)
        persist_review(research, payload, value, result, turns, context=payload['context'], observed_at=time.time())
        return research, payload, value, result

    def test_exact_native_analysis_review_bypasses_unavailable_mini_memo(self):
        research, payload, value, result = self.seed_native_analysis_review()
        self.memory.db.execute("UPDATE operations SET state='UNKNOWN', result=NULL WHERE operation_id=?",
                               ('delegated-model:' + value['request_id'],))
        plain = c.DialogueClient(self.socket, self.token, caller_uid=os.geteuid(), server_uid=os.geteuid())
        fresh = dict(value, deadline_epoch=time.time() + 60)
        with self.assertRaisesRegex(d.DialogueError, 'OPERATION_UNKNOWN'):
            plain.request(fresh)
        filename = research / (prefix(payload) + value['request_id'] + '.json')
        before = filename.read_bytes()
        with patch.object(c.socket, 'socket') as connection:
            self.assertEqual(self.client.request(fresh), result)
            connection.assert_not_called()
        self.assertEqual(filename.read_bytes(), before)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(result['trading_authority'])

    def test_native_review_different_answer_uses_transport_but_same_id_mismatch_fails_closed(self):
        _, _, value, _ = self.seed_native_analysis_review()
        changed = copy.deepcopy(value)
        changed['market_context']['mark_price'] = '65001.125'
        with patch.object(c.socket, 'socket') as connection:
            with self.assertRaisesRegex(d.DialogueError, 'OPERATION_UNKNOWN'):
                self.client.request(changed)
            connection.assert_not_called()
        _, fresh, _ = top50_review_request('BTCUSDT. Ulangi konteks chart yang terbaru.')
        fresh['market_context'] = value['market_context']
        self.assertNotEqual(fresh['request_id'], value['request_id'])
        result = self.client.request(fresh)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(result['request_id'], fresh['request_id'])

    def test_native_review_reuses_fresh_followup_with_same_author_text_and_distinct_transcript(self):
        research, payload, value, _ = self.seed_native_analysis_review()
        followup_request = copy.deepcopy(value)
        turns = followup_request['conversation_context']['turns']
        turns.extend([{'role': 'user', 'id': 'user-b', 'text': 'Apakah bahan chart dapat dibaca?'},
                      {'role': 'assistant', 'id': 'assistant-b', 'text': value['reply'], 'complete': True}])
        now = time.time()
        followup_context = native_context_200(now)
        followup_context['mark_price']['price'] = '65001.125'
        followup_request['market_context'] = convert_native_market_context(followup_context, now=now)
        followup_request['request_id'] = digest(dict(operation=payload['operation'], request_sha256=payload['request_sha256'],
            reply_sha256=value['reply_sha256'], phase=value['phase'], transcript_sha256=digest(turns)))
        self.assertNotEqual(followup_request['request_id'], value['request_id'])
        actual = self.client.request(followup_request)
        persist_review(research, payload, followup_request, actual, turns, context=followup_context, observed_at=time.time())
        with patch.object(c.socket, 'socket') as connection:
            self.assertEqual(self.client.request(dict(followup_request, deadline_epoch=time.time() + 60)), actual)
            connection.assert_not_called()
        self.assertEqual(len(self.calls), 2)

    def test_native_review_requires_caller_and_immutable_positive_result(self):
        research, payload, value, _ = self.seed_native_analysis_review()
        filename = research / (prefix(payload) + value['request_id'] + '.json')
        before = json.loads(filename.read_bytes())
        with patch.object(c.socket, 'socket') as connection:
            with patch.object(c.os, 'geteuid', return_value=os.geteuid() + 1):
                with self.assertRaisesRegex(d.DialogueError, 'AUTHENTICATION_FAILED'):
                    self.client.request(value)
            bad = copy.deepcopy(before)
            bad['response']['trading_authority'] = True
            filename.write_text(d.canonical(bad))
            with self.assertRaisesRegex(d.DialogueError, 'MODEL_RESULT_INVALID'):
                self.client.request(value)
            bad = copy.deepcopy(before)
            bad['request']['conversation_context']['turns'][0]['attachments'] = []
            filename.write_text(d.canonical(bad))
            with self.assertRaisesRegex(d.DialogueError, 'OPERATION_UNKNOWN'):
                self.client.request(value)
            connection.assert_not_called()
        self.assertEqual(len(self.calls), 1)

    def test_analysis_compose_avoids_paid_work_across_15m_and_hourly_cutoffs(self):
        from agent.native_market_context import convert_native_market_context
        from tests.test_agent_closed_candles_200 import native_context_200

        hour = 1793864323 // 3600 * 3600
        for now in (hour + 880.0, hour + 3580.0):
            with self.subTest(now=now), patch.object(c.time, 'time', return_value=now):
                value = dict(request(), phase='COMPOSE_ANALYSIS',
                    market_context=convert_native_market_context(native_context_200(now), now=now))
                with patch.object(c.socket,'socket') as connection:
                    with self.assertRaisesRegex(d.DialogueError,'CANDLE_ROLLOVER_IMMINENT'):
                        self.client.compose(value)
                    connection.assert_not_called()
                self.assertEqual(self.calls, [])

    def test_readonly_lookup_missing_then_normal_model_request_and_done_lookup_over_same_uds(self):
        value = request()
        before = list(self.memory.db.iterdump())
        self.assertIs(self.client.supports_screening_receipt_lookup, True)
        self.assertIsNone(self.client.completed_screening(value))
        self.assertEqual(list(self.memory.db.iterdump()), before)
        self.assertEqual(self.calls, [])
        result = self.client.request(value)
        original = tuple(self.memory.db.execute('SELECT * FROM operations').fetchone())
        fresh = dict(value, deadline_epoch=time.time() + 85)
        self.key.unlink()
        self.engine.configuration_check = lambda: False
        receipt = self.client.completed_screening(fresh)
        self.assertEqual(receipt['result'], result)
        self.assertEqual(receipt['operation']['request_hash'], original[2])
        self.assertEqual(receipt['operation']['result'], original[4])
        self.assertEqual(tuple(self.memory.db.execute('SELECT * FROM operations').fetchone()), original)
        self.assertEqual(len(self.calls), 1)

    def test_lookup_rejects_unresolved_or_wrong_identity_without_any_model_dispatch(self):
        for index, state in enumerate(('STARTED', 'UNKNOWN')):
            value = request(index=index)
            self.memory.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
                ('delegated-model:' + value['request_id'], 'DELEGATED_MODEL_DIALOGUE',
                 'a' * 64, state, None, time.time() - 3600))
            before = list(self.memory.db.iterdump())
            with self.subTest(state=state), self.assertRaisesRegex(d.DialogueError, 'OPERATION_UNKNOWN'):
                self.client.completed_screening(value)
            self.assertEqual(list(self.memory.db.iterdump()), before)
        self.assertEqual(self.calls, [])

    def test_lookup_retains_existing_peer_and_bearer_authentication(self):
        other = self.base / 'wrong-lookup-token'
        other.write_text('wrong-dialogue-token-' + 'y' * 40); other.chmod(0o600)
        client = c.DialogueClient(self.socket, other, caller_uid=os.geteuid(), server_uid=os.geteuid())
        with self.assertRaisesRegex(d.DialogueError, 'AUTHENTICATION_FAILED'):
            client.completed_screening(request())
        with patch.object(c, 'peer_uid', return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(d.DialogueError, 'PEER_REFUSED'):
                self.client.completed_screening(request())
        self.assertEqual(self.calls, [])

    def test_lookup_client_rejects_open_or_mismatched_response_envelopes(self):
        value = request()
        response = self.engine.process({'kind': d.SCREENING_RECEIPT_LOOKUP, 'request': value})
        for change in (lambda v: v.update(extra=True),
                       lambda v: v.update(conversation_id='foreign:room'),
                       lambda v: v.update(state='STARTED'),
                       lambda v: v.update(receipt={'forged': True})):
            changed = json.loads(json.dumps(response)); change(changed)
            with patch.object(self.engine, 'completed_screening', return_value=changed):
                with self.assertRaisesRegex(d.DialogueError, 'MODEL_RESULT_INVALID'):
                    self.client.completed_screening(value)
        self.assertEqual(self.calls, [])

    def test_actual_linux_uds_delivers_full_400_candles_above_old_body_limit(self):
        from tests.test_agent_dialogue_service import request as market_request
        from agent.native_market_context import candle_digest
        value = market_request(phase='ANALYSIS', reply='BTCUSDT HOLD')
        context = value['market_context']
        for rows in context['candles'].values():
            for row in rows:
                row['volume'] = '12345678901234567890123456789012.123456789012345678901234'
        context['provenance']['candles_sha256'] = candle_digest(context['candles'])
        self.assertGreater(len(d.canonical(value).encode()), 65536)
        def transport(payload):
            self.calls.append(payload)
            return {'status':'completed','output':[{'type':'message','content':[{'type':'output_text',
                'text':json.dumps({'action':'HOLD','symbols':['BTCUSDT'],'question':''})}]}]}
        self.engine.model.transport = transport
        result = self.client.request(value)
        self.assertEqual(result['decision']['action'], 'HOLD')
        transmitted = json.loads(self.calls[0]['input'][-1]['content'].rsplit('\n',1)[1])
        self.assertEqual(transmitted['candles'], context['candles'])
        self.assertEqual(sum(map(len, transmitted['candles'].values())), 400)
        self.assertEqual(self.client.request(value), result)
        self.assertEqual(len(self.calls), 1)

    def test_actual_uds_wrong_bearer_is_rejected_with_zero_model_calls(self):
        other=self.base/'wrong';other.write_text('wrong-dialogue-token-'+'y'*40);other.chmod(0o600)
        client=c.DialogueClient(self.socket,other,caller_uid=os.geteuid(),server_uid=os.geteuid())
        with self.assertRaisesRegex(d.DialogueError,'AUTHENTICATION_FAILED'):client.request(request())
        self.assertEqual(self.calls,[])

    def test_server_kernel_peer_uid_check_rejects_before_body_and_token(self):
        with patch.object(d,'peer_uid',return_value=os.geteuid()+1):
            header,value=self.raw(b'POST /v1/dialogue HTTP/1.1\r\n\r\n')
        self.assertIn(b'403',header)
        self.assertEqual(value['error'],'DIALOGUE_PEER_REFUSED')
        self.assertEqual(self.calls,[])

    def test_client_verifies_server_kernel_uid_without_exposing_transport_errors(self):
        with patch.object(c,'peer_uid',return_value=os.geteuid()+1):
            with self.assertRaisesRegex(d.DialogueError,'PEER_REFUSED'):self.client.request(request())
        self.assertEqual(self.calls,[])

    def test_off_and_expired_native_requests_do_not_reach_service_model(self):
        value=request();value['gate']['robot_on']=False
        with self.assertRaisesRegex(d.DialogueError,'ROBOT_OFF'):self.client.request(value)
        value=request();value['deadline_epoch']=time.time()-1
        with self.assertRaisesRegex(d.DialogueError,'DEADLINE_EXPIRED'):self.client.request(value)
        self.assertEqual(self.calls,[])

    def test_closed_http_protocol_rejects_oversize_duplicate_headers_and_foreign_path(self):
        token=self.token.read_text()
        head=('POST /v1/dialogue HTTP/1.1\r\nContent-Type: application/json\r\n'
            'Authorization: Bearer '+token+'\r\n')
        cases=[(head+'Content-Length: '+str(d.MAX_BODY+1)+'\r\n\r\n').encode(),
            (head+'Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}').encode(),
            b'POST /orders HTTP/1.1\r\nContent-Length: 2\r\n\r\n{}',
            (head+'Transfer-Encoding: chunked\r\nContent-Length: 2\r\n\r\n{}').encode()]
        for wire in cases:
            with self.subTest(wire=wire[:30]):
                _,value=self.raw(wire)
                self.assertFalse(value['ok'])
                self.assertIn(value['error'],d.PUBLIC_ERRORS)
        self.assertEqual(self.calls,[])

    def test_key_missing_over_actual_uds_is_classified_without_secret_or_model_contact(self):
        self.key.unlink()
        with self.assertRaisesRegex(d.DialogueError,'MODEL_KEY_MISSING'):self.client.request(request())
        self.assertEqual(self.calls,[])

    def test_socket_symlink_foreign_owner_and_missing_token_fail_without_raw_paths(self):
        for mutation in ('missing-token','symlink'):
            with self.subTest(mutation=mutation):
                if mutation=='missing-token':
                    client=c.DialogueClient(self.socket,self.base/'PRIVATE_PATH_CANARY',
                        caller_uid=os.geteuid(),server_uid=os.geteuid())
                else:
                    path=self.base/'link';path.symlink_to(self.socket)
                    client=c.DialogueClient(path,self.token,caller_uid=os.geteuid(),server_uid=os.geteuid())
                with self.assertRaises(d.DialogueError) as caught:client.request(request())
                self.assertNotIn('PRIVATE_PATH_CANARY',str(caught.exception))
        self.assertEqual(self.calls,[])

    def test_second_live_service_cannot_replace_existing_socket_or_break_first(self):
        before=self.socket.lstat().st_ino
        with self.assertRaises((d.DialogueError,BlockingIOError)):
            d.DialogueServer(self.socket,self.engine,self.token,
                server_uid=os.geteuid(),caller_uid=os.getegid())
        self.assertEqual(self.socket.lstat().st_ino,before)
        self.assertTrue(self.client.request(request())['ok'])

    def test_owned_dead_socket_can_resume_after_crash_without_manual_removal(self):
        self.server.close()
        dead=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        dead.bind(str(self.socket));self.socket.chmod(0o660);dead.close()
        self.engine=d.DialogueEngine(self.memory,self.key,model=self.engine.model)
        self.server=d.DialogueServer(self.socket,self.engine,self.token,
            server_uid=os.geteuid(),caller_uid=os.getegid()).start()
        self.assertTrue(self.client.request(request())['ok'])

    def test_health_stops_claiming_ready_when_token_socket_or_lock_becomes_unusable(self):
        health=object.__new__(d.DialogueHealth)
        health.dialogue=self.server;health.generation='a'*32
        self.assertTrue(health.observe()['dialogue_ready'])
        self.token.chmod(0o644)
        self.assertFalse(health.observe()['dialogue_ready'])
        self.token.chmod(0o600)
        self.assertTrue(health.observe()['dialogue_ready'])
        self.socket.chmod(0o600)
        self.assertFalse(health.observe()['dialogue_ready'])
        self.socket.chmod(0o660)
        self.server.lock_path.chmod(0o644)
        self.assertFalse(health.observe()['dialogue_ready'])
        self.server.lock_path.chmod(0o600)
        self.token.unlink()
        self.assertFalse(health.observe()['dialogue_ready'])

    def test_real_sigterm_during_stalled_local_transport_exits_bounded_and_preserves_ambiguous_receipt(self):
        from agent.models import AmbiguousOperation
        import threading
        import signal
        directory=self.base/'inflight';directory.mkdir(mode=0o700)
        data=directory/'data';data.mkdir(mode=0o700)
        token=directory/'token';token.write_text('unit-inflight-token-'+'x'*40);token.chmod(0o600)
        key=directory/'key';key.write_text('unit-model-key-012345678901234567890');key.chmod(0o600)
        source='''import os,signal,sys,threading,time
from pathlib import Path
from agent.dialogue_service import DialogueEngine,DialogueServer
from agent.llm import OpenAIDialogue
from agent.memory import Memory
base=Path(sys.argv[1]);memory=Memory(base/'data/agent.sqlite3')
def stalled(payload):
    (base/'dispatch').write_text('started')
    time.sleep(120)
model=OpenAIDialogue(base/'key',memory,transport=stalled)
engine=DialogueEngine(memory,base/'key',model=model)
server=DialogueServer(base/'inflight.sock',engine,base/'token',server_uid=os.geteuid(),caller_uid=os.getegid()).start()
stop=threading.Event()
signal.signal(signal.SIGTERM,lambda *_:stop.set())
(base/'ready').write_text('ready')
stop.wait()
server.close();memory.close()
'''
        child=subprocess.Popen([sys.executable,'-c',source,str(directory)],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        failure=[]
        value=request(999)
        def invoke():
            try:
                c.DialogueClient(directory/'inflight.sock',token,
                    caller_uid=os.geteuid(),server_uid=os.geteuid()).request(value)
            except d.DialogueError as error:failure.append(str(error))
        caller=None
        try:
            limit=time.monotonic()+5
            while not (directory/'ready').exists():
                self.assertIsNone(child.poll());self.assertLess(time.monotonic(),limit);time.sleep(0.02)
            caller=threading.Thread(target=invoke,daemon=True);caller.start()
            while not (directory/'dispatch').exists():
                self.assertIsNone(child.poll());self.assertLess(time.monotonic(),limit);time.sleep(0.02)
            start=time.monotonic();child.send_signal(signal.SIGTERM)
            self.assertEqual(child.wait(timeout=5),0)
            self.assertLess(time.monotonic()-start,4)
            caller.join(timeout=3)
            self.assertTrue(failure)
            receipt=Memory(data/'agent.sqlite3')
            try:
                self.assertEqual(receipt.counts()['operations'],{'STARTED':1})
                with self.assertRaises(AmbiguousOperation):
                    receipt.operation('delegated-model:'+value['request_id'],
                        'DELEGATED_MODEL_DIALOGUE',value,lambda:self.fail('must not replay'))
            finally:receipt.close()
        finally:
            if child.poll() is None:child.kill();child.wait(timeout=5)
            if caller is not None:caller.join(timeout=3)


if __name__=='__main__':unittest.main()
