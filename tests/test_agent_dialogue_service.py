import ast
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import stat
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agent import dialogue_service as d
from agent.llm import OpenAIDialogue
from agent.memory import Memory

# Verbatim rejected question from the retained runtime reply, without account
# data or a claim that its sizing/setup requests were ever accepted or sent.
REJECTED_SCREENING_QUESTION = (
    'Neurobro, tahap: SCREENING. Pilih 2 coin yang menurutmu paling menarik dan punya peluang '
    'rate profit tinggi saat ini di Binance Futures. Untuk tiap coin, berikan: simbol, arah '
    '(LONG/SHORT/HOLD), timeframe yang kamu pakai (mis. 15M/1H), alasan singkat (struktur harga, '
    'momentum, likuiditas, wick, volatilitas), dan level penting dari data Binance jika ada '
    '(ENTRY, SL, TP). Sebagai bahan diskusi saja, sertakan juga rekomendasi ukuran posisi '
    '(quantity atau % dari akun) — ini hanya untuk referensi; eksekusi/quantity final tetap '
    'ditentukan Risk Manager berdasarkan risiko Office termasuk fee dan estimasi slippage. '
    'Jelaskan apakah setup ini ready untuk LIMIT/PENDING atau masih butuh konfirmasi lebih '
    'lanjut. Balas ringkas dan jelas per coin.')


def request(*, phase='SCREENING', reply='BTCUSDT', index=0, conversation='native-cycle:one'):
    from tests.test_agent_native_market_context import native_context
    from agent.native_market_context import convert_native_market_context
    now = time.time()
    context = convert_native_market_context(native_context(now), now=now)
    return {'schema_version':1,'request_id':hashlib.sha256(str(index).encode()).hexdigest(),
        'conversation_id':conversation,'phase':phase,'reply':reply,
        'reply_sha256':hashlib.sha256(reply.encode()).hexdigest(),
        'market_context':None if phase=='SCREENING' else context,
        'gate':{'robot_on':True,'native_dispatch_verified':True},'deadline_epoch':time.time()+80}


class DialogueServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.base=Path(self.temp.name)
        self.memory=Memory(self.base/'agent.sqlite3')
        self.key=self.base/'model.key'
        self.key.write_text('unit-model-key-value-01234567890123456789')
        self.key.chmod(0o600)
        self.calls=[]
        self.output={'action':'SCREENING','symbols':['BTCUSDT'],'question':''}
        self.model=OpenAIDialogue(self.key,self.memory,transport=self.transport,
            daily_requests=math.inf,daily_input_tokens=math.inf,daily_output_tokens=math.inf)
        self.engine=d.DialogueEngine(self.memory,self.key,model=self.model)

    def tearDown(self):
        self.memory.close()
        self.temp.cleanup()

    def transport(self,payload):
        self.calls.append(payload)
        return {'status':'completed','output':[{'type':'message','content':[
            {'type':'output_text','text':json.dumps(self.output)}]}]}

    def compose_screening_request(self):
        from worker.prompts import SCREENING
        value = request(reply=SCREENING, conversation='compose:offline-runtime-recovery')
        value['phase'] = 'COMPOSE_SCREENING'
        return value

    def seed_received_screening_rejection(self):
        fixture=json.loads((Path(__file__).parent/'fixtures/neurobro_inj_screening_rejected_clarify_20261107.json').read_text())
        value=request(reply=fixture['author'],conversation='neurobro:2026-11-07:82506138e0424deb90d9ee583ccb0744')
        value['request_id']=fixture['request_id']
        self.assertEqual(value['reply_sha256'],fixture['author_sha256'])
        parent_id='delegated-model:'+value['request_id'];updated=time.time()-2
        self.memory.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
            (parent_id,'DELEGATED_MODEL_DIALOGUE',fixture['parent_request_sha256'],'UNKNOWN',None,updated))
        messages=[{'role':'user','content':'Fase: SCREENING\nJawaban Neurobro terbaru:\n'+value['reply']}]
        raw=dict(schema_version=1,authority='UNVALIDATED_MODEL_OUTPUT',phase='SCREENING',
            native_reply_sha256=value['reply_sha256'],
            model_input_sha256=hashlib.sha256(json.dumps(messages,ensure_ascii=False).encode()).hexdigest(),
            raw_output_text=json.dumps(fixture['raw_decision'],ensure_ascii=False),raw_decision=fixture['raw_decision'],
            json_decoded=True,model_response_id=fixture['model_response_id'])
        key='dialogue-model-raw:'+hashlib.sha256(d.canonical(raw).encode()).hexdigest()
        raw['observed_at']=updated-.0045548;self.memory.put(key,raw)
        return value,parent_id,key,raw

    def test_actual_received_screening_price_rejection_gets_one_model_child_without_accepting_question(self):
        value,parent_id,key,raw=self.seed_received_screening_rejection()
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_PRICE_PROPOSAL_REFUSED'):
            d.validate_decision(raw['raw_decision'],value)
        parent=tuple(self.memory.db.execute('SELECT * FROM operations WHERE operation_id=?',(parent_id,)).fetchone())
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_OPERATION_UNKNOWN'):
            self.engine.completed_screening(value)
        self.assertEqual(self.calls,[])
        self.output={'action':'SCREENING','symbols':['INJUSDT'],'question':''}
        result=self.engine.process(value)
        child_id='delegated-model-screening-recovery:'+value['request_id']
        lookup=self.engine.completed_screening(value)
        self.assertEqual(lookup['receipt']['operation']['operation_id'],child_id)
        self.assertEqual(result['request_id'],value['request_id'])
        self.assertEqual(result['decision'],self.output)
        self.assertEqual(tuple(self.memory.db.execute('SELECT * FROM operations WHERE operation_id=?',(parent_id,)).fetchone()),parent)
        self.assertEqual(self.memory.get(key),raw);self.assertEqual(len(self.calls),1)
        self.assertIn('question kosong',self.calls[0]['instructions'])
        self.assertIn('fase ANALYSIS',self.calls[0]['instructions'])
        self.assertNotIn(raw['raw_decision']['question'],json.dumps(self.memory.history(value['conversation_id'])))
        checkpoint=self.memory.get('dialogue-screening-interpretation-rejection:'+parent_id)
        self.assertEqual(checkpoint['parent_request_sha256'],parent[2])
        self.assertFalse(checkpoint['rejected_output_accepted'])
        value['deadline_epoch']+=1
        self.assertEqual(self.engine.process(value),result);self.assertEqual(len(self.calls),1)
        self.memory.close();self.memory=Memory(self.base/'agent.sqlite3')
        self.engine=d.DialogueEngine(self.memory,self.key,model=OpenAIDialogue(self.key,self.memory,transport=self.transport))
        self.assertEqual(self.engine.completed_screening(value)['receipt']['operation']['operation_id'],child_id)
        self.assertEqual(self.engine.process(value),result);self.assertEqual(len(self.calls),1)

    def test_received_screening_network_unknown_or_wrong_raw_binding_stays_blocked(self):
        mutations=(lambda raw:raw.update(native_reply_sha256='0'*64),
            lambda raw:raw.update(model_input_sha256='0'*64),lambda raw:raw.update(phase='ANALYSIS'),
            lambda raw:raw.update(model_response_id=None),lambda raw:raw.update(observed_at=time.time()-100),
            lambda raw:raw.update(raw_decision={'action':'CLARIFY','symbols':['INJUSDT'],'question':'Apakah pilihan ini jelas?'}))
        for index,mutation in enumerate(mutations):
            with self.subTest(index=index):
                self.memory.db.execute('DELETE FROM operations');self.memory.db.execute('DELETE FROM metadata')
                value,parent,key,raw=self.seed_received_screening_rejection()
                self.memory.db.execute('DELETE FROM metadata WHERE key=?',(key,))
                mutation(raw)
                identity={k:v for k,v in raw.items()if k!='observed_at'}
                self.memory.put('dialogue-model-raw:'+hashlib.sha256(d.canonical(identity).encode()).hexdigest(),raw)
                with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_OPERATION_UNKNOWN'):self.engine.process(value)
                self.assertEqual(self.calls,[]);self.assertEqual(self.memory.counts()['operations'],{'UNKNOWN':1})
        self.memory.db.execute('DELETE FROM metadata')
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_OPERATION_UNKNOWN'):self.engine.process(value)
        self.assertEqual(self.calls,[])

    def test_received_screening_duplicate_raw_or_changed_metadata_cannot_authorize_child(self):
        value,parent,key,raw=self.seed_received_screening_rejection()
        other=copy.deepcopy(raw);other['model_response_id']+='duplicate'
        identity={k:v for k,v in other.items()if k!='observed_at'}
        self.memory.put('dialogue-model-raw:'+hashlib.sha256(d.canonical(identity).encode()).hexdigest(),other)
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_OPERATION_UNKNOWN'):self.engine.process(value)
        self.memory.db.execute('DELETE FROM metadata');raw['model_response_id']+='changed'
        self.memory.put(key,raw)
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_OPERATION_UNKNOWN'):self.engine.process(value)
        self.assertEqual(self.calls,[])

    def test_received_screening_foreign_or_empty_raw_symbols_never_authorize_interpretation(self):
        for symbols in (['ETHUSDT'],[],['injusdt']):
            with self.subTest(symbols=symbols):
                self.memory.db.execute('DELETE FROM operations');self.memory.db.execute('DELETE FROM metadata')
                value,parent,key,raw=self.seed_received_screening_rejection()
                self.memory.db.execute('DELETE FROM metadata WHERE key=?',(key,))
                raw['raw_decision']['symbols']=symbols
                raw['raw_output_text']=json.dumps(raw['raw_decision'],ensure_ascii=False)
                identity={k:v for k,v in raw.items()if k!='observed_at'}
                self.memory.put('dialogue-model-raw:'+hashlib.sha256(d.canonical(identity).encode()).hexdigest(),raw)
                if symbols==['ETHUSDT']:
                    with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_FOREIGN_SYMBOL'):
                        d.validate_decision(raw['raw_decision'],value)
                with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_OPERATION_UNKNOWN'):self.engine.process(value)
                self.assertEqual(self.calls,[]);self.assertEqual(self.memory.counts()['operations'],{'UNKNOWN':1})

    def test_received_screening_child_unknown_is_never_retried_and_off_makes_no_checkpoint(self):
        value,parent,key,raw=self.seed_received_screening_rejection()
        off=copy.deepcopy(value);off['gate']['robot_on']=False
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_ROBOT_OFF'):self.engine.process(off)
        self.assertIsNone(self.memory.get('dialogue-screening-interpretation-rejection:'+parent))
        child,payload=self.engine._received_screening_child(value,create=True)
        self.memory.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
            (child,'DELEGATED_MODEL_DIALOGUE',hashlib.sha256(d.canonical(payload).encode()).hexdigest(),'UNKNOWN',None,time.time()))
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_OPERATION_UNKNOWN'):self.engine.process(value)
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_OPERATION_UNKNOWN'):self.engine.completed_screening(value)
        self.assertEqual(self.calls,[]);self.assertEqual(self.memory.counts()['operations'],{'UNKNOWN':2})

    def test_received_screening_history_change_or_reused_receipt_cannot_authorize_child(self):
        value,parent,key,raw=self.seed_received_screening_rejection()
        self.memory.append(value['conversation_id'],'user','Other newer discussion',time.time())
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_OPERATION_UNKNOWN'):self.engine.process(value)
        self.memory.db.execute('DELETE FROM messages')
        self.engine._received_screening_child(value,create=True)
        other=copy.deepcopy(value);other['request_id']='a'*64
        updated=self.memory.db.execute('SELECT updated_at FROM operations WHERE operation_id=?',(parent,)).fetchone()[0]
        self.memory.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
            ('delegated-model:'+other['request_id'],'DELEGATED_MODEL_DIALOGUE','b'*64,'UNKNOWN',None,updated))
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_OPERATION_UNKNOWN'):self.engine.process(other)
        self.assertEqual(self.calls,[])

    def seed_rejected_screening(self, value, *, keep_raw=True, input_hash=None,
                                decision=None, updated=None):
        from agent.llm import compose_screening_input_sha256
        memo = {key: item for key, item in value.items() if key != 'deadline_epoch'}
        parent_id = 'delegated-model:' + value['request_id']
        updated = time.time() - 2 if updated is None else updated
        self.memory.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
            (parent_id, 'DELEGATED_MODEL_DIALOGUE', hashlib.sha256(d.canonical(memo).encode()).hexdigest(),
             'UNKNOWN', None, updated))
        raw_decision = decision or {'action': 'PROMPT', 'symbols': [],
                                   'question': REJECTED_SCREENING_QUESTION}
        raw = {'schema_version': 1, 'authority': 'UNVALIDATED_MODEL_OUTPUT',
            'phase': 'COMPOSE_SCREENING', 'native_reply_sha256': value['reply_sha256'],
            'model_input_sha256': input_hash or compose_screening_input_sha256([], value['reply']),
            'raw_output_text': json.dumps(raw_decision), 'raw_decision': raw_decision,
            'json_decoded': True, 'model_response_id': 'resp_offline_retained_rejection'}
        key = 'dialogue-model-raw:' + hashlib.sha256(d.canonical(raw).encode()).hexdigest()
        raw['observed_at'] = updated - 0.008
        if keep_raw:
            self.memory.put(key, raw)
        return parent_id, key, raw

    def test_actual_rejected_screening_is_not_accepted_and_known_receipt_gets_once_child(self):
        value = self.compose_screening_request()
        value.update(request_id='f555395a6d3130aee060edce866b8b1f3a2d8f322c7869dbe873f506193e4604',
            conversation_id='compose:d7c273b11c94b685754797534111d37898fd714cc5231ba8fbd1774232d5442e')
        bad = {'action': 'PROMPT', 'symbols': [], 'question': REJECTED_SCREENING_QUESTION}
        with self.assertRaisesRegex(d.DialogueError, 'DIALOGUE_MODEL_RESULT_INVALID'):
            d.validate_position_size_discussion(bad['question'], 'COMPOSE_SCREENING')
        with self.assertRaisesRegex(d.DialogueError, 'DIALOGUE_MODEL_RESULT_INVALID'):
            d.validate_decision(bad, value)
        parent_id, raw_key, raw = self.seed_rejected_screening(value)
        parent_before = tuple(self.memory.db.execute('SELECT * FROM operations').fetchone())
        self.assertEqual(parent_before[2],
                         'df5602614122843fca8b860a87c16150f92fe04c1f78a48a633342794489ffe3')
        self.output = {'action': 'PROMPT', 'symbols': [], 'question': value['reply']}
        result = self.engine.process(value)
        self.assertEqual(result['decision'], self.output)
        self.assertEqual(result['request_id'], value['request_id'])
        self.assertEqual(len(self.calls), 0) # Owner literal composition needs no new model.
        self.assertEqual(tuple(self.memory.db.execute('SELECT * FROM operations WHERE operation_id=?',
                                                     (parent_id,)).fetchone()), parent_before)
        self.assertEqual(self.memory.get(raw_key), raw)
        checkpoint = self.memory.get('dialogue-screening-rejection:' + parent_id)
        self.assertFalse(checkpoint['rejected_output_accepted'])
        self.assertEqual(checkpoint['model_input_sha256'],
                         '5774542163b81fc3f541dd095c68fde869c6853486cd5cfb4c7fd44896842e36')
        self.assertEqual(self.memory.counts()['operations'], {'DONE': 1, 'UNKNOWN': 1})
        self.assertNotIn(REJECTED_SCREENING_QUESTION,
                         json.dumps(self.memory.history(value['conversation_id'])))
        value['deadline_epoch'] += 1
        self.assertEqual(self.engine.process(value), result)
        self.memory.close(); self.memory = Memory(self.base/'agent.sqlite3')
        self.model = OpenAIDialogue(self.key, self.memory, transport=self.transport)
        self.engine = d.DialogueEngine(self.memory, self.key, model=self.model)
        self.assertEqual(self.engine.process(value), result)
        self.assertEqual(len(self.calls), 0)

    def test_network_unknown_without_received_rejected_raw_remains_blocked(self):
        value = self.compose_screening_request()
        self.seed_rejected_screening(value, keep_raw=False)
        with self.assertRaisesRegex(d.DialogueError, 'DIALOGUE_OPERATION_UNKNOWN'):
            self.engine.process(value)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.memory.counts()['operations'], {'UNKNOWN': 1})

    def test_wrong_input_or_changed_raw_digest_cannot_authorize_child(self):
        value = self.compose_screening_request()
        parent_id, raw_key, raw = self.seed_rejected_screening(value, input_hash='f'*64)
        with self.assertRaisesRegex(d.DialogueError, 'DIALOGUE_OPERATION_UNKNOWN'):
            self.engine.process(value)
        self.memory.db.execute('DELETE FROM metadata WHERE key=?', (raw_key,))
        raw['model_input_sha256'] = '5774542163b81fc3f541dd095c68fde869c6853486cd5cfb4c7fd44896842e36'
        self.memory.put(raw_key, raw)  # Deliberately retain the now-wrong digest key.
        with self.assertRaisesRegex(d.DialogueError, 'DIALOGUE_OPERATION_UNKNOWN'):
            self.engine.process(value)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.memory.counts()['operations'], {'UNKNOWN': 1})

    def test_valid_raw_is_not_a_generic_unknown_retry_grant(self):
        value = self.compose_screening_request()
        self.seed_rejected_screening(value, decision={
            'action': 'PROMPT', 'symbols': [], 'question': value['reply']})
        with self.assertRaisesRegex(d.DialogueError, 'DIALOGUE_OPERATION_UNKNOWN'):
            self.engine.process(value)
        self.assertEqual(self.calls, [])

    def test_ambiguous_multiple_received_rejections_remain_blocked(self):
        value = self.compose_screening_request()
        _, _, raw = self.seed_rejected_screening(value)
        second = dict(raw, model_response_id='resp_another_received_rejection')
        identity = {key: item for key, item in second.items() if key != 'observed_at'}
        self.memory.put('dialogue-model-raw:' + hashlib.sha256(d.canonical(identity).encode()).hexdigest(), second)
        with self.assertRaisesRegex(d.DialogueError, 'DIALOGUE_OPERATION_UNKNOWN'):
            self.engine.process(value)
        self.assertEqual(self.calls, [])

    def test_unknown_child_without_new_raw_is_not_replayed_using_parent_receipt(self):
        value = self.compose_screening_request()
        parent,_,_=self.seed_rejected_screening(value, updated=time.time())
        memo={key:item for key,item in value.items() if key!='deadline_epoch'}
        child,payload=self.engine._rejected_screening_child(value,parent,memo,memo)
        self.memory.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)',
            (child,'DELEGATED_MODEL_DIALOGUE',hashlib.sha256(d.canonical(payload).encode()).hexdigest(),
                'UNKNOWN',None,time.time()))
        with self.assertRaisesRegex(d.DialogueError, 'DIALOGUE_OPERATION_UNKNOWN'):
            self.engine.process(value)
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(self.memory.counts()['operations'], {'UNKNOWN': 2})

    def test_known_rejected_compose_recovers_literal_once_without_new_model_rounds(self):
        value = self.compose_screening_request()
        self.seed_rejected_screening(value, updated=time.time())
        self.model.transport=Mock(side_effect=AssertionError('literal must not call a model'))
        result = self.engine.process(value)
        self.assertEqual(result['decision']['question'], value['reply'])
        self.model.transport.assert_not_called()
        self.assertEqual(self.memory.counts()['operations'], {'UNKNOWN': 1, 'DONE': 1})
        self.assertEqual(self.engine.process(value), result)
        self.model.transport.assert_not_called()

    def test_real_model_payload_and_success_never_have_tools_prices_or_trading_authority(self):
        value=self.engine.process(request())
        self.assertEqual(value['authority'],'DIALOGUE_CONTROL_ONLY')
        self.assertFalse(value['trading_authority'])
        self.assertFalse(value['needs_followup'])
        self.assertEqual(set(value['decision']),{'action','symbols','question'})
        payload=self.calls[0]
        self.assertEqual(payload['model'],'gpt-6.1-terra')
        self.assertFalse(payload['store'])
        self.assertNotIn('tools',payload)
        self.assertEqual(set(payload['text']['format']['schema']['properties']),{'action','symbols','question'})
        self.assertEqual(self.memory.counts()['operations'],{'DONE':1})

    def test_off_unverified_native_dispatch_and_invalid_context_have_zero_model_calls(self):
        values=[]
        value=request();value['gate']['robot_on']=False;values.append(value)
        value=request();value['gate']['native_dispatch_verified']=False;values.append(value)
        value=request(phase='ANALYSIS');value['market_context']=None;values.append(value)
        value=request(phase='ANALYSIS');value['market_context']['provenance']['origin']='https://invalid.test';values.append(value)
        for value in values:
            with self.assertRaises(d.DialogueError):self.engine.process(value)
        self.assertEqual(self.calls,[])
        self.assertEqual(self.memory.counts()['operations'],{})

    def test_strict_hash_schema_json_deadline_and_body_validation(self):
        values=[]
        for key,wrong in [('request_id','invalid'),('reply_sha256','b'*64),('schema_version',True),
                          ('conversation_id','../foreign'),('phase','EXECUTE_ORDER'),
                          ('deadline_epoch',float('nan')),('deadline_epoch',time.time()+91)]:
            value=request();value[key]=wrong;values.append(value)
        value=request();value['extra']='wrong';values.append(value)
        value=request();value['gate']['extra']=True;values.append(value)
        value=request();value['reply']='a'*16001;value['reply_sha256']=hashlib.sha256(value['reply'].encode()).hexdigest();values.append(value)
        for value in values:
            with self.subTest(keys=list(value)),self.assertRaises((d.DialogueError,ValueError)):
                self.engine.process(value)
        with self.assertRaises(d.DialogueError):d.decode_json(b'{"a":1,"a":2}')
        with self.assertRaises(d.DialogueError):d.decode_json(b'{"a":NaN}')
        with self.assertRaises(d.DialogueError):d.decode_json(b' '*(d.MAX_BODY+1))
        self.assertEqual(self.calls,[])

    def test_non_screening_requires_realtime_futures_facts_in_both_timeframes(self):
        self.output={'action':'HOLD','symbols':['BTCUSDT'],'question':''}
        value=self.engine.process(request(phase='ANALYSIS',reply='BTCUSDT HOLD'))
        self.assertEqual(value['decision']['action'],'HOLD')
        text=self.calls[0]['input'][-1]['content']
        self.assertIn('BINANCE_FUTURES_PUBLIC',text)
        self.assertIn('"1h"',text)
        self.assertIn('"15m"',text)
        self.assertIn('101.2300',text)
        self.assertNotIn('101.2300',json.dumps(value))

    def test_full_400_candle_request_over_old_64k_limit_reaches_model_with_bounded_http_body(self):
        from agent.native_market_context import candle_digest
        value = request(phase='ANALYSIS', reply='BTCUSDT HOLD')
        context = value['market_context']
        for rows in context['candles'].values():
            for row in rows:
                row['volume'] = '12345678901234567890123456789012.123456789012345678901234'
        context['provenance']['candles_sha256'] = candle_digest(context['candles'])
        raw = d.canonical(value).encode()
        self.assertGreater(len(raw), 65536)
        self.assertLess(len(raw), d.MAX_BODY)
        wire = (b'POST /v1/dialogue HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n'
                b'Authorization: Bearer unit-token\r\nContent-Length: ' + str(len(raw)).encode() + b'\r\n\r\n' + raw)
        class Connection:
            def __init__(self, data): self.data = data
            def settimeout(self, _): pass
            def recv(self, count):
                result, self.data = self.data[:count], self.data[count:]
                return result
        received = d.http_request(Connection(wire), 'unit-token', deadline=time.monotonic()+10)
        self.assertEqual(received, value)
        self.output = {'action':'HOLD','symbols':['BTCUSDT'],'question':''}
        result = self.engine.process(received)
        self.assertEqual(result['decision']['action'], 'HOLD')
        transmitted = json.loads(self.calls[0]['input'][-1]['content'].rsplit('\n', 1)[1])
        self.assertEqual(transmitted['candles'], context['candles'])
        self.assertEqual(sum(map(len, transmitted['candles'].values())), 400)

    def test_explicit_request_clock_binds_both_deadline_and_market_freshness(self):
        from tests.test_agent_closed_candles_200 import native_context_200, NOW
        from agent.native_market_context import convert_native_market_context
        value = request(phase='ANALYSIS', reply='BTCUSDT HOLD')
        value['market_context'] = convert_native_market_context(native_context_200(NOW), now=NOW)
        value['deadline_epoch'] = NOW + 80
        self.assertIs(d.validate_request(value, now=NOW), value)
        value['deadline_epoch'] = NOW + 200 + 80
        self.assertIs(d.validate_request(value, now=NOW + 200), value)
        next_bar = NOW + 900 - NOW % 900 + 1
        value['deadline_epoch'] = next_bar + 80
        with self.assertRaisesRegex(d.DialogueError, 'MARKET_CONTEXT_INVALID'):
            d.validate_request(value, now=next_bar)

    def test_done_replay_does_not_call_model_or_append_history(self):
        value=request()
        first=self.engine.process(value)
        counts=self.memory.counts()
        self.assertEqual(self.engine.process(value),first)
        self.assertEqual(self.calls.__len__(),1)
        self.assertEqual(self.memory.counts(),counts)

    def test_off_and_expired_gates_reject_even_done_replay_without_model(self):
        value=request()
        self.engine.process(value)
        off=copy.deepcopy(value);off['gate']['robot_on']=False
        with self.assertRaisesRegex(d.DialogueError,'ROBOT_OFF'):self.engine.process(off)
        self.engine.clock=lambda:value['deadline_epoch']+1
        with self.assertRaisesRegex(d.DialogueError,'DEADLINE_EXPIRED'):self.engine.process(value)
        self.assertEqual(len(self.calls),1)

    def test_request_id_reuse_with_changed_body_never_reaches_model(self):
        value=request();self.engine.process(value)
        value['reply']='ETHUSDT';value['reply_sha256']=hashlib.sha256(value['reply'].encode()).hexdigest()
        with self.assertRaisesRegex(d.DialogueError,'OPERATION_ID_MISMATCH'):self.engine.process(value)
        self.assertEqual(len(self.calls),1)

    def test_unknown_provider_outcome_persists_and_is_not_replayed_after_restart(self):
        def crash(payload):
            self.calls.append(payload)
            raise KeyboardInterrupt()
        self.model.transport=crash
        value=request()
        with self.assertRaises(KeyboardInterrupt):self.engine.process(value)
        self.assertEqual(self.memory.counts()['operations'],{'UNKNOWN':1})
        self.memory.close()
        self.memory=Memory(self.base/'agent.sqlite3')
        model=OpenAIDialogue(self.key,self.memory,transport=self.transport)
        self.engine=d.DialogueEngine(self.memory,self.key,model=model)
        with self.assertRaisesRegex(d.DialogueError,'OPERATION_UNKNOWN'):self.engine.process(value)
        self.assertEqual(len(self.calls),1)

    def test_missing_model_key_keeps_health_alive_but_not_ready_and_sends_nothing(self):
        self.key.unlink()
        with self.assertRaisesRegex(d.DialogueError,'MODEL_KEY_MISSING'):self.engine.process(request())
        health=object.__new__(d.DialogueHealth)
        health.dialogue=SimpleNamespace(engine=self.engine,runtime_ready=lambda:True)
        health.generation='a'*32
        value=health.observe()
        self.assertEqual(value['model_key_state'],'MISSING')
        self.assertEqual(value['state'],'BLOCKED')
        self.assertTrue(value['runtime_implemented'])
        self.assertFalse(value['dialogue_ready'])
        self.assertFalse(value['provider_contact_performed'])
        self.assertEqual(self.calls,[])

    def test_health_never_exports_unvalidated_environment_or_claims_model_authentication(self):
        health=object.__new__(d.DialogueHealth)
        health.dialogue=SimpleNamespace(engine=self.engine,runtime_ready=lambda:True)
        health.generation='a'*32
        with patch.dict(os.environ,{'HARUN_SOURCE_COMMIT':'PRIVATE_ENV_CANARY',
                                  'HARUN_IMAGE_DIGEST':'PRIVATE_ENV_CANARY'}):
            value=health.observe()
        self.assertNotIn('PRIVATE_ENV_CANARY',json.dumps(value))
        self.assertEqual(value['source_commit'],'UNVERIFIED')
        self.assertFalse(value['model_authentication_verified'])
        self.assertFalse(value['integration_verified'])
        self.assertTrue(value['health_observation_only'])
        self.assertEqual(self.calls,[])

    def test_health_authentication_evidence_is_bound_to_current_private_key_generation(self):
        health=object.__new__(d.DialogueHealth)
        health.dialogue=SimpleNamespace(engine=self.engine,runtime_ready=lambda:True)
        health.generation='a'*32
        self.engine.model.evidence=Mock(return_value={'verified':True,'observed_at':time.time()})
        self.engine._authenticated_key_identity=d.key_identity(self.key)
        self.assertTrue(health.observe()['model_authentication_verified'])
        self.key.write_text('rotated-unit-key-012345678901234567890')
        self.assertFalse(health.observe()['model_authentication_verified'])
        self.key.unlink()
        self.assertFalse(health.observe()['model_authentication_verified'])

    def test_dead_listener_reason_is_transport_unavailable_instead_of_key_available(self):
        health=object.__new__(d.DialogueHealth)
        health.dialogue=SimpleNamespace(engine=self.engine,runtime_ready=lambda:False)
        health.generation='a'*32
        value=health.observe()
        self.assertFalse(value['dialogue_ready'])
        self.assertEqual(value['reason'],'DIALOGUE_TRANSPORT_UNAVAILABLE')

    def test_optional_runtime_config_binds_exact_v2_bytes_model_and_cli_references(self):
        references={'socket':'/run/harun-dialogue/dialogue.sock','data_directory':'/data',
            'token_file':'/run/secrets/dialogue_token','key_file':'/run/secrets/openai_api_key'}
        value={'schema_version':2,'mode':'NATIVE_DELEGATED_DIALOGUE','model':'gpt-6.1-terra',
            'socket_path':references['socket'],'data_directory':references['data_directory'],
            'dialogue_token_file':references['token_file'],'openai_key_file':references['key_file']}
        config=self.base/'dialogue.json'
        raw=(json.dumps(value,sort_keys=True)+'\n').encode();config.write_bytes(raw);config.chmod(0o440)
        observed=d.runtime_config_sha256(config,references)
        self.assertEqual(observed,hashlib.sha256(raw).hexdigest())
        self.engine.configuration_check=lambda:d.runtime_config_sha256(config,references)==observed
        health=object.__new__(d.DialogueHealth)
        health.dialogue=SimpleNamespace(engine=self.engine,runtime_ready=lambda:True)
        health.generation='a'*32;health.config_sha256=observed
        self.assertEqual(health.observe()['runtime_config_sha256'],observed)
        config.chmod(0o600);config.write_bytes(raw+b' ');config.chmod(0o440)
        self.assertFalse(health.observe()['dialogue_ready'])
        self.assertEqual(health.observe()['runtime_config_sha256'],'UNVERIFIED')
        self.assertEqual(health.observe()['reason'],'RUNTIME_CONFIG_UNVERIFIED')
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_UNAVAILABLE'):
            self.engine.process(request())
        self.assertEqual(self.calls,[])
        for key,wrong in (('schema_version',1),('model','other-model'),
            ('socket_path','/wrong.sock'),('dialogue_token_file','/wrong.token'),('private','PRIVATE_CANARY')):
            changed=dict(value);changed[key]=wrong
            config.chmod(0o600);config.write_text(json.dumps(changed));config.chmod(0o440)
            with self.subTest(field=key),self.assertRaises(d.DialogueError):
                d.runtime_config_sha256(config,references)

    def test_runtime_config_permission_and_symlink_refused(self):
        config=self.base/'config.json';config.write_text('{}');config.chmod(0o644)
        refs={'socket':'/run/harun-dialogue/dialogue.sock','data_directory':'/data',
            'token_file':'/run/secrets/dialogue_token','key_file':'/run/secrets/openai_api_key'}
        with self.assertRaises(d.DialogueError):d.runtime_config_sha256(config,refs)
        link=self.base/'config-link';link.symlink_to(config)
        with self.assertRaises((d.DialogueError,OSError)):d.runtime_config_sha256(link,refs)

    def test_production_engine_has_no_daily_business_cap_and_hold_rounds_have_no_artificial_cap(self):
        default=d.DialogueEngine(self.memory,self.key)
        self.assertTrue(all(math.isinf(value) for value in default.model.limits.values()))
        self.output={'action':'HOLD','symbols':['BTCUSDT'],'question':''}
        # Exercise the request cap, not whether real CI crosses a candle boundary.
        # The separate freshness tests still use deliberate clock advances.
        fixed_time = 1796691660.0
        self.engine.clock = lambda: fixed_time
        with patch('time.time', return_value=fixed_time):
            for index in range(9):
                value=self.engine.process(request(phase='ANALYSIS',reply='BTCUSDT HOLD',index=index))
                self.assertEqual(value['decision']['action'],'HOLD')
        self.assertEqual(len(self.calls),9)
        self.assertEqual(self.memory.counts()['operations'],{'DONE':9})
        history=self.memory.history('native-cycle:one')
        self.assertEqual(len(history),12)
        self.memory.close();self.memory=Memory(self.base/'agent.sqlite3')
        self.assertEqual(self.memory.counts()['operations'],{'DONE':9})

    def test_clarifications_continue_across_restart_without_a_round_ceiling(self):
        self.output={'action':'CLARIFY','symbols':[],'question':'Mohon lengkapi keputusan Neurobro?'}
        legacy_key='dialogue-clarification:'+hashlib.sha256(b'native-cycle:one\0ANALYSIS').hexdigest()
        self.memory.put(legacy_key, True)
        for index in range(8):
            if index == 4:
                self.memory.close();self.memory=Memory(self.base/'agent.sqlite3')
                self.model=OpenAIDialogue(self.key,self.memory,transport=self.transport,
                    daily_requests=math.inf,daily_input_tokens=math.inf,daily_output_tokens=math.inf)
                self.engine=d.DialogueEngine(self.memory,self.key,model=self.model)
            latest=request(phase='ANALYSIS',reply='BTCUSDT belum lengkap',index=index)
            value=self.engine.process(latest)
            self.assertTrue(value['needs_followup'])
            self.assertEqual(value['reason'],'DIALOGUE_DECISION')
        self.assertTrue(self.memory.get(legacy_key))
        self.assertEqual(self.memory.counts()['operations'],{'DONE':8})
        replay=self.engine.process(latest)
        self.assertEqual(replay,value)
        self.assertEqual(self.memory.counts()['operations'],{'DONE':8})

    def test_foreign_symbols_prices_and_question_foreign_symbols_are_rejected(self):
        cases=[{'action':'SCREENING','symbols':['ETHUSDT'],'question':''},
            {'action':'CLARIFY','symbols':[],'question':'Apakah ENTRY: 100 tepat?'},
            {'action':'CLARIFY','symbols':[],'question':'Apakah ETHUSDT lebih baik?'}]
        for index,output in enumerate(cases):
            self.output=output
            with self.subTest(output=output),self.assertRaises(d.DialogueError):
                self.engine.process(request(index=index))

    def test_sourced_timeframe_clarification_is_not_rewritten_and_is_retained(self):
        value=request(phase='ANALYSIS',reply='BTCUSDT belum lengkap')
        original={'action':'CLARIFY','symbols':[],'question':'Apakah konfirmasi candle 15M sudah cukup?'}
        self.output=copy.deepcopy(original)
        result = self.engine.process(value)
        self.assertEqual(result['decision'], original)
        self.assertEqual(self.output,original)
        self.assertEqual(self.memory.counts()['operations'],{'DONE':1})
        self.assertTrue(self.memory.history(value['conversation_id']))
        self.memory.close();self.memory=Memory(self.base/'agent.sqlite3')
        records=[json.loads(row[0])for row in self.memory.db.execute("SELECT value FROM metadata WHERE key LIKE 'dialogue-model-raw:%'")]
        self.assertEqual(len(records),1)
        retained=records[0]
        self.assertEqual(retained['raw_decision'],original)
        self.assertEqual(retained['native_reply_sha256'],value['reply_sha256'])
        self.assertEqual(retained['phase'],'ANALYSIS')
        self.assertEqual(retained['authority'],'UNVALIDATED_MODEL_OUTPUT')
        self.assertNotIn(self.key.read_text(),json.dumps(retained))
        self.assertEqual((self.base/'agent.sqlite3').stat().st_mode&0o777,0o600)

    def test_ungrounded_prices_and_ambiguous_unicode_digits_still_fail(self):
        for question in ('ENTRY: 100?',
                         'Apakah candle １５M cukup?','Konfirmasi nilai ١?'):
            with self.subTest(question=question),self.assertRaisesRegex(d.DialogueError,'DIALOGUE_PRICE_PROPOSAL_REFUSED'):
                d.validate_decision({'action':'CLARIFY','symbols':[],'question':question},
                    {'phase':'ANALYSIS','reply':'BTCUSDT belum lengkap'})
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_FOREIGN_SYMBOL'):
            d.validate_decision({'action':'CLARIFY','symbols':[],'question':'Apakah ETHUSDT lebih baik?'},
                {'phase':'ANALYSIS','reply':'BTCUSDT belum lengkap'})

    def test_explicit_cashtags_in_current_reply_authorize_canonical_screening_symbols(self):
        self.output={'action':'SCREENING','symbols':['ZECUSDT','HYPEUSDT'],'question':''}
        value=self.engine.process(request(reply='Prioritas **$ZEC**, dibandingkan ($HYPE).'))
        self.assertEqual(value['decision'],self.output)
        self.assertFalse(value['trading_authority'])

    def test_cashtag_attribution_keeps_existing_pair_forms_and_prose_punctuation(self):
        decision={'action':'SCREENING','symbols':['ZECUSDT'],'question':''}
        for reply in ('ZECUSDT','ZEC/USDT','ZEC-USDT','ZEC USDT','$ZEC/USDT',
                      '$ZEC','($ZEC),','**$ZEC**.','$ZEC.','$zec!','Pilihan: $ZEC;'):
            with self.subTest(reply=reply):
                self.assertIs(d.validate_decision(decision,{'phase':'SCREENING','reply':reply}),decision)

    def test_cashtags_reject_foreign_substrings_and_compound_tokens(self):
        decision={'action':'SCREENING','symbols':['ZECUSDT'],'question':''}
        for reply in ('$HYPE','ZEC','Zcash','$ZECO','$AZEC','$ZEC2','$ZEC_USDT',
                      '$ZEC/USDC','$ZEC/','$ZEC-USDC','$ZEC.USDC','$$ZEC',
                      'prefix$ZEC','é$ZEC','$ZECé','$ZEC\u0301','é\u0301$ZEC','/$ZEC','-$ZEC'):
            with self.subTest(reply=reply),self.assertRaisesRegex(d.DialogueError,'DIALOGUE_FOREIGN_SYMBOL'):
                d.validate_decision(decision,{'phase':'SCREENING','reply':reply})

    def test_cashtags_do_not_normalize_non_ascii_letters_into_canonical_bases(self):
        for symbol,reply in (('ICPUSDT','$ıcp'),('SOLUSDT','$ſol'),
                             ('FLOKIUSDT','$ﬂoki'),('SSUSDT','$ß')):
            decision={'action':'SCREENING','symbols':[symbol],'question':''}
            with self.subTest(reply=reply),self.assertRaisesRegex(d.DialogueError,'DIALOGUE_FOREIGN_SYMBOL'):
                d.validate_decision(decision,{'phase':'SCREENING','reply':reply})

    def test_question_symbol_requires_the_same_current_reply_cashtag(self):
        decision={'action':'CLARIFY','symbols':[],'question':'Mohon konfirmasi ZECUSDT?'}
        self.assertIs(d.validate_decision(decision,{'phase':'SCREENING','reply':'$ZEC'}),decision)
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_FOREIGN_SYMBOL'):
            d.validate_decision(decision,{'phase':'SCREENING','reply':'$HYPE'})

    def test_cashtag_in_dialogue_history_does_not_authorize_a_foreign_current_symbol(self):
        self.output={'action':'SCREENING','symbols':['ZECUSDT'],'question':''}
        self.engine.process(request(reply='$ZEC',index=70))
        # The planner now rejects the history-only symbol before service validation.
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_MODEL_UNAVAILABLE'):
            self.engine.process(request(reply='$HYPE',index=71))
        self.assertIn('$ZEC',json.dumps(self.calls[-1]))

    def test_complete_immediately_stops_discussion_and_pending_decision_has_no_order_authority(self):
        self.output={'action':'COMPLETE','symbols':['BTCUSDT'],'question':''}
        value=self.engine.process(request(phase='ANALYSIS',reply='BTCUSDT\nLONG\nENTRY:100\nTP:120\nSL:90'))
        self.assertFalse(value['needs_followup'])
        self.assertEqual(value['decision']['question'],'')
        self.assertNotIn('entry',value['decision'])
        self.output={'action':'BATALKAN','symbols':[],'question':''}
        value=self.engine.process(request(phase='PENDING_REVIEW',reply='KEPUTUSAN: BATALKAN',index=1))
        self.assertEqual(value['decision']['action'],'BATALKAN')
        self.assertFalse(value['trading_authority'])

    def test_complete_is_only_valid_during_analysis(self):
        decision={'action':'COMPLETE','symbols':['BTCUSDT'],'question':''}
        self.assertIs(d.validate_decision(decision,{'phase':'ANALYSIS','reply':'BTCUSDT'}),decision)
        for phase in ('SCREENING','PENDING_REVIEW'):
            with self.subTest(phase=phase),self.assertRaisesRegex(d.DialogueError,'DIALOGUE_MODEL_RESULT_INVALID'):
                d.validate_decision(decision,{'phase':phase,'reply':'BTCUSDT'})

    def test_gate_deadline_rechecked_after_budget_reservation_immediately_before_transport(self):
        value=request()
        now=[time.time()]
        self.engine.clock=lambda:now[0]
        original=self.memory.reserve_budget
        def reserve(*args,**kwargs):
            result=original(*args,**kwargs)
            now[0]=value['deadline_epoch']+1
            return result
        self.memory.reserve_budget=reserve
        with self.assertRaisesRegex(d.DialogueError,'DIALOGUE_MODEL_NOT_SENT'):self.engine.process(value)
        self.assertEqual(self.calls,[])
        self.assertEqual(self.memory.counts()['operations'],{'DONE':1})
        self.assertEqual(json.loads(self.memory.db.execute('SELECT result FROM operations').fetchone()[0]),
            {'_agent_not_sent':'DIALOGUE_DEADLINE_EXPIRED'})

    def test_token_owner_mode_hardlink_and_symlink_checks(self):
        token=self.base/'token';token.write_text('x'*48);token.chmod(0o600)
        self.assertEqual(d.private_secret(token),'x'*48)
        token.chmod(0o644)
        with self.assertRaises(d.DialogueError):d.private_secret(token)
        token.chmod(0o600);link=self.base/'token-link';link.symlink_to(token)
        with self.assertRaises((d.DialogueError,OSError)):d.private_secret(link)
        link.unlink();os.link(token,link)
        with self.assertRaises(d.DialogueError):d.private_secret(token)

    def test_http_absolute_read_deadline_cannot_be_reset_by_slow_drip(self):
        connection=Mock();connection.recv.return_value=b'P'
        with patch.object(d.time,'monotonic',side_effect=[0,0.5,1.1]):
            with self.assertRaisesRegex(d.DialogueError,'HTTP_TIMEOUT'):
                d.http_request(connection,'x'*48,deadline=1)
        self.assertEqual(connection.recv.call_count,2)

    def test_no_trading_scheduler_browser_gateway_or_financial_database_imports(self):
        source=Path(d.__file__).read_text();tree=ast.parse(source)
        imports=[node.module for node in ast.walk(tree) if isinstance(node,ast.ImportFrom)]
        self.assertTrue(set(imports).isdisjoint({'controller','risk','bridge','browser_rpc','providers','worker'}))
        self.assertNotIn('order_gateway',source)
        self.assertNotIn('BackendBridge',source)
        self.assertNotIn('Controller(',source)
        self.assertNotIn('sqlite3.connect',source)
        self.assertEqual(d.OpenAIDialogue.endpoint,'https://api.openai.com/v1/responses')


