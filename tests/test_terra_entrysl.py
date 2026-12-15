"""Exercise the new chart request through the exact retained Terra runtime offline."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from agent import llm
from agent.memory import Memory
from scripts import prepare_mini_dialogue_runtime as profile
from tests.test_agent_dialogue_service import request
from tests import test_mini_dialogue_profile as mini


ENTRY_SL = ('BTCUSDT, chart 1h/15m. Tentukan ENTRY dan SL sesuai invalidasi.\n'
            '{"COIN":"BTCUSDT","ARAH":"LONG/SHORT","ENTRY":"harga","SL":"harga"}\n'
            '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"SL":null}')


ADVISORY = 'Boleh sertakan TP sebagai rekomendasi jika tersedia.\n' + ENTRY_SL


class TerraEntryStopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        staging = tempfile.TemporaryDirectory()
        cls.addClassCleanup(staging.cleanup)
        root = Path(staging.name)
        mini.MiniBuildProfileTests().copied_inputs(root)
        profile.prepare(root)
        cls.service = mini.retained_module()
        cls.service.__file__ = str(root / profile.GENERATED)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        key = root / 'key'
        key.write_text('unit-model-key-value-01234567890123456789')
        key.chmod(0o600)
        self.memory = Memory(root / 'agent.sqlite3')
        self.addCleanup(self.memory.close)
        self.calls = []
        self.model = llm.OpenAIDialogue(key, self.memory, transport=self.transport)
        self.engine = self.service.DialogueEngine(self.memory, key, model=self.model)

    def transport(self, payload):
        self.calls.append(payload)
        return {'status': 'completed', 'output': [{'type': 'message', 'content': [
            {'type': 'output_text', 'text': json.dumps(self.decision)}]}]}

    def compose(self, prompt, symbol="BTCUSDT"):
        value = request(phase='ANALYSIS', reply=prompt)
        value['phase'] = 'COMPOSE_ANALYSIS'
        value['market_context']['symbol'] = symbol
        self.decision = dict(action='PROMPT', symbols=[],
            question=f'Bagaimana ENTRY dan SL {symbol} berdasarkan struktur dan area sapuan wick?')
        result = self.engine.process(value)
        self.assertEqual(result['decision'], self.decision)
        self.assertEqual(self.engine.process(value), result)
        self.assertEqual(len(self.calls), 1)
        _, recovered = self.service.compose_recovery_payload(value, [], self.model.max_output_tokens)
        self.assertEqual(recovered, self.calls[0])
        return self.calls[0]

    def test_optional_tp_replays_one_compose_for_single_character_base(self):
        payload = self.compose(ADVISORY.replace('BTCUSDT', 'OUSDT'), 'OUSDT')
        description = payload['text']['format']['schema']['properties']['question']['description']
        self.assertIn('Boleh sertakan TP sebagai rekomendasi jika tersedia.', description)
        self.assertIn('Neurobro boleh menyertakan TP sebagai rekomendasi', payload['instructions'])
        self.assertNotRegex(payload['instructions'] + description, r'1:2|RISK REWARD|Acuan percakapan|Risk Manager')
        self.assertIn('OUSDT', payload['input'][-1]['content'])

    def test_single_character_base_hold_is_terminal_and_symbol_must_still_match(self):
        value = request(phase='ANALYSIS', reply=(
            'OUSDT belum terkonfirmasi. Tunggu retest.\n'
            '{"COIN":"OUSDT","ARAH":"HOLD","ENTRY":null,"SL":null}'))
        value['market_context']['symbol'] = 'OUSDT'
        self.decision = dict(action='HOLD', symbols=['OUSDT'], question='')
        result = self.engine.process(value)
        self.assertEqual(result['decision'], self.decision)
        self.assertFalse(result['needs_followup'])
        self.assertEqual(self.engine.process(value), result)
        self.assertEqual(len(self.calls), 1)
        fields = self.calls[0]['text']['format']['schema']['properties']
        self.assertEqual(fields['symbols']['items']['enum'], ['OUSDT'])
        for symbol in ('USDT', 'ZUSDT', '_USDT'):
            with self.subTest(symbol=symbol), self.assertRaises(self.service.DialogueError):
                self.service.validate_decision({**self.decision, 'symbols': [symbol]}, value)
        with self.assertRaisesRegex(self.service.DialogueError, 'DIALOGUE_FOREIGN_SYMBOL'):
            self.service.validate_decision(dict(action='CLARIFY', symbols=[],
                question='Apakah SL ZUSDT di luar area sapuan?'), value)
        with self.assertRaisesRegex(llm.AgentError, 'MODEL_MARKET_CONTEXT_INVALID'):
            llm.validated_market_context({**value['market_context'], 'symbol':'USDT'})

    def test_v5_compose_no_ratio_or_target_request_and_exact_recovery(self):
        self.assertEqual(hashlib.sha256(llm.OpenAIDialogue.instructions('COMPOSE_ANALYSIS', ENTRY_SL)
            .encode()).hexdigest(), '50e3b38907a59ba09dc0cffd685990493343054b5198a52909035b88d9c95fa8')
        payload = self.compose(ENTRY_SL)
        description = payload['text']['format']['schema']['properties']['question']['description']
        self.assertIn('COIN, ARAH, ENTRY, SL', payload['instructions'])
        self.assertIn('TP dan RR tidak diperlukan', payload['instructions'])
        self.assertNotIn('Risk Manager', payload['instructions'])
        self.assertNotRegex(payload['instructions'] + description, r'1:[234]|RISK REWARD')
        self.assertNotRegex(description, r'\b(?:TP|RR)\b')
        for word in ('swing high/low', 'likuiditas', 'volatilitas', 'wick', 'false breakout', 'invalidasi'):
            self.assertIn(word, description)
        self.assertIn(ENTRY_SL, payload['input'][-1]['content'])

    def test_legacy_composition_keeps_its_provider_payload_and_previous_image_hash(self):
        previous = ENTRY_SL.replace('"SL":"harga"', '"TP":"harga","SL":"harga"').replace(
            '"SL":null', '"TP":null,"SL":null')
        self.assertTrue(self.compose(previous)['instructions'].startswith(llm.INSTRUCTIONS))
        self.assertEqual(profile.sha256(profile.build_terra_v4_source()), profile.TERRA_V4_SERVICE_SHA256)
        self.assertEqual(profile.sha256(profile.build_source()), profile.SOURCE_SHA256)

    def test_entry_and_structural_sl_do_not_require_target_or_repeat_after_restart(self):
        reply = ('BTCUSDT SHORT. SL ditempatkan di atas swing high setelah sapuan likuiditas.\n'
                 '{"COIN":"BTCUSDT","ARAH":"SHORT","ENTRY":"105","SL":"107"}')
        value = request(phase='ANALYSIS', reply=reply)
        self.decision = dict(action='COMPLETE', symbols=['BTCUSDT'], question='')
        result = self.engine.process(value)
        self.assertEqual(result['decision'], self.decision)
        self.assertFalse(result['trading_authority'])
        self.assertFalse(result['needs_followup'])
        second = self.service.DialogueEngine(self.memory, self.engine.key_file, model=self.model)
        self.assertEqual(second.process(value), result)
        self.assertEqual(len(self.calls), 1)
        instructions = self.calls[0]['instructions']
        self.assertIn('LONG/SHORT dengan ENTRY dan SL lengkap', instructions)
        self.assertIn('SL di area sapuan sebelum invalidasi', instructions)
        self.assertIn('Jangan mengubah arah atau menyimpulkan HOLD sendiri', instructions)
        self.assertEqual(self.calls[0]['text']['format']['schema']['properties']['action']['enum'],
                         ['CLARIFY', 'COMPLETE'])
        self.assertNotIn('1:2', instructions)
        self.assertIn(reply, self.calls[0]['input'][-1]['content'])

    def test_author_hold_is_received_once_and_kept_after_restart(self):
        reply = ('Tunggu retest. HOLD.\n'
                 '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"SL":null}')
        value = request(phase='ANALYSIS', reply=reply)
        self.decision = dict(action='HOLD', symbols=[], question='')
        result = self.engine.process(value)
        self.assertEqual(result['decision'], self.decision)
        self.assertFalse(result['needs_followup'])
        self.assertFalse(result['trading_authority'])
        second = self.service.DialogueEngine(self.memory, self.engine.key_file, model=self.model)
        self.assertEqual(second.process(value), result)
        self.assertEqual(len(self.calls), 1)
        self.assertIn('Hormati HOLD pasar final', self.calls[0]['instructions'])

    def test_conditional_short_clarification_has_no_duplicate_model_call(self):
        reply = ('SHORT hanya jika candle penolakan tertutup.\n'
                 '{"COIN":"BTCUSDT","ARAH":"SHORT","ENTRY":"105","SL":"107"}')
        value = request(phase='ANALYSIS', reply=reply)
        self.decision = dict(action='CLARIFY', symbols=[],
            question='Apakah syarat penutupan candle penolakan sudah terpenuhi?')
        result = self.engine.process(value)
        self.assertEqual(result['decision'], self.decision)
        self.assertTrue(result['needs_followup'])
        self.assertFalse(result['trading_authority'])
        self.assertEqual(self.engine.process(value), result)
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn('HOLD', self.calls[0]['text']['format']['schema']['properties']['action']['enum'])
        self.assertIn('Jangan pilih COMPLETE untuk setup bersyarat', self.calls[0]['instructions'])
