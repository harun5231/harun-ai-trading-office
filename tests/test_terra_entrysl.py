"""Exercise the new chart request through the exact retained Terra runtime offline."""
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

    def compose(self, prompt):
        value = request(phase='ANALYSIS', reply=prompt)
        value['phase'] = 'COMPOSE_ANALYSIS'
        self.decision = dict(action='PROMPT', symbols=[],
            question='Bagaimana ENTRY dan SL BTCUSDT berdasarkan struktur dan area sapuan wick?')
        result = self.engine.process(value)
        self.assertEqual(result['decision'], self.decision)
        self.assertEqual(self.engine.process(value), result)
        self.assertEqual(len(self.calls), 1)
        _, recovered = self.service.compose_recovery_payload(value, [], self.model.max_output_tokens)
        self.assertEqual(recovered, self.calls[0])
        return self.calls[0]

    def test_new_compose_no_ratio_or_target_request_and_exact_recovery(self):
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
        self.assertIn('Hormati HOLD pasar final', instructions)
        self.assertNotIn('1:2', instructions)
        self.assertIn(reply, self.calls[0]['input'][-1]['content'])
