import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
from test_agent_closed_candles_200 import NOW, native_context_200
from agent.native_chart_prompt import install
from agent.native_data_files import deliver_market_data_files, final_json_prompt
from agent.native_market_context import NativeContextUnavailable, convert_native_market_context


def formatter(payload):
    encode = lambda value: json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return (payload['prompt'] + '\n\nCONTEXT_JSON:\n' + encode(payload['context'])
        + '\n\nOUTPUT_JSON_SCHEMA:\n' + encode(payload['output_schema'])
        + '\n\nWrite ' + payload['marker'] + ' exactly once on its own line.')


class NativeChartPromptTests(unittest.TestCase):
    def payload(self):
        context = native_context_200()
        context['risk_constraints'] = {'private_user_setting': 'not forwarded'}
        context['risk_manager_facts'] = {'symbol': 'BTCUSDT', 'risk_usdt': '5',
            'cost_components': {'private_fee_canary': '5.123'}}
        return {'prompt': 'Exact approved user prompt.\nDo not change any text.',
            'output_schema': {'required': ['symbol', 'side']}, 'context': context,
            'marker': 'TEST_MARKER_V1', 'request_sha256': 'b' * 64}

    def hook(self, original=formatter):
        namespace = {'user_prompt': original}
        return namespace, install(namespace, expected_prompt=original,
                                  context_key='context', wall_clock=lambda: NOW)

    def test_chart_only_message_keeps_market_evidence_and_schema_internal(self):
        namespace, hook = self.hook()
        payload = self.payload(); before = copy.deepcopy(payload)
        files = deliver_market_data_files(payload['context'], now=NOW)
        with patch('agent.native_data_files.prepare_data_files', side_effect=AssertionError('no CSV on new render')):
            result = hook(payload)
        self.assertEqual(payload, before)
        self.assertTrue(result.startswith(payload['prompt'] + '\n\n'))
        self.assertTrue(result.endswith('Acuan percakapan: ' + payload['marker']))
        self.assertNotIn('OUTPUT_JSON_SCHEMA', result)
        self.assertNotIn('CONTEXT_JSON:', result)
        self.assertIn('Lampiran: chart asli 1H/15M.', result)
        self.assertNotIn('CSV', result.upper())
        self.assertNotIn('private_user_setting', result)
        self.assertNotIn('risk_usdt', result)
        self.assertNotIn('private_fee_canary', result)
        self.assertNotIn('5.123', result)
        self.assertNotIn('ukuran posisi', result)
        self.assertIn('RISK REWARD minimal 1:2', result)
        self.assertIn('wick dan invalidasi', result)
        self.assertNotIn('"candles"', result)
        self.assertLess(len(result)-len(payload['prompt']),650)
        self.assertIs(namespace['user_prompt'], hook)
        self.assertTrue(hook.__harun_data_files_v1__)
        for file in files:
            self.assertNotIn(file['name'], result)
            self.assertEqual(file['closed_count'], 200)
            self.assertEqual(len(file['buffer'].decode().splitlines()), 201)

    def test_screening_formatter_retained_byte_for_byte(self):
        _, hook = self.hook(); payload = self.payload(); payload['context'] = None
        self.assertEqual(hook(payload), formatter(payload))

    def test_replacement_screening_keeps_exclusions_and_internal_payload_without_json_block(self):
        _, hook = self.hook()
        payload = self.payload()
        payload.update(prompt='pilihkan 2 coin pengganti yang bagus',
            output_schema={'required': ['symbols']}, context={
                'requested_count': 2, 'excluded_symbols': ['HYPEUSDT', 'TRXUSDT'],
                'replacement_instruction': 'Choose different coins.'})
        before = copy.deepcopy(payload)
        result=hook(payload)
        self.assertNotIn('OUTPUT_JSON_SCHEMA', result)
        self.assertIn('Kapasitas saat ini 2 coin', result)
        self.assertIn('TRXUSDT', result)
        self.assertEqual(payload, before)
        self.assertIn('HYPEUSDT', hook(payload))

    def test_new_screening_render_limits_exclusion_text_to_public_scope(self):
        _, hook = self.hook()
        for public in ([], ['TRXUSDT']):
            with self.subTest(public=public):
                payload = dict(self.payload(), prompt='pilihkan 2 coin pengganti yang bagus',
                    output_schema={'required':['symbols']}, context={
                        'requested_count':2, 'excluded_symbols':['HYPEUSDT','TRXUSDT'],
                        'public_excluded_symbols':public})
                original = copy.deepcopy(payload)
                result = final_json_prompt(payload,hook(payload))
                self.assertNotIn('HYPEUSDT',result)
                self.assertNotIn('jangan mengulang coin',result)
                self.assertNotIn('coin yang dikecualikan',result)
                self.assertEqual('TRXUSDT' in result,bool(public))
                self.assertEqual('posisi atau limit entry aktif' in result,bool(public))
                self.assertIn('"SYMBOLS"',result)
                self.assertEqual(payload,original)

    def test_non_screening_context_still_requires_actual_market_data(self):
        _, hook = self.hook()
        for schema in ({'required': ['symbols', 'side']}, {'required': 'symbols'}, {}):
            payload = self.payload()
            payload.update(output_schema=schema, context={
                'requested_count': 2, 'excluded_symbols': ['HYPEUSDT', 'TRXUSDT']})
            with self.assertRaises(NativeContextUnavailable):
                hook(payload)

    def test_actual_native_insertion_preserving_encoder_emits_full_canonical_projection(self):
        def native_encode(value):
            if isinstance(value, dict):
                return '{' + ','.join(json.dumps(key) + ':' + native_encode(item)
                    for key, item in value.items()) + '}'
            if isinstance(value, (list, tuple)):
                return '[' + ','.join(native_encode(item) for item in value) + ']'
            return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        def native_formatter(payload):
            return (payload['prompt'] + '\n\nCONTEXT_JSON:\n' + native_encode(payload['context'])
                + '\n\nOUTPUT_JSON_SCHEMA:\n' + native_encode(payload['output_schema'])
                + '\n\nWrite ' + payload['marker'] + ' exactly once on its own line.')
        _, hook = self.hook(native_formatter)
        payload = self.payload(); before = copy.deepcopy(payload)
        rendered = hook(payload)
        self.assertEqual(payload, before)
        self.assertTrue(rendered.startswith(payload['prompt'] + '\n\n'))
        self.assertNotIn('CONTEXT_JSON:', rendered)
        self.assertTrue(rendered.endswith('Acuan percakapan: ' + payload['marker']))
        self.assertNotIn('OUTPUT_JSON_SCHEMA', rendered)
        for file in deliver_market_data_files(payload['context'], now=NOW):
            self.assertNotIn(file['name'], rendered)
            self.assertEqual(len(file['buffer'].decode().splitlines()),201)
        self.assertLess(len(rendered)-len(payload['prompt']),650)

    def test_truncating_formatter_is_rejected(self):
        _, hook = self.hook(lambda payload: payload['prompt'])
        with self.assertRaisesRegex(ValueError, 'NATIVE_DATA_FILES_UNVERIFIED'):
            hook(self.payload())

    def test_private_budget_or_advisory_sizing_prompt_is_rejected_before_formatter(self):
        calls = []
        _, hook = self.hook(lambda payload: calls.append(payload) or formatter(payload))
        for text in ('Anggaran risiko 5 USDT.',
                     'Berikan rekomendasi ukuran posisi hanya sebagai bahan diskusi.'):
            payload = self.payload(); payload['prompt'] = text
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, 'PAYLOAD_UNVERIFIED'):
                hook(payload)
        self.assertEqual(calls, [])

    def test_legacy_insufficient_history_rejected_before_formatter(self):
        calls = []
        _, hook = self.hook(lambda p: calls.append(p) or formatter(p))
        payload = self.payload(); payload['context'] = native_context_200(count=100)
        with self.assertRaises(NativeContextUnavailable): hook(payload)
        self.assertEqual(calls, [])

    def test_native_formatter_identity_and_explicit_field_required(self):
        for ns, expected, key in (({}, formatter, 'context'),
                ({'user_prompt': formatter}, lambda p: '', 'context'),
                ({'user_prompt': formatter}, formatter, 'guessed_field')):
            with self.assertRaisesRegex(ValueError, 'CONFIGURATION_UNVERIFIED'):
                install(ns, expected_prompt=expected, context_key=key)

    def test_expired_or_mismatched_context_rejected(self):
        _, hook = self.hook()
        for mutation in (lambda p: p['context'].update(fetched_at=NOW - 181),
                         lambda p: p['context']['timeframes']['1h'].update(symbol='ETHUSDT')):
            payload = self.payload(); mutation(payload)
            with self.assertRaises(NativeContextUnavailable): hook(payload)


if __name__ == '__main__': unittest.main()