class CompletedScreeningReceiptTests(unittest.TestCase):
    setUp = DialogueServiceTests.setUp
    tearDown = DialogueServiceTests.tearDown
    transport = DialogueServiceTests.transport

    def seed(self, value, *, state='DONE', kind='DELEGATED_MODEL_DIALOGUE'):
        old = copy.deepcopy(value); old['deadline_epoch'] = time.time() - 3600
        result = {'schema_version': 1, 'ok': True,
            **{key: value[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256')},
            'authority': 'DIALOGUE_CONTROL_ONLY', 'trading_authority': False,
            'decision': {'action': 'SCREENING', 'symbols': ['BTCUSDT'], 'question': ''},
            'needs_followup': False, 'reason': 'DIALOGUE_DECISION'}
        stored = json.dumps(result, indent=2) if state == 'DONE' else None
        row = ('delegated-model:' + value['request_id'], kind,
            hashlib.sha256(d.canonical(old).encode()).hexdigest(), state, stored, time.time() - 3600)
        self.memory.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?)', row)
        return row, result

    def lookup(self, value):
        return self.engine.process({'kind': d.SCREENING_RECEIPT_LOOKUP, 'request': value})

    def test_legacy_done_keeps_original_hash_json_and_reads_without_model_or_key_readiness(self):
        value = request(); row, result = self.seed(value)
        self.assertNotEqual(row[2], hashlib.sha256(d.canonical(value).encode()).hexdigest())
        before = list(self.memory.db.iterdump()); changes = self.memory.db.total_changes
        statements = []; self.memory.db.set_trace_callback(statements.append)
        self.engine.configuration_check = Mock(side_effect=AssertionError('no config lookup'))
        self.model.plan = Mock(side_effect=AssertionError('no model call'))
        self.model.evidence = Mock(side_effect=AssertionError('no model evidence'))
        self.key.unlink()
        with patch.object(d, 'key_state', side_effect=AssertionError('no key readiness')):
            response = self.lookup(value)
        self.memory.db.set_trace_callback(None)
        receipt = d.validate_screening_lookup_result(response, value)
        self.assertEqual(receipt['result'], result)
        self.assertEqual(receipt['operation'], dict(zip(
            ('operation_id', 'kind', 'request_hash', 'state', 'result', 'updated_at'), row)))
        self.assertEqual(receipt['operation']['result'], row[4])
        self.assertEqual(self.memory.db.total_changes, changes)
        self.assertEqual(list(self.memory.db.iterdump()), before)
        self.assertTrue(statements)
        self.assertTrue(all(sql.startswith('SELECT ') for sql in statements), statements)
        self.assertEqual(self.calls, [])

    def test_missing_reads_no_model_and_does_not_create_any_state(self):
        before = list(self.memory.db.iterdump()); changes = self.memory.db.total_changes
        value = request()
        self.key.unlink()
        response = self.lookup(value)
        self.assertEqual(response['state'], 'MISSING')
        self.assertIsNone(d.validate_screening_lookup_result(response, value))
        self.assertEqual(self.memory.db.total_changes, changes)
        self.assertEqual(list(self.memory.db.iterdump()), before)
        self.assertEqual(self.calls, [])

    def test_started_unknown_and_foreign_operation_kind_never_replay_or_change_rows(self):
        for index, (state, kind) in enumerate((('STARTED', 'DELEGATED_MODEL_DIALOGUE'),
                ('UNKNOWN', 'DELEGATED_MODEL_DIALOGUE'), ('DONE', 'FOREIGN_KIND'))):
            value = request(index=index); self.seed(value, state=state, kind=kind)
            before = list(self.memory.db.iterdump())
            with self.subTest(state=state, kind=kind), self.assertRaisesRegex(
                    d.DialogueError, 'DIALOGUE_OPERATION_UNKNOWN'):
                self.lookup(value)
            self.assertEqual(list(self.memory.db.iterdump()), before)
        self.assertEqual(self.calls, [])

    def test_changed_reply_conversation_phase_gate_and_deadline_are_denied(self):
        value = request(); self.seed(value); before = list(self.memory.db.iterdump())
        changed_reply = copy.deepcopy(value)
        changed_reply.update(reply='ETHUSDT', reply_sha256=hashlib.sha256(b'ETHUSDT').hexdigest())
        variants = [changed_reply, dict(value, conversation_id='different:conversation'),
            request(phase='ANALYSIS'), dict(value, deadline_epoch=time.time() - 1),
            {**value, 'gate': {'robot_on': False, 'native_dispatch_verified': True}}]
        for changed in variants:
            with self.subTest(changed=changed['phase']), self.assertRaises(d.DialogueError):
                self.lookup(changed)
        for body in ({'kind': d.SCREENING_RECEIPT_LOOKUP, 'request': value, 'extra': True},
                     {'kind': 'FOREIGN_LOOKUP', 'request': value}):
            with self.assertRaises(d.DialogueError): self.engine.process(body)
        self.assertEqual(list(self.memory.db.iterdump()), before)
        self.assertEqual(self.calls, [])


if __name__=='__main__':unittest.main()
