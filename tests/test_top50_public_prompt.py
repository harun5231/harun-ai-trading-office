"""Native browser replay and fresh market materials, without external services."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import patch

from agent import native_pending_protocol as pending
from agent.native_browser_hook import _render_web_prompt, _store_new_composed_prompt
from agent.native_chart_prompt import install
from agent.native_daily_room import DailyRoom
from agent.native_data_files import (CONTEXT_SEPARATOR, FINAL_JSON_REQUEST_ENDING, SCHEMA_SEPARATOR,
    dated_pending_prompt, deliver_market_data_files, final_json_prompt)
from agent.native_prompt_composition import PromptCompositionCache, digest
from agent.neurobro_reply import (analysis_prompt_bound, archived_analysis_prompt, parse_reply_for_payload,
    public_analysis_prompt, ReplyIncomplete)
from tests.test_agent_closed_candles_200 import NOW, native_context_200
from tests.test_native_pending_protocol import INTENT, OPERATION
from worker.neuroapi import SETUP_SCHEMA_V4
from worker.top50_screening import ADVISORY_CSV_PROMPT, prompt


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def request(*, now=NOW, cycle=0, review=False):
    context = native_context_200(now)
    context['symbol'] = 'OUSDT'
    context['material_contract'] = 'OWNER_MATERIALS_V4'
    for series in context['timeframes'].values():
        series['symbol'] = 'OUSDT'
    day = datetime.fromtimestamp(now + 7*3600, timezone.utc).date()
    if review:
        operation = OPERATION
        schema = pending.review_schema('OUSDT')
        text = 'Apakah order OUSDT ini masih valid?'
        context['pending_review'] = dict(intent_ref=INTENT, symbol='OUSDT',
            entry_created_at=datetime.fromtimestamp(now-18001, timezone.utc).isoformat())
    else:
        operation = f'{day}:robot-v9:{cycle}:analysis-v9:OUSDT'
        schema = SETUP_SCHEMA_V4
        text = prompt('OUSDT')
    return dict(context=context, output_schema=schema, prompt=text, operation=operation,
        marker='HARUN_' + sha(operation)[:32])


def cache(root):
    native = ModuleType('native_public_fixture')
    def format_question(value):
        assert value['context'] is None
        return value['prompt'] + CONTEXT_SEPARATOR + 'null' + SCHEMA_SEPARATOR + value['marker']
    native.user_prompt = format_question
    install(native, expected_prompt=format_question, context_key='context', wall_clock=lambda: NOW + 2)
    return PromptCompositionCache(native, root)


class PublicRankedPromptTests(unittest.TestCase):
    def test_private_binding_survives_reopen_and_distinguishes_same_day_cycles(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            original = request()
            frozen = deepcopy(original)
            first = cache(root)
            text = _store_new_composed_prompt(first, original, 'Usulan lain', 'a' * 64)
            self.assertEqual(text, public_analysis_prompt(original))
            self.assertIn('Boleh sertakan TP sebagai rekomendasi jika tersedia.', text)
            self.assertNotRegex(text, r'(?i)Acuan|Referensi percakapan|HARUN_|1:2|Risk Manager')
            self.assertIn('Waktu data: ', text)
            self.assertIn('Lampiran: chart asli 1H/15M.', text)
            self.assertNotIn('CSV', text.upper())
            self.assertTrue(text.endswith(FINAL_JSON_REQUEST_ENDING))
            self.assertTrue(analysis_prompt_bound(original, text))
            self.assertTrue(archived_analysis_prompt(text, operation=original['operation']))
            self.assertEqual(original, frozen)
            self.assertEqual(first.read(original)['payload_sha256'], digest(frozen))
            self.assertEqual(first.read(original)['rendered_sha256'], sha(text))
            restarted = cache(root)
            self.assertEqual(restarted.native.user_prompt(original), text)
            self.assertEqual(_store_new_composed_prompt(restarted, original, 'Tidak boleh berubah', 'b' * 64), text)
            self.assertEqual(restarted.read(original)['model_request_id'], 'a' * 64)
            again = request(now=NOW + 0.001, cycle=3)
            other_text = _store_new_composed_prompt(restarted, again, again['prompt'], 'c' * 64)
            self.assertNotEqual(text, other_text)
            self.assertFalse(analysis_prompt_bound(again, text))
            self.assertFalse(analysis_prompt_bound(dict(original, marker=again['marker']), text))
            self.assertFalse(archived_analysis_prompt(text, operation=original['operation'] + 'X'))
            self.assertFalse(archived_analysis_prompt(text + ' '))
            binding = dict(marker=original['marker'], first_prompt_sha256=sha(text))
            self.assertTrue(DailyRoom.matches([dict(role='user', text=text)], [], binding, 'BOUND'))
            self.assertFalse(DailyRoom.matches([dict(role='user', text=other_text)], [], binding, 'BOUND'))

    def test_prior_public_template_stays_bound_only_to_its_original_payload(self):
        value = request()
        original = dict(value, prompt=ADVISORY_CSV_PROMPT.replace('[COIN]', 'OUSDT'))
        archived = public_analysis_prompt(original)
        current = public_analysis_prompt(value)
        self.assertIn('CSV masing-masing 200 candle tertutup', archived)
        self.assertTrue(archived_analysis_prompt(archived, operation=value['operation']))
        self.assertTrue(analysis_prompt_bound(original, archived))
        self.assertFalse(analysis_prompt_bound(value, archived))
        self.assertFalse(analysis_prompt_bound(original, current))
        self.assertFalse(archived_analysis_prompt(current.replace('15M.', '5M.')))

    def test_clarification_has_no_reference_or_ratio_and_retains_json_contract(self):
        with TemporaryDirectory() as directory:
            native = cache(Path(directory)).native
            value = dict(request(), prompt='Apakah SL di luar sapuan wick?')
            def final(body):
                return final_json_prompt(body, native.user_prompt(body),
                    entry_sl_followup=True, advisory_followup=True)
            followup = final(value)
            self.assertTrue(followup.startswith(value['prompt']))
            self.assertTrue(followup.endswith(FINAL_JSON_REQUEST_ENDING))
            self.assertIn('Lampiran: chart asli 1H/15M.', followup)
            self.assertNotIn('CSV', followup.upper())
            self.assertIn('COIN ("OUSDT"), ARAH, ENTRY, SL', followup)
            self.assertNotRegex(followup, r'(?i)\b(?:LONG|SHORT|HOLD)\b')
            self.assertNotRegex(followup, r'(?i)Acuan|HARUN_|1:2|Risk Manager|RISK REWARD')
            for extra in ('Acuan percakapan: 123', 'HARUN_123', 'RR 1:2'):
                with self.assertRaises(ValueError):
                    final(dict(value, prompt=value['prompt'] + ' ' + extra))

    def test_prior_csv_request_cannot_authorize_new_send_or_pending_draft(self):
        with TemporaryDirectory() as directory:
            value = request()
            old = dict(value, prompt=ADVISORY_CSV_PROMPT.replace('[COIN]', 'OUSDT'))
            saved = cache(Path(directory))
            archived = _store_new_composed_prompt(saved, old, old['prompt'], 'e' * 64)
            self.assertTrue(analysis_prompt_bound(old, archived))
            self.assertEqual(saved.native.user_prompt(old), archived)
            with self.assertRaisesRegex(ValueError, 'NATIVE_WEB_PROMPT_POLICY_REFUSED'):
                _render_web_prompt(saved.native, old)
            pending_body = request(review=True)
            new = _store_new_composed_prompt(saved, pending_body, 'Apakah csv sudah ada?', 'd' * 64)
            self.assertNotIn('CSV', new.upper())
            self.assertIn('Gunakan hanya chart 1H dan 15M', new)
            self.assertTrue(dated_pending_prompt(new, pending_body))
            self.assertEqual(_render_web_prompt(saved.native, pending_body), new)

    def test_new_terra_instructions_and_sealed_advisory_recovery(self):
        from agent.llm import OpenAIDialogue
        existing = ADVISORY_CSV_PROMPT.replace('[COIN]', 'OUSDT')
        self.assertEqual(sha(OpenAIDialogue.instructions('COMPOSE_ANALYSIS', existing)),
            '80afb115dd880b64a51125af6e0df9f97ac84d2423b2c8c299f040050603ea10')
        for phase in ('COMPOSE_ANALYSIS', 'ANALYSIS'):
            instructions = OpenAIDialogue.instructions(phase, prompt('OUSDT'))
            self.assertNotIn('CSV', instructions.upper())
            self.assertIn('dua chart Binance Futures USDT 1H dan 15M', instructions)

    def test_one_letter_base_has_exact_closed_candle_files_and_advisory_tp(self):
        body = request()
        files = deliver_market_data_files(body['context'], now=NOW)
        self.assertEqual({row['timeframe'] for row in files}, {'1h', '15m'})
        for file in files:
            self.assertEqual(file['symbol'], 'OUSDT')
            rows = file['buffer'].decode().splitlines()[1:]
            self.assertEqual(len(rows), 200)
            self.assertLess(int(rows[-1].split(',')[-1]), body['context']['server_time'])
        decision = dict(COIN='OUSDT', ARAH='LONG', ENTRY='100', SL='95')
        for setup in (decision, dict(decision, TP='107')):
            parsed = parse_reply_for_payload(json.dumps(setup), body)
            self.assertEqual((parsed['symbol'], parsed['limit_entry'], parsed['stop_loss']), ('OUSDT', 100, 95))
        with self.assertRaises(ReplyIncomplete):
            parse_reply_for_payload(json.dumps(dict(decision, COIN='USDT')), body)

    def test_rejected_limit_draft_uses_only_bound_worker_question_once(self):
        for token in ('Rasio 1:2', 'Acuan percakapan', 'Referensi percakapan'):
            with self.subTest(token=token), TemporaryDirectory() as directory:
                root = Path(directory)
                body = request(review=True)
                source = body['prompt']
                first = cache(root)
                text = _store_new_composed_prompt(first, body, token+' masih berlaku?', 'b'*64)
                self.assertTrue(text.startswith(source+'\n\n'))
                self.assertTrue(dated_pending_prompt(text, body))
                self.assertNotIn(token, text)
                self.assertEqual(text.count(FINAL_JSON_REQUEST_ENDING), 1)
                self.assertEqual(text.count('Lampiran: chart asli 1H/15M.'), 1)
                self.assertEqual(_store_new_composed_prompt(cache(root), body,
                    'Pertanyaan lain?', 'b'*64), text)
                self.assertEqual(body['prompt'], source)

    def test_limit_fallback_does_not_repair_bad_binding_or_private_source(self):
        with TemporaryDirectory() as directory:
            body = request(review=True)
            draft = dict(body, prompt='Apakah rasio 1:2 masih sesuai?')
            rendered = cache(Path(directory)).original(draft)
            for bad in (rendered.replace('OUSDT —', 'BTCUSDT —'),
                        rendered.replace('1H/15M', '4H'), rendered.replace(body['marker'], '')):
                with self.assertRaises(ValueError):
                    final_json_prompt(body, bad)
            with self.assertRaises(ValueError):
                final_json_prompt(dict(body, prompt='Referensi percakapan privat OUSDT'), rendered)
            for question in ('Bagaimana BTCUSDT?', 'Cek CSV OUSDT', draft['prompt']):
                with self.assertRaises(ValueError):
                    final_json_prompt(dict(body, prompt=question), rendered)
            clean = dict(body, prompt='Bagaimana struktur OUSDT saat ini?')
            self.assertTrue(final_json_prompt(body, cache(Path(directory)).original(clean))
                            .startswith(clean['prompt']))

    def test_native_pending_review_private_marker_and_matching_schema(self):
        pending_body = request(review=True)
        with patch('agent.native_pending_protocol.time.time', return_value=NOW):
            self.assertTrue(pending.is_pending_browser_request(pending_body))
            self.assertFalse(pending.is_pending_browser_request(dict(pending_body,
                output_schema=pending.REVIEW_SCHEMA)))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = cache(root)
            public = _store_new_composed_prompt(first, pending_body, pending_body['prompt'], 'e' * 64)
            self.assertTrue(dated_pending_prompt(public, pending_body))
            self.assertIn('Lampiran: chart asli 1H/15M.', public)
            self.assertNotIn('CSV', public.upper())
            historical = public.replace('1H/15M.', '1H/15M dan CSV masing-masing 200 candle tertutup.')
            self.assertTrue(dated_pending_prompt(historical, pending_body))
            self.assertFalse(dated_pending_prompt(public, request(review=True, now=NOW+1)))
            self.assertIn('"COIN":"OUSDT","KEPUTUSAN":"TAHAN/BATALKAN"', public)
            self.assertNotRegex(public, r'(?i)Acuan|HARUN_|1:2|Risk Manager')
            self.assertEqual(cache(root).native.user_prompt(pending_body), public)
            self.assertTrue(DailyRoom.matches([dict(role='user', text=public)], [],
                dict(marker=pending_body['marker'], first_prompt_sha256=sha(public)), 'BOUND'))
            other = dict(request(review=True, now=NOW+1), prompt='Apakah levelnya masih berlaku?')
            followup = final_json_prompt(other, first.native.user_prompt(other))
            self.assertTrue(dated_pending_prompt(followup, other))
            self.assertTrue(followup.startswith(other['prompt']))
            self.assertTrue(followup.endswith(FINAL_JSON_REQUEST_ENDING))
            self.assertIn('Lampiran: chart asli 1H/15M.', followup)
            self.assertNotIn('CSV', followup.upper())
            self.assertNotIn('HARUN_', followup)
