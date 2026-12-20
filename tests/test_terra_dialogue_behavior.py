"""Offline Terra dialogue integration. Only Responses output and the browser are fixtures."""
import hashlib
import json
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent.dialogue_service import DialogueEngine, DialogueError
from agent.llm import OpenAIDialogue, dialogue_schema
from agent.memory import Memory
from agent.models import AgentError
from agent.native_data_files import FINAL_JSON_REQUEST_ENDING, final_json_prompt
from tests import test_native_browser_hook as browser
from tests import test_top50_answered_limit as eden
from tests.test_mini_http_cooldown import CompletedBody
from tests.test_top50_release import OP
from worker.neuroapi import SETUP_SCHEMA_V4, setup
from worker.top50_screening import LEGACY_PROMPT, prompt


class TerraDialogueTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.key = self.base / 'unit.key'
        self.key.write_text('offline-test-secret-01234567890123456789')
        self.key.chmod(0o600)
        self.calls = []
        self.outputs = []
        self.case = browser.NativeFreshFollowupTests()
        self.addCleanup(self.case.doCleanups)
        self.case.harness()
        self.case.value.update(operation=OP, prompt=prompt('BTCUSDT'), output_schema=SETUP_SCHEMA_V4)
        turns = self.case.bridge._turns
        roles = {'native_user_role': 'user', 'native_assistant_role': 'assistant'}
        self.case.bridge._turns = lambda: [dict(row, role=roles[row['role']]) for row in turns()]
        self.open_engine()

    def open_engine(self):
        self.memory = Memory(self.base / 'agent.sqlite3')
        self.addCleanup(self.memory.close)
        model = OpenAIDialogue(self.key, self.memory, transport=self.transport, daily_input_tokens=math.inf)
        self.engine = DialogueEngine(self.memory, self.key, model=model, clock=lambda: self.case.now)
        self.case.reasoner.request.side_effect = self.engine.process

    def transport(self, payload):
        self.calls.append(payload)
        action, question = self.outputs.pop(0)
        decision = dict(action=action, question=question, symbols=[])
        return dict(status='completed', model='gpt-5.4-mini', output=[
            dict(type='message', content=[dict(type='output_text', text=json.dumps(decision))])])

    def test_ranked_hold_review_has_full_room_and_does_not_repeat_limit_after_restart(self):
        case = self.case
        case.value['prompt'] = LEGACY_PROMPT.replace('[COIN]', 'BTCUSDT')
        case.bridge.initial = 'HOLD karena RR pada harga saat ini belum sesuai. BTCUSDT'
        case.bridge.final = eden.btc(eden.ANSWER)
        self.outputs = [('CLARIFY', eden.btc(eden.PRIOR)), ('HOLD', '')]
        result = case.ask()
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual((case.bridge.clicks, len(self.calls)), (2, 2))
        self.assertEqual(len(case.bridge.uploads), 1)
        followup = case.bridge.messages[2]['text']
        self.assertIn(eden.btc(eden.PRIOR), followup)
        self.assertTrue(followup.endswith(FINAL_JSON_REQUEST_ENDING))
        self.assertEqual(followup.count(FINAL_JSON_REQUEST_ENDING), 1)
        payload = self.calls[-1]
        self.assertEqual(payload['model'], 'gpt-5.4-mini')
        self.assertIs(payload['store'], False)
        self.assertEqual([item['role'] for item in payload['input']], ['user', 'user'])
        quoted = json.loads(payload['input'][0]['content'].split('\n', 1)[1])
        self.assertEqual(quoted, [{'role': row['role'], 'text': row['text']}
                                  for row in case.bridge._turns()[:-1]])
        last = payload['input'][-1]['content']
        self.assertIn('Jawaban Neurobro terbaru:\n' + case.bridge.final, last)
        context = json.loads(last.rsplit('trade setup:\n', 1)[1])
        for tf in ('15m', '1h'):
            self.assertEqual(len(context['candles'][tf]), 200)
            self.assertNotIn(context['running_candles'][tf], context['candles'][tf])
        req = case.reasoner.request.call_args.args[0]
        self.memory.close()
        self.open_engine()
        restored = self.engine.process(req)
        self.assertEqual(restored['decision']['action'], 'HOLD')
        self.assertEqual(restored['authority'], 'DIALOGUE_CONTROL_ONLY')
        self.assertIs(restored['trading_authority'], False)
        self.assertEqual(len(self.calls), 2)
        req['conversation_context']['turns'][0]['text'] += ' tampered'
        with self.assertRaisesRegex(DialogueError, 'DIALOGUE_OPERATION_ID_MISMATCH'):
            self.engine.process(req)
        self.assertEqual(len(self.calls), 2)

    def test_legacy_csv_question_uses_only_available_charts_before_market_hold(self):
        case = self.case
        case.bridge.initial = 'CSV 15M belum terbaca. ' + eden.btc(eden.FOOTER)
        case.bridge.final = eden.btc(eden.ANSWER)
        question = 'Apakah CSV 15M BTCUSDT kini dapat dibaca bersama chart?'
        self.outputs = [('CLARIFY', question), ('HOLD', '')]
        result = case.ask()
        self.assertEqual(result['assistant_text'], case.bridge.final)
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual((case.bridge.clicks, len(self.calls)), (2, 2))
        self.assertIn('Gunakan hanya chart 1H dan 15M', case.bridge.messages[2]['text'])
        self.assertNotIn('CSV', case.bridge.messages[2]['text'].upper())
        self.assertTrue(case.bridge.messages[2]['text'].endswith(FINAL_JSON_REQUEST_ENDING))

    def test_unsafe_stop_clarification_uses_only_neurobro_final_setup(self):
        case = self.case
        case.bridge.initial = ('BTCUSDT belum punya SL struktural. SL sebelumnya masih di zona '
                               'sapuan wick sebelum swing low batal.')
        question = 'Di mana SL BTCUSDT di luar sapuan wick sesuai invalidasi swing low?'
        case.bridge.final = ('SL di bawah swing low dan sapuan likuiditas.\n'
            '{"COIN":"BTCUSDT","ARAH":"LONG","ENTRY":"65000","SL":"64700","TP":"65600"}')
        self.outputs = [('CLARIFY', question), ('COMPLETE', '')]
        result = case.ask()
        self.assertIn(question, case.bridge.messages[2]['text'])
        self.assertTrue(case.bridge.messages[2]['text'].endswith(FINAL_JSON_REQUEST_ENDING))
        self.assertEqual((case.bridge.clicks, len(self.calls)), (2, 2))
        self.assertIn('wick', self.calls[-1]['instructions'])
        self.assertIn('invalidasi', self.calls[-1]['instructions'])
        signal = setup(result['output'], 'BTCUSDT')
        self.assertEqual((signal.side, signal.entry, signal.sl, signal.tp), ('LONG', 65000, 64700, 65600))

    def test_ranked_structural_stop_clarification_and_completion_without_target(self):
        case = self.case
        case.bridge.initial = 'BTCUSDT LONG, letak SL belum jelas karena masih dalam zona sapuan.'
        case.bridge.final = ('SL di bawah swing low setelah sapuan likuiditas.\n'
            '{"COIN":"BTCUSDT","ARAH":"LONG","ENTRY":"65000","SL":"64700"}')
        question = 'Di mana SL BTCUSDT di luar sapuan wick sesuai invalidasi swing low?'
        self.outputs = [('CLARIFY', question), ('COMPLETE', '')]
        result = case.ask()
        followup = case.bridge.messages[2]['text']
        # Neither a swing low nor a wick was mentioned in this reply.
        self.assertNotIn(question, followup)
        self.assertTrue(followup.startswith('Bagaimana letak invalidasi'))
        self.assertNotRegex(followup, r'(?i)\b(?:TP|RR|wick|swing)\b|1:2|risk reward')
        self.assertEqual(followup.count(FINAL_JSON_REQUEST_ENDING), 1)
        self.assertTrue(followup.endswith(FINAL_JSON_REQUEST_ENDING))
        self.assertEqual((case.bridge.clicks, len(self.calls)), (2, 2))
        signal = setup(result['output'], 'BTCUSDT', require_declared_rr=False, require_gross_rr=False)
        self.assertEqual((signal.side, signal.entry, signal.sl, signal.tp), ('LONG', 65000, 64700, None))
        self.assertIsNone(result['output']['risk_reward'])

    def test_executable_limit_with_structural_stop_finishes_on_first_reply(self):
        case = self.case
        case.bridge.initial = ('BTCUSDT LONG. LIMIT berlaku sekarang. SL di bawah swing low '
            'setelah sapuan wick, di titik invalidasi struktur.\n'
            '{"COIN":"BTCUSDT","ARAH":"LONG","ENTRY":"65000","SL":"64700"}')
        self.outputs = [('COMPLETE', '')]
        result = case.ask()
        self.assertEqual((case.bridge.clicks, len(self.calls)), (1, 1))
        signal = setup(result['output'], 'BTCUSDT', require_declared_rr=False, require_gross_rr=False)
        self.assertEqual((signal.side, signal.entry, signal.sl), ('LONG', 65000, 64700))
        rules = self.calls[0]['instructions']
        self.assertIn('langsung pilih COMPLETE', rules)
        self.assertIn('meski harga belum menyentuh ENTRY', rules)
        self.assertIn('Jika ada bukti konkret SL di area sapuan', rules)
        self.assertNotIn('Kamu sudah bertanya', rules)
        self.assertNotIn('wajib verifikasi kemungkinan entry', rules)

    def test_one_neutral_question_then_accepted_answer_and_no_replay(self):
        case = self.case
        case.bridge.initial = 'BTCUSDT SHORT. SL masih di dalam area sapuan swing high.'
        question = 'Di mana titik invalidasi di atas swing high yang kamu sebutkan?'
        case.bridge.final = ('SL di luar sapuan pada invalidasi swing high.\n'
            '{"COIN":"BTCUSDT","ARAH":"SHORT","ENTRY":"65000","SL":"65300"}')
        self.outputs = [('CLARIFY', question), ('COMPLETE', '')]
        result = case.ask()
        self.assertEqual(result['output']['side'], 'SHORT')
        self.assertEqual((case.bridge.clicks, len(self.calls)), (2, 2))
        self.assertEqual(case.bridge.messages[2]['text'].count(FINAL_JSON_REQUEST_ENDING), 1)
        self.assertIn(question, case.bridge.messages[2]['text'])
        first, again = self.calls
        self.assertNotIn('Kamu sudah bertanya', first['instructions'])
        self.assertIn('Kamu sudah bertanya', again['instructions'])
        self.assertIn('Jangan mengulang maksud yang sama', again['instructions'])
        self.assertIn(question, again['input'][0]['content'])
        self.assertIn(case.bridge.final, again['input'][-1]['content'])
        for payload in self.calls:
            fmt = payload['text']['format']
            self.assertIs(fmt['strict'], True)
            pattern = fmt['schema']['properties']['question']['pattern']
            for valid in ('', question):
                self.assertTrue(re.fullmatch(pattern, valid))
            for bundled in ('SL di mana? Mengapa tidak lebih jauh?', 'Valid?\nTunggu retest?'):
                self.assertIsNone(re.fullmatch(pattern, bundled))
        for phase in ('COMPOSE_ANALYSIS', 'PENDING_REVIEW', 'SCREENING'):
            field = dialogue_schema(phase, 'BTCUSDT', context={'symbol':'BTCUSDT'})['properties']['question']
            self.assertNotIn('pattern', field)
        req = case.reasoner.request.call_args.args[0]
        self.memory.close()
        self.open_engine()
        self.assertEqual(self.engine.process(req)['decision']['action'], 'COMPLETE')
        self.assertEqual(len(self.calls), 2)

    def test_four_field_final_hold_does_not_trigger_another_send(self):
        case = self.case
        case.bridge.initial = ('BTCUSDT HOLD. Tunggu penutupan candle dan retest.\n'
            '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"SL":null}')
        self.outputs = [('HOLD', '')]
        self.assertEqual(case.ask()['output']['side'], 'HOLD')
        self.assertEqual((case.bridge.clicks, len(self.calls)), (1, 1))

    def test_owner_prompt_and_pending_review_have_distinct_final_json(self):
        value = dict(self.case.value, marker='HARUN_' + hashlib.sha256(OP.encode()).hexdigest()[:32])
        initial = final_json_prompt(value, value['marker'])
        self.assertIn('Waktu data:', initial)
        self.assertEqual(final_json_prompt(value, initial), initial)
        # Check the real worker template, not only isolated compose examples.
        task = value['prompt']
        instructions = OpenAIDialogue.instructions('COMPOSE_ANALYSIS', task)
        description = dialogue_schema('COMPOSE_ANALYSIS', task)['properties']['question']['description']
        self.assertIn('COIN, ARAH, ENTRY, SL', instructions)
        for part in (initial, description):
            self.assertIn('Boleh sertakan TP sebagai rekomendasi jika tersedia.', part)
            self.assertNotRegex(part, r'(?i)\bRR\b|1:2|risk reward|Acuan percakapan|HARUN_')
        self.assertNotIn('1:2', instructions)
        self.assertTrue(initial.endswith(FINAL_JSON_REQUEST_ENDING))
        pending = dict(value, output_schema={'required': ['symbol', 'order_ref', 'decision']})
        text = final_json_prompt(pending, 'Apakah order BTCUSDT masih valid?')
        self.assertTrue(text.endswith(FINAL_JSON_REQUEST_ENDING))
        self.assertIn('"KEPUTUSAN":"TAHAN/BATALKAN"', text)
        self.assertNotIn('"ARAH"', text)
        self.assertEqual(final_json_prompt(pending, text), text)


class TerraResponseIdentityTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        self.key = base / 'unit.key'
        self.key.write_text('offline-test-secret-01234567890123456789')
        self.key.chmod(0o600)
        self.memory = Memory(base / 'agent.sqlite3')
        self.addCleanup(self.memory.close)

    def verify_response(self, identity, index, *, accepted):
        model = OpenAIDialogue(self.key, self.memory)
        model.bind_operation('offline-terra-' + str(index), 'ANALYSIS')
        decision = dict(action='HOLD', symbols=[], question='')
        body = dict(status='completed', id='resp_offline_' + str(index), model=identity,
                    output=[dict(type='message', content=[
                        dict(type='output_text', text=json.dumps(decision))])])

        def request():
            return model.plan([], eden.btc(eden.ANSWER), phase='ANALYSIS', jakarta_day='2026-12-12')

        with patch('agent.llm.urllib.request.build_opener') as build:
            send = build.return_value.open
            send.return_value = CompletedBody(json.dumps(body).encode())
            if accepted:
                self.assertEqual(request().action, 'HOLD')
            else:
                with self.assertRaisesRegex(AgentError, 'MODEL_RESPONSE_IDENTITY_UNVERIFIED'):
                    request()
            send.assert_called_once()
            wire = send.call_args.args[0]
            self.assertEqual(wire.full_url, 'https://api.openai.com/v1/responses')
            self.assertEqual(json.loads(wire.data)['model'], 'gpt-5.4-mini')
            self.assertIs(model.evidence()['verified'], accepted)

    def test_exact_alias_and_dated_snapshot_are_accepted(self):
        for index, identity in enumerate(('gpt-5.4-mini', 'gpt-5.4-mini-2026-12-01')):
            with self.subTest(identity=identity):
                self.verify_response(identity, index, accepted=True)

    def test_other_models_and_malformed_snapshots_fail_despite_valid_hold_body(self):
        for index, identity in enumerate(('gpt-5-mini', 'gpt-5.4-mini-other',
                                         'gpt-5.4-mini-2026-12-01-extra', 'gpt-6x1-terra', None)):
            with self.subTest(identity=identity):
                self.verify_response(identity, index, accepted=False)
