import copy
import hashlib
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace, ModuleType
import unittest
import textwrap
from contextlib import contextmanager
from unittest.mock import Mock

from agent import dialogue_service as service
from agent.native_prompt_composition import PromptCompositionCache
from agent.neurobro_reply import (ReplyIncomplete, parse_analysis_reply,
    parse_pending_reply, parse_screening_reply, parse_reply_for_payload, attributed_symbols)


class PerCoinReplyTests(unittest.TestCase):
    def test_author_final_short_json_keeps_original_levels_and_transport_precision(self):
        reply = ('```json\n{"COIN":"ETHUSDT","ARAH":"SHORT",'
            '"ENTRY":2248,"TP":2188,"SL":2265}\n```')
        parsed = parse_analysis_reply(reply, 'ETHUSDT')
        self.assertEqual((parsed['side'], parsed['limit_entry'], parsed['take_profit'],
            parsed['stop_loss']), ('SHORT', '2248', '2188', '2265'))
        self.assertAlmostEqual(parsed['risk_reward'], 60/17)
        from worker.neuroapi import SETUP_SCHEMA_V4
        projected = parse_reply_for_payload(reply,
            {'output_schema': SETUP_SCHEMA_V4, 'context': {'symbol': 'ETHUSDT'}})
        self.assertEqual(projected['limit_entry'], 2248)
        self.assertEqual(projected['stop_loss'], 2265)

    def test_final_json_supersedes_older_scenario_only_with_explicit_final_heading(self):
        summary = '{"COIN":"LINKUSDT","ARAH":"LONG","ENTRY":17.25,"TP":18,"SL":17}'
        prefix = 'Jika breakout terjadi, skenario lama belum aktif.\nCOIN: LINKUSDT\nARAH: HOLD\n'
        self.assertEqual(parse_analysis_reply(prefix + '\n### Ringkasan akhir:\n' + summary,
            'LINKUSDT')['limit_entry'], '17.25')
        with self.assertRaises(ReplyIncomplete):
            parse_analysis_reply('COIN: LINKUSDT\nARAH: LONG\nJika breakout terjadi.\n'
                + summary, 'LINKUSDT')
        hold = '{"coin":"LINKUSDT","arah":"HOLD","entry":null,"tp":null,"sl":null}'
        self.assertEqual(parse_analysis_reply(hold, 'LINKUSDT')['side'], 'HOLD')

    def test_final_json_refuses_unreadable_input_foreign_coin_and_invented_defaults(self):
        base = '{"COIN":"LINKUSDT","ARAH":"LONG","ENTRY":17.25,"TP":18,"SL":17}'
        invalid = (base.replace('LINKUSDT', 'ETHUSDT'), base.replace('"SL":17', '"SL":null'),
            base.replace('"SL":17', '"SL":true'), base.replace('"SL":17', '"SL":NaN'),
            base.replace('"SL":17', '"SL":17,"SL":16'),
            base.replace('"SL":17', '"SL":17,"condition":"jika breakout"'),
            base.replace('"SL":17', '"SL":"17\\nENTRY:18"'),
            base.replace('LINKUSDT', 'LINKUSDT\\nARAH:HOLD'),
            base.replace('"LONG"', '"HOLD"'), base.replace('"TP":18', '"TP":16'),
            'Screenshot belum terbaca.\nRingkasan akhir:\n' + base)
        for reply in invalid:
            with self.subTest(reply=reply), self.assertRaises(ReplyIncomplete):
                parse_analysis_reply(reply, 'LINKUSDT')

    def test_actual_sc3_named_selection_list_preserves_explicit_market_hold(self):
        from agent.neurobro_reply import screening_market_hold
        reply = (Path(__file__).parent / 'fixtures/neurobro_sc3_named_hold_20261106.txt').read_text()
        self.assertEqual(hashlib.sha256(reply.encode()).hexdigest(),
            '5ff1cca55de13955513e806908f660fdcaaa9a281ba6a620246fda9090f8481f')
        selected = ['ARBUSDT', 'ZECUSDT']
        self.assertEqual(parse_screening_reply(reply), {'symbols': selected})
        self.assertTrue(screening_market_hold(reply, selected))
        self.assertTrue(screening_market_hold(reply.replace('COIN PILIHAN:', 'COIN YANG DIPILIH:'), selected))
        self.assertFalse(screening_market_hold(reply.replace('ZECUSDT Perpetual - HOLD',
            'ZECUSDT Perpetual - LONG'), selected))
        self.assertFalse(screening_market_hold(reply.replace('HOLD,', 'pantau,'), selected))
        for invalid in (
                'Jika ada breakout, gunakan daftar ini.\n\nCOIN PILIHAN:\nARBUSDT Perpetual - HOLD',
                'COIN PILIHAN:\nARBUSDT Perpetual - HOLD dibanding ZECUSDT',
                'COIN PILIHAN:\nARBUSDT Perpetual - HOLD atau ZECUSDT',
                'COIN PILIHAN:\nARBUSDT Perpetual - HOLD\nARBUSDT Perpetual - HOLD',
                'COIN PILIHAN:\nARBUSDT Perpetual - HOLD\n\nCatatan\nZECUSDT Perpetual - HOLD',
                'COIN PILIHAN:\nARB: ZECUSDT Perpetual - HOLD',
                'COIN PILIHAN:\nARBUSDT Perpetual - HOLD jika breakout'):
            with self.subTest(reply=invalid), self.assertRaises(ReplyIncomplete):
                parse_screening_reply(invalid)
        self.assertFalse(screening_market_hold('Data chart belum terbaca.\n' + reply, selected))

    def test_actual_near_inline_tp_rr_annotation_keeps_prices_and_calculates_ratio(self):
        reply = (Path(__file__).parent / 'fixtures/neurobro_near_inline_rr_setup_20261106.txt').read_text()
        self.assertEqual(hashlib.sha256(reply.encode()).hexdigest(),
            '2158c656f4ae9effe8c85beb4d64cfe072f97d180afdf2697e412002dc31c135')
        parsed = parse_analysis_reply(reply, 'NEARUSDT')
        self.assertEqual((parsed['side'], parsed['limit_entry'], parsed['take_profit'], parsed['stop_loss']),
            ('SHORT', '3.770', '3.590', '3.835'))
        self.assertAlmostEqual(parsed['risk_reward'], .180 / .065)
        self.assertNotEqual(parsed['risk_reward'], 2.38)
        from worker.neuroapi import SETUP_SCHEMA_V4
        output = parse_reply_for_payload(reply,
            {'output_schema': SETUP_SCHEMA_V4, 'context': {'symbol': 'NEARUSDT'}})
        self.assertEqual((output['limit_entry'], output['take_profit'], output['stop_loss']),
            (3.770, 3.590, 3.835))

    def test_inline_rr_annotation_never_discards_ambiguous_price_or_setup_content(self):
        base = 'COIN: NEARUSDT Perpetual ARAH: SHORT ENTRY: $3.770 TP: $3.590 - R:R bersih 2.38:1 SL: $3.835'
        invalid = (
            base.replace('2.38:1', '2.38:1 3.600'),
            base.replace('2.38:1', '2.38:1 estimasi'),
            base.replace('$3.590 -', '$3.590-$3.600 -'),
            base.replace('$3.590 -', '$3.590 / $3.600 -'),
            base.replace('$3.590 -', '$3.590 atau 3.600 -'),
            base.replace(' SL:', ' TP: $3.580 SL:'),
            base + ' TP: $3.580',
            base + ' COIN: BCHUSDT ARAH: SHORT',
            base.replace('ARAH: SHORT', 'ARAH: SHORT jika retest entry'),
            base.replace('R:R bersih', 'rasio bersih'),
            base.replace('R:R bersih', 'R:R bersih setelah biaya'),
        )
        for reply in invalid:
            with self.subTest(reply=reply), self.assertRaises(ReplyIncomplete):
                parse_analysis_reply(reply, 'NEARUSDT')
        # Existing newline and pipe boundaries already separate metadata; they
        # remain valid without changing the strict price parser.
        for reply in (
                base.replace(' SL:', '\nSL:'),
                'COIN: NEARUSDT | SHORT | ENTRY: $3.770 | TP: $3.590 | R:R bersih 2.38:1 | SL: $3.835'):
            with self.subTest(reply=reply):
                parsed = parse_analysis_reply(reply, 'NEARUSDT')
                self.assertEqual((parsed['limit_entry'], parsed['take_profit'], parsed['stop_loss']),
                    ('3.770', '3.590', '3.835'))

    def test_actual_sui_space_labelled_pipe_setup_keeps_original_entry_sl_and_gross_rr(self):
        reply = (Path(__file__).parent / 'fixtures/neurobro_sui_pipe_setup_20261106.txt').read_text()
        self.assertEqual(hashlib.sha256(reply.encode()).hexdigest(),
            '95d8ecac519801cee81850b82e624418b7920e79a779c067dec4f06a83f891aa')
        self.assertIn('R:R neto 1.67:1', reply)
        parsed = parse_analysis_reply(reply, 'SUIUSDT')
        self.assertEqual((parsed['side'], parsed['limit_entry'], parsed['take_profit'], parsed['stop_loss']),
            ('SHORT', '0.860', '0.832', '0.874'))
        self.assertEqual(parsed['risk_reward'], 2.0)
        from worker.neuroapi import SETUP_SCHEMA_V4
        output = parse_reply_for_payload(reply,
            {'output_schema': SETUP_SCHEMA_V4, 'context': {'symbol': 'SUIUSDT'}})
        self.assertEqual(output, dict(symbol='SUIUSDT', side='SHORT', limit_entry=.860,
            take_profit=.832, stop_loss=.874, risk_reward=2))

    def test_space_labelled_pipe_setup_keeps_whole_block_ambiguity_and_material_guards(self):
        base = 'Ringkasan: COIN $SUIUSDT | SHORT | ENTRY 0.860 | TP 0.832 | SL 0.874 | R:R 1:2'
        replies = (
            'ENTRY: 0.861\n' + base,
            'ARAH: LONG\n' + base,
            'Chart belum terbaca.\n' + base,
            'Jika harga breakdown, pertimbangkan berikut.\n' + base,
            base.replace('ENTRY 0.860', 'ENTRY 0.860-0.862'),
            base + ' | TP 0.830',
            base.replace('SUIUSDT', 'AVAXUSDT'),
            base + ' | Pembanding AVAXUSDT',
            # Ordinary prose or unqualified numeric cells gain no authority.
            'ARAH: SHORT\nSUIUSDT | ENTRY 0.860 | TP 0.832 | SL 0.874',
        )
        for reply in replies:
            with self.subTest(reply=reply), self.assertRaises(ReplyIncomplete):
                parse_analysis_reply(reply, 'SUIUSDT')

    def test_pipe_level_spaces_do_not_change_existing_colon_equal_or_per_coin_formats(self):
        parsed = parse_analysis_reply('COIN: SUIUSDT | SHORT | ENTRY : 0.860 | TP=0.832 | SL 0.874', 'SUIUSDT')
        self.assertEqual((parsed['limit_entry'], parsed['take_profit'], parsed['stop_loss']), ('0.860', '0.832', '0.874'))
        reply = ('COIN: SUIUSDT\nARAH: SHORT\nENTRY: 0.860\nTP: 0.832\nSL: 0.874\n'
            'COIN: AVAXUSDT\nARAH: HOLD')
        self.assertEqual(parse_analysis_reply(reply, 'SUIUSDT')['side'], 'SHORT')
        self.assertEqual(parse_analysis_reply(reply, 'AVAXUSDT')['side'], 'HOLD')

    def test_actual_flattened_xrp_summary_retains_explicit_hold(self):
        reply = (Path(__file__).parent / 'fixtures/neurobro_xrp_flattened_hold_20261105.txt').read_text()
        self.assertEqual(hashlib.sha256(reply.encode()).hexdigest(),
            '20d4636e2788551de99101f510d2a90cf863d47cf0b648c1d01c082baa5c38a1')
        from worker.neuroapi import SETUP_SCHEMA_V4
        result = parse_reply_for_payload(reply,
            {'output_schema': SETUP_SCHEMA_V4, 'context': {'symbol': 'XRPUSDT'}})
        self.assertEqual((result['symbol'], result['side']), ('XRPUSDT', 'HOLD'))
        self.assertTrue(all(value is None for key, value in result.items() if key not in ('symbol', 'side')))

    def test_inline_prices_require_explicit_unique_fields_for_the_same_coin(self):
        for direction, target, stop in (('LONG', '3', '0.5'), ('SHORT', '0.5', '3')):
            with self.subTest(direction=direction):
                result = parse_analysis_reply('COIN: XRPUSDT Perpetual ARAH: ' + direction
                    + ' ENTRY: 1 TP: ' + target + ' SL: ' + stop, 'XRPUSDT')
                self.assertEqual((result['side'], result['limit_entry']), (direction, '1'))
        replies = (
            'COIN: XRPUSDT Perpetual ARAH: LONG ENTRY: 1 TP: 3 SL: 0.5 TP: 4',
            'COIN: XRPUSDT Perpetual ARAH: LONG ENTRY: 1-2 TP: 3 SL: 0.5',
            'COIN: XRPUSDT Perpetual ARAH: LONG ENTRY - 1 TP - 3 SL - 0.5',
            'Saya membahas COIN: XRPUSDT Perpetual ARAH: LONG ENTRY: 1 TP: 3 SL: 0.5')
        for reply in replies:
            with self.subTest(reply=reply), self.assertRaises(ReplyIncomplete):
                parse_analysis_reply(reply, 'XRPUSDT')

    def test_inline_summary_preserves_technical_coin_conflict_and_conditional_guards(self):
        base = 'COIN: XRPUSDT Perpetual ARAH: HOLD ENTRY: Tidak ditetapkan TP: Tidak ditetapkan SL: Tidak ditetapkan'
        for reply in (base.replace('XRPUSDT', 'AAVEUSDT'), base + ' ARAH: LONG',
                base + ' COIN: AAVEUSDT ARAH: HOLD',
                'COIN: XRPUSDT Perpetual ARAH: HOLD karena chart belum terbaca.'):
            with self.subTest(reply=reply), self.assertRaises(ReplyIncomplete):
                parse_analysis_reply(reply, 'XRPUSDT')
        with self.assertRaisesRegex(ReplyIncomplete, 'SETUP_CONDITIONAL'):
            parse_analysis_reply('COIN: XRPUSDT Perpetual ARAH: LONG ENTRY: 1 TP: 3 SL: 0.5\nJika breakout terjadi.', 'XRPUSDT')
        with self.assertRaisesRegex(ReplyIncomplete, 'INPUT_UNREADABLE'):
            parse_analysis_reply('Chart belum terbaca.\n' + base, 'XRPUSDT')

    def test_actual_readable_doge_hold_uses_natural_coin_whitespace_summary(self):
        reply = (Path(__file__).parent / 'fixtures/neurobro_doge_clear_hold_20261105.txt').read_text()
        self.assertEqual(hashlib.sha256(reply.encode()).hexdigest(),
            '2f867a746727a1fc370821e83dddfe1b86a4d657a041fad2fb4ad6be9ebb1250')
        from worker.neuroapi import SETUP_SCHEMA_V4
        result = parse_reply_for_payload(reply,
            {'output_schema': SETUP_SCHEMA_V4, 'context': {'symbol': 'DOGEUSDT'}})
        self.assertEqual((result['symbol'], result['side']), ('DOGEUSDT', 'HOLD'))
        self.assertTrue(all(value is None for key, value in result.items() if key not in ('symbol', 'side')))

    def test_actual_aave_visual_count_caveats_preserve_author_market_hold(self):
        saved = json.loads((Path(__file__).parent /
            'fixtures/neurobro_aave_visual_count_hold_20261106.json').read_text())
        expected = ('b6ed9db75bbfe757cf09d710b10b6007ed25baf3422a2b42b10b1930864cda26',
            'd2e029037850057de89604fec797e6e990457dbcc3851fd67a1a5f9e7288ab9a',
            '4e91f96333707f8ebf284bef20c1efbabb30842eaaedec78091738fdc49a3eb0')
        from worker.neuroapi import SETUP_SCHEMA_V4
        for row, digest in zip(saved['cases'], expected, strict=True):
            with self.subTest(name=row['name']):
                self.assertEqual(hashlib.sha256(row['reply'].encode()).hexdigest(), digest)
                self.assertEqual(row['reply_sha256'], digest)
                result = parse_reply_for_payload(row['reply'],
                    {'output_schema': SETUP_SCHEMA_V4, 'context': {'symbol': 'AAVEUSDT'}})
                self.assertEqual(result, dict(symbol='AAVEUSDT', side='HOLD',
                    limit_entry=None, take_profit=None, stop_loss=None, risk_reward=None))

    def test_visual_count_proof_caveat_does_not_hide_actual_material_problems(self):
        base = ('COIN: LINKUSDT\nScreenshot menunjukkan candlestick dan timeframe, '
            'tetapi tidak membuktikan seluruh 200 candle tertutup terlihat.\n'
            'RINGKASAN COIN: LINKUSDT ARAH: HOLD ENTRY: - TP: - SL: -')
        for count in ('100', '200', '400'):
            self.assertEqual(parse_analysis_reply(base.replace('200', count), 'LINKUSDT')['side'], 'HOLD')
        for complaint in (
                'Screenshot belum terbaca.', 'Saya tidak menerima lampiran chart.',
                'Data CSV kurang lengkap.', 'Tidak ada screenshot 1H.',
                'Screenshot salah timeframe.', 'Gambar berbeda simbol.',
                'Data CSV tidak konsisten karena candle terakhir masih berjalan.',
                'Screenshot tidak membuktikan seluruh harga terbaca.',
                'Screenshot tidak dapat membuktikan bahwa data chart terbaca.',
                'Screenshot tidak membuktikan 200 angka harga terbaca.',
                'Screenshot tidak membuktikan 200 candle tertutup terlihat; gambar belum terbaca.'):
            with self.subTest(complaint=complaint), self.assertRaisesRegex(ReplyIncomplete, 'INPUT_UNREADABLE'):
                parse_analysis_reply(base + '\n' + complaint, 'LINKUSDT')

    def test_ringkasan_coin_inline_heading_keeps_fields_and_rejects_conflicts(self):
        base = 'RINGKASAN COIN: $LINKUSDT ARAH: LONG ENTRY: 17.25 TP: 17.70 SL: 17.00'
        result = parse_analysis_reply(base, 'LINKUSDT')
        self.assertEqual((result['side'], result['limit_entry'], result['take_profit'], result['stop_loss']),
            ('LONG', '17.25', '17.70', '17.00'))
        for reply in (base.replace('LINKUSDT', 'AAVEUSDT'), base + ' ARAH: HOLD',
                base + '\nRINGKASAN COIN: LINKUSDT ARAH: HOLD ENTRY: - TP: - SL: -',
                base + ' COIN: AAVEUSDT ARAH: HOLD', base.replace('TP: 17.70', 'TP: 17.70-18.00'),
                'Saya menyebut ' + base, 'Chart belum terbaca.\n' + base,
                'Chart belum terbaca.\n' + base.replace('RINGKASAN COIN:', 'Ringkasan akhir: COIN:')):
            with self.subTest(reply=reply), self.assertRaises(ReplyIncomplete):
                parse_analysis_reply(reply, 'LINKUSDT')
        with self.assertRaisesRegex(ReplyIncomplete, 'SETUP_CONDITIONAL'):
            parse_analysis_reply(base + '\nJika breakout terkonfirmasi.', 'LINKUSDT')

    def test_actual_technical_doge_footer_cannot_hide_unreadable_material(self):
        reply = (Path(__file__).parent / 'fixtures/neurobro_doge_technical_hold_20261105.txt').read_text()
        with self.assertRaisesRegex(ReplyIncomplete, 'INPUT_UNREADABLE'):
            parse_analysis_reply(reply, 'DOGEUSDT')
        with self.assertRaisesRegex(ReplyIncomplete, 'INPUT_UNREADABLE'):
            parse_analysis_reply('Chart belum terbaca.\nCOIN DOGEUSDT\nARAH: HOLD', 'DOGEUSDT')

    def test_whitespace_coin_headers_preserve_separate_long_and_hold_blocks(self):
        reply = ('COIN LINKUSDT\nARAH: LONG\nENTRY: 17.25\nTP: 17.70\nSL: 17.00\n'
            'COIN AAVEUSDT\nARAH: HOLD\nStruktur belum mendukung entry.')
        self.assertEqual(parse_analysis_reply(reply, 'LINKUSDT')['limit_entry'], '17.25')
        self.assertEqual(parse_analysis_reply(reply, 'AAVEUSDT')['side'], 'HOLD')
        for delimiter in (':', '=', ' ', '\t'):
            with self.subTest(delimiter=delimiter):
                self.assertEqual(parse_analysis_reply('Ringkasan: COIN' + delimiter
                    + 'DOGEUSDT | HOLD | ENTRY - | TP - | SL -', 'DOGEUSDT')['side'], 'HOLD')

    def test_whitespace_summary_keeps_foreign_money_ambiguity_and_price_guards(self):
        for reply in ('Ringkasan: COIN DOGEUSDT | HOLD | LONG | ENTRY -',
                'Ringkasan: COIN AAVEUSDT | HOLD | ENTRY -',
                'Risiko 2.50 USDT, notional 169 USDT.\nHOLD',
                'Ringkasan: COIN DOGEUSDT | LONG | ENTRY - 1 | TP - 3 | SL - 0.5'):
            with self.subTest(reply=reply), self.assertRaises(ReplyIncomplete):
                parse_analysis_reply(reply, 'DOGEUSDT')
        conditional = 'Jika breakout terjadi, pertimbangkan setup.\nRingkasan: COIN DOGEUSDT | LONG | ENTRY: 1 | TP: 3 | SL: 0.5'
        with self.assertRaisesRegex(ReplyIncomplete, 'SETUP_CONDITIONAL'):
            parse_analysis_reply(conditional, 'DOGEUSDT')

    def test_link_long_and_aave_hold_are_separate_current_decisions(self):
        reply = ('Ringkasan akhir\nCOIN: LINKUSDT\nARAH: LONG\nENTRY: 17.25\n'
            'TP: 17.70\nSL: 17.00\n\nCOIN: AAVEUSDT\nARAH: HOLD\n'
            'Struktur belum jelas; tunggu konfirmasi pasar.')
        link = parse_analysis_reply(reply, 'LINKUSDT')
        self.assertEqual((link['side'], link['limit_entry'], link['take_profit']),
            ('LONG', '17.25', '17.70'))
        self.assertEqual(link['risk_reward'], 1.8)
        aave = parse_analysis_reply(reply, 'AAVEUSDT')
        self.assertEqual(aave['side'], 'HOLD')
        self.assertTrue(all(aave[key] is None for key in
            ('entry_price', 'limit_entry', 'take_profit', 'stop_loss', 'risk_reward')))

    def test_actual_rune_final_hold_ignores_usdt_amounts_and_future_discussion(self):
        reply = (Path(__file__).parent / 'fixtures/neurobro_rune_final_hold_20261105.txt').read_text()
        self.assertEqual(hashlib.sha256(reply.encode()).hexdigest(),
            'd3d14cedbb31628f3077c386b3b1bb61d5da0fd24cf68ce27fde93b52cf9799a')
        self.assertEqual(attributed_symbols(reply), {'RUNEUSDT'})
        result = parse_analysis_reply(reply, 'RUNEUSDT')
        self.assertEqual(result['side'], 'HOLD')
        self.assertTrue(all(value is None for key, value in result.items() if key not in ('symbol', 'side')))
        from worker.neuroapi import SETUP_SCHEMA_V4
        parsed = parse_reply_for_payload(reply,
            {'output_schema': SETUP_SCHEMA_V4, 'context': {'symbol': 'RUNEUSDT'}})
        self.assertEqual(parsed['side'], 'HOLD')
        self.assertIsNone(parsed['limit_entry'])

    def test_money_amounts_never_bind_a_coin_but_real_prefixed_symbols_and_coin_labels_do(self):
        self.assertEqual(attributed_symbols('Risiko 2.50 USDT, notional 169 USDT.'), set())
        self.assertEqual(attributed_symbols('1000PEPEUSDT dan 1INCHUSDT.'),
            {'1000PEPEUSDT', '1INCHUSDT'})
        self.assertEqual(parse_analysis_reply('COIN: 169USDT\nARAH: HOLD', '169USDT')['side'], 'HOLD')
        self.assertEqual(parse_analysis_reply('Ringkasan: COIN: 169USDT | HOLD | ENTRY: —',
            '169USDT')['side'], 'HOLD')
        with self.assertRaisesRegex(ReplyIncomplete, 'COIN_UNVERIFIED'):
            parse_analysis_reply('Risiko 2.50 USDT, notional 169 USDT.\nHOLD', '169USDT')

    def test_bare_summary_direction_remains_coin_bound_unambiguous_and_input_checked(self):
        base = 'Ringkasan: COIN: $RUNEUSDT | HOLD | ENTRY: — | TP: — | SL: —'
        self.assertEqual(parse_analysis_reply(base, 'RUNEUSDT')['side'], 'HOLD')
        for reply, reason in ((base.replace('RUNEUSDT', 'TIAUSDT'), 'COIN_UNVERIFIED'),
                ('RUNEUSDT dibanding TIAUSDT.\n' + base, 'COIN_UNVERIFIED'),
                ('Chart belum terbaca.\n' + base, 'INPUT_UNREADABLE'),
                ('Keputusan: LONG\n' + base, 'DECISION_CONFLICT'),
                ('Ringkasan: COIN: $RUNEUSDT | HOLD | LONG | ENTRY: —', 'DECISION_CONFLICT')):
            with self.subTest(reply=reply), self.assertRaisesRegex(ReplyIncomplete, reason):
                parse_analysis_reply(reply, 'RUNEUSDT')

    def test_conditional_future_long_is_never_an_active_pipe_summary_entry(self):
        reply = ('Jika breakout terkonfirmasi, pertimbangkan LONG.\n'
            'Ringkasan: COIN: $RUNEUSDT | LONG | ENTRY: 1 | TP: 3 | SL: 0.5')
        with self.assertRaisesRegex(ReplyIncomplete, 'SETUP_CONDITIONAL'):
            parse_analysis_reply(reply, 'RUNEUSDT')

    def test_explicit_final_summary_supersedes_old_card_without_old_levels(self):
        reply = ('COIN: LINKUSDT\nARAH: HOLD\nKartu lama.\n\n'
            '### Ringkasan akhir\nCOIN: LINKUSDT\nARAH: SHORT\n'
            'ENTRY: 17.25\nTP: 16.80\nSL: 17.50')
        result = parse_analysis_reply(reply, 'LINKUSDT')
        self.assertEqual((result['side'], result['take_profit']), ('SHORT', '16.80'))
        with self.assertRaises(ReplyIncomplete):
            parse_analysis_reply(reply.replace('### Ringkasan akhir', 'Catatan berikutnya'), 'LINKUSDT')

    def test_markdown_coin_headings_keep_link_long_and_aave_hold_separate(self):
        reply = ('### LINK/USDT — LONG\nENTRY: 17.25\nTP: 17.70\nSL: 17.00\n'
            '### AAVEUSDT — HOLD\nStruktur pasar belum mendukung entry.')
        self.assertEqual(parse_analysis_reply(reply, 'LINKUSDT')['side'], 'LONG')
        self.assertEqual(parse_analysis_reply(reply, 'AAVEUSDT')['side'], 'HOLD')

    def test_same_coin_final_answer_does_not_need_to_repeat_its_header(self):
        reply = ('COIN: LINKUSDT\nARAH: HOLD\nSkenario lama jika struktur berubah.\n'
            'Keputusan akhir: LONG\nENTRY: 17.25\nTP: 17.70\nSL: 17.00')
        self.assertEqual(parse_analysis_reply(reply, 'LINKUSDT')['side'], 'LONG')

    def test_unreadable_input_hold_is_not_a_market_hold(self):
        for reason in ('Screenshot belum terbaca.', 'Saya tidak menerima lampiran chart.',
                       'Data CSV kurang lengkap.'):
            with self.subTest(reason=reason), self.assertRaisesRegex(ReplyIncomplete, 'INPUT_UNREADABLE'):
                parse_analysis_reply('COIN: LINKUSDT\nARAH: HOLD\n' + reason, 'LINKUSDT')

    def test_conditional_ranges_multiple_targets_and_foreign_coin_need_clarification(self):
        base = 'COIN: LINKUSDT\nARAH: LONG\nENTRY: 17.25\nTP: 17.70\nSL: 17.00'
        replies = (base + '\nJika breakout valid, skenario ini berlaku.',
            base.replace('17.25', '17.25-17.30'), base + '\nTP: 18.00',
            base.replace('LINKUSDT', 'AAVEUSDT'))
        for reply in replies:
            with self.subTest(reply=reply), self.assertRaises(ReplyIncomplete):
                parse_analysis_reply(reply, 'LINKUSDT')

    def test_decimal_comma_is_read_only_when_unambiguous(self):
        result = parse_analysis_reply('COIN: LINKUSDT\nARAH: LONG\nENTRY: 17,25\n'
            'TP: 17,70\nSL: 17,00', 'LINKUSDT')
        self.assertEqual(result['limit_entry'], '17.25')
        with self.assertRaisesRegex(ReplyIncomplete, 'LEVEL_AMBIGUOUS'):
            parse_analysis_reply('COIN: LINKUSDT\nARAH: LONG\nENTRY: 1,234\n'
                'TP: 2\nSL: 1', 'LINKUSDT')

    def test_explicit_usdt_price_units_do_not_require_a_programming_format(self):
        result = parse_analysis_reply('COIN: LINK/USDT\nARAH: LONG\nENTRY: 17.25 USDT\n'
            'TP: 17.70USDT\nSL: $17.00', 'LINKUSDT')
        self.assertEqual(result['limit_entry'], '17.25')

    def test_screening_reads_recommendations_not_comparisons(self):
        result = parse_screening_reply('Bandingkan dengan BTCUSDT.\nRingkasan akhir\n'
            'COIN: LINKUSDT, AAVEUSDT')
        self.assertEqual(result, {'symbols': ['LINKUSDT', 'AAVEUSDT']})
        for reply in ('COIN: LINKUSDT atau AAVEUSDT', 'LINKUSDT dibanding BTCUSDT'):
            with self.assertRaises(ReplyIncomplete): parse_screening_reply(reply)

    def test_screening_count_comes_from_actual_requested_capacity(self):
        payload = {'output_schema': {'required':['symbols'], 'properties': {
            'symbols':{'minItems':1,'maxItems':1}}}}
        self.assertEqual(parse_reply_for_payload('COIN: LINKUSDT', payload), {'symbols':['LINKUSDT']})
        with self.assertRaisesRegex(ReplyIncomplete, 'COUNT_MISMATCH'):
            parse_reply_for_payload('COIN: LINKUSDT, AAVEUSDT', payload)

    def test_actual_native_screening_table_preserves_the_received_choices(self):
        reply = (Path(__file__).parent / 'fixtures/neurobro_screening_table_20261105.txt').read_text()
        self.assertEqual(hashlib.sha256(reply.encode()).hexdigest(),
            '7d71bac6e08494cb217cb1fdb9f141e66b006a8fbafe3dd2c81a6d4e63834067')
        self.assertEqual(parse_screening_reply(reply), {'symbols': ['RUNEUSDT', 'TIAUSDT']})
        payload = {'output_schema': {'required': ['symbols'], 'properties': {
            'symbols': {'minItems': 2, 'maxItems': 2}}}}
        self.assertEqual(parse_reply_for_payload(reply, payload), {'symbols': ['RUNEUSDT', 'TIAUSDT']})

    def test_screening_table_reads_only_explicit_coin_column(self):
        reply = ('Bandingkan BTCUSDT dan ETHUSDT; nilai pasar $7M.\n'
            'COIN PILIHAN (1):\n\nCoin\tAlasan Singkat\n'
            '$RUNE (RUNEUSDT)\tLebih kuat dibanding TIAUSDT pada 1H.\n\n'
            'Coin pembanding: BTCUSDT, bukan pilihan.')
        self.assertEqual(parse_screening_reply(reply), {'symbols': ['RUNEUSDT']})

    def test_actual_native_named_screening_summary_preserves_explicit_pair_identities(self):
        # Exact relevant excerpt of the received Nov6 reply; the native table
        # uses bare tickers, but the author's final list supplies actual pairs.
        reply = (Path(__file__).parent / 'fixtures/neurobro_screening_named_choices_20261106.txt').read_text()
        payload = {'output_schema': {'required': ['symbols'], 'properties': {
            'symbols': {'minItems': 2, 'maxItems': 2}}}}
        self.assertEqual(parse_reply_for_payload(reply, payload), {'symbols': ['NEARUSDT', 'ZECUSDT']})
        self.assertEqual(parse_screening_reply('Perbandingan BTCUSDT bukan pilihan.\n\n' + reply),
            {'symbols': ['NEARUSDT', 'ZECUSDT']})
        with self.assertRaises(ReplyIncomplete):
            parse_screening_reply(reply.split('COIN yang dipilih:')[0])
        with self.assertRaises(ReplyIncomplete):
            parse_analysis_reply(reply, 'NEARUSDT')
        with self.assertRaisesRegex(ReplyIncomplete, 'COUNT_MISMATCH'):
            parse_reply_for_payload(reply, {'output_schema': {'required': ['symbols'], 'properties': {
                'symbols': {'minItems': 1, 'maxItems': 1}}}})

    def test_named_screening_choices_reject_ambiguous_conditional_or_conflicting_identity(self):
        header = 'COIN yang dipilih:\n\n'
        valid = header + 'NEAR: NEARUSDT Perpetual - Struktur kuat.'
        invalid = (
            header + 'NEAR: ZECUSDT Perpetual - Struktur kuat.',
            header + 'NEAR: NEARUSDT Perpetual - Jika support bertahan.',
            header + 'NEAR: NEARUSDT Perpetual - Lebih kuat dibanding BTCUSDT.',
            header + 'NEAR: NEARUSDT Perpetual - Pantau BTCUSDT.',
            header + 'NEAR: NEARUSDT atau ZECUSDT',
            valid + '\nZEC: ZECUSDT atau BTCUSDT',
            valid + '\nNEAR: NEARUSDT Perpetual - Duplikat.',
            valid + '\nZEC: ZECUSDT Perpetual - Support.\nBTC: BTCUSDT Perpetual - Liquid.',
            valid + '\nJika support bertahan, pilihan ini berlaku.',
            valid + '\n\nCatatan lain.\nZEC: ZECUSDT Perpetual - Pilihan tambahan.',
            valid + '\n\nCOIN: BTCUSDT',
            'COIN: BTCUSDT\n\n' + valid,
            valid + '\n\n' + header + 'ZEC: ZECUSDT Perpetual - Pilihan lain.',
            'Jika support bertahan:\n\n' + valid,
        )
        for reply in invalid:
            with self.subTest(reply=reply), self.assertRaises(ReplyIncomplete):
                parse_screening_reply(reply)
        self.assertEqual(parse_screening_reply('COIN: BTCUSDT\nRingkasan akhir\n' + valid),
            {'symbols': ['NEARUSDT']})

    def test_markdown_screening_table_and_final_summary_keep_current_choices(self):
        reply = ('COIN: BTCUSDT\nRingkasan akhir\n'
            'COIN PILIHAN (2):\n\n| Coin | Alasan |\n| --- | --- |\n'
            '| RUNE/USDT | Likuid |\n| $TIA (TIAUSDT) | Struktur |')
        self.assertEqual(parse_screening_reply(reply), {'symbols': ['RUNEUSDT', 'TIAUSDT']})

    def test_screening_table_rejects_mismatched_ambiguous_or_unlabelled_choices(self):
        header = 'COIN PILIHAN (2):\nCoin\tAlasan\n'
        for reply in (header + '$RUNE (TIAUSDT)\tStruktur\nTIAUSDT\tLikuid',
                      header + 'RUNEUSDT atau BTCUSDT\tBelum jelas\nTIAUSDT\tLikuid',
                      header + 'RUNEUSDT\tStruktur\nRUNEUSDT\tDuplikat',
                      'Coin\tAlasan\nRUNEUSDT\tStruktur\nTIAUSDT\tLikuid',
                      header + 'RUNEUSDT\tStruktur'):
            with self.subTest(reply=reply), self.assertRaises(ReplyIncomplete):
                parse_screening_reply(reply)

    def test_screening_table_cannot_satisfy_another_capacity(self):
        payload = {'output_schema': {'required': ['symbols'], 'properties': {
            'symbols': {'minItems': 1, 'maxItems': 1}}}}
        with self.assertRaisesRegex(ReplyIncomplete, 'COUNT_MISMATCH'):
            parse_reply_for_payload('COIN PILIHAN (2):\nCoin\tAlasan\n'
                'RUNEUSDT\tStruktur\nTIAUSDT\tLikuid', payload)

    def test_pending_decision_is_scoped_and_cannot_be_conditional(self):
        reply = ('COIN: LINKUSDT\nKEPUTUSAN: TAHAN\nStruktur order masih valid.\n'
            'COIN: AAVEUSDT\nKEPUTUSAN: BATALKAN\nSetup invalid.')
        self.assertEqual(parse_pending_reply(reply, 'LINKUSDT'), 'TAHAN')
        self.assertEqual(parse_pending_reply(reply, 'AAVEUSDT'), 'BATALKAN')
        with self.assertRaises(ReplyIncomplete):
            parse_pending_reply('COIN: LINKUSDT\nKEPUTUSAN: BATALKAN jika gagal reclaim.', 'LINKUSDT')

    def test_native_numeric_wire_roundtrip_reaches_actual_worker_setup_without_price_change(self):
        from decimal import Decimal
        from worker.neuroapi import SETUP_SCHEMA, setup
        reply = 'COIN: LINKUSDT\nARAH: LONG\nENTRY: 17.25\nTP: 17.70\nSL: 17.00'
        payload = {'output_schema': SETUP_SCHEMA, 'context': {'symbol': 'LINKUSDT'}}
        projected = parse_reply_for_payload(reply, payload)
        self.assertNotIsInstance(projected['limit_entry'], str)
        native_wire = json.dumps(projected, allow_nan=False)
        worker_output = json.loads(native_wire, parse_float=Decimal)
        signal = setup(worker_output, 'LINKUSDT', require_declared_rr=False, require_gross_rr=False)
        self.assertEqual((signal.entry, signal.tp, signal.sl),
            (Decimal('17.25'), Decimal('17.70'), Decimal('17.00')))
        bad = reply.replace('17.25', '17.123456789123456789')
        with self.assertRaisesRegex(ReplyIncomplete, 'PRECISION_UNSUPPORTED'):
            parse_reply_for_payload(bad, payload)

    def test_pending_internal_order_binding_has_no_artificial_review_count_cap(self):
        reference = 'a' * 64
        payload = {'output_schema': {'required':['symbol','order_ref','decision']},
            'operation':'pending-review-v1:' + reference[:32] + ':10000000000',
            'context': {'symbol':'LINKUSDT','pending_review':{'symbol':'LINKUSDT','intent_ref':reference}}}
        projected = parse_reply_for_payload('COIN: LINKUSDT\nKEPUTUSAN: TAHAN', payload)
        self.assertEqual(projected, {'symbol':'LINKUSDT','order_ref':reference,'decision':'TAHAN'})
        payload['operation'] = 'pending-review-v1:' + 'b' * 32 + ':1'
        with self.assertRaisesRegex(ReplyIncomplete, 'ORDER_UNVERIFIED'):
            parse_reply_for_payload('COIN: LINKUSDT\nKEPUTUSAN: BATALKAN', payload)


class SourcedConversationTests(unittest.TestCase):
    def request(self):
        return {'phase': 'ANALYSIS', 'reply': 'LINKUSDT ENTRY 17.25, SL 17.00 dan TP 17.70.',
            'market_context': {'symbol': 'LINKUSDT', 'mark_price': '17.31'}}

    def test_natural_multiline_question_can_reference_real_levels_and_timeframes(self):
        question = ('Di Binance 15M harga 17.31, sedangkan jawabanmu ENTRY: 17.25.\n'
            'Apakah struktur 1H masih mendukung SL 17.00 dan TP 17.70?')
        decision = {'action': 'CLARIFY', 'symbols': ['LINKUSDT'], 'question': question}
        self.assertIs(service.validate_decision(decision, self.request()), decision)
        with self.assertRaisesRegex(service.DialogueError, 'PRICE_PROPOSAL_REFUSED'):
            service.validate_decision(dict(decision, question='Apakah ENTRY: 999 tepat?'), self.request())

    def test_risk_manager_facts_are_hash_bound_and_not_model_assertions(self):
        request = self.request()
        values = {'symbol': 'LINKUSDT', 'execution_tp': '17.85', 'risk_usdt': '3'}
        fact = {'producer': 'RISK_MANAGER', 'operation': 'owned:analysis:one', 'values': values,
            'sha256': hashlib.sha256(service.canonical(values).encode()).hexdigest()}
        self.assertEqual(service.validate_source_facts([fact]), [fact])
        request['source_facts'] = [fact]
        service.validate_decision({'action': 'CLARIFY', 'symbols': [],
            'question': 'Risk Manager menghitung TP 17.85; bagaimana struktur 1H?'}, request)
        with self.assertRaises(service.DialogueError):
            service.validate_web_question(
                'Risk Manager menghitung TP 17.85 dari risiko 3; bagaimana struktur 1H?', request)
        with self.assertRaisesRegex(service.DialogueError, 'PRICE_PROPOSAL_REFUSED'):
            service.validate_web_question('Apakah ENTRY 3 masih sesuai struktur 1H?', request)
        changed = copy.deepcopy(fact); changed['values']['execution_tp'] = '99'
        with self.assertRaisesRegex(service.DialogueError, 'SOURCE_FACTS_INVALID'):
            service.validate_source_facts([changed])
        changed = dict(fact, producer='MODEL_SAYS_SO')
        with self.assertRaises(service.DialogueError): service.validate_source_facts([changed])

    def test_model_cannot_select_other_coin_or_ask_neurobro_for_quantity(self):
        with self.assertRaisesRegex(service.DialogueError, 'FOREIGN_SYMBOL'):
            service.validate_decision({'action': 'COMPLETE', 'symbols': ['AAVEUSDT'],
                'question': ''}, self.request())
        request = dict(self.request(), phase='COMPOSE_ANALYSIS')
        with self.assertRaises(service.DialogueError):
            service.validate_decision({'action': 'PROMPT', 'symbols': [],
                'question': 'Tolong tentukan ukuran posisi LINKUSDT.'}, request)


class PromptRenderReceiptTests(unittest.TestCase):
    def test_completed_draft_is_byte_stable_after_restart_and_has_no_json_block(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); root.chmod(0o700)
            original = lambda payload: payload['prompt'] + '\n\nOUTPUT_JSON_SCHEMA:\n' + json.dumps(payload['output_schema']) + '\n' + payload['marker']
            native = SimpleNamespace(user_prompt=original)
            payload = {'operation': 'owned:screening:one', 'prompt': 'Referensi workflow lama.',
                'marker': 'HARUN_' + 'a' * 32, 'output_schema': {'required': ['symbols']}}
            before = copy.deepcopy(payload)
            cache = PromptCompositionCache(native, root)
            rendered = cache.store(payload, 'Pilih coin futures yang paling jelas saat ini.', 'b' * 64)
            self.assertNotIn('OUTPUT_JSON_SCHEMA', rendered)
            self.assertNotIn('Referensi workflow lama.', rendered)
            self.assertEqual(rendered.count(payload['marker']), 1)
            self.assertEqual(native.user_prompt(payload), rendered)
            restarted = SimpleNamespace(user_prompt=original)
            PromptCompositionCache(restarted, root)
            self.assertEqual(restarted.user_prompt(payload), rendered)
            self.assertEqual(payload, before)
            self.assertEqual(next(root.glob('mini-prompt-*.json')).stat().st_mode & 0o777, 0o600)

    def test_altered_receipt_is_rejected_without_another_draft_or_send(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); root.chmod(0o700)
            native = SimpleNamespace(user_prompt=lambda value: value['prompt'])
            payload = {'operation': 'owned:one', 'prompt': 'Task.', 'marker': 'HARUN_' + 'a' * 32,
                'output_schema': {'required': ['symbols']}}
            cache = PromptCompositionCache(native, root)
            cache.store(payload, 'Pilih coin.', 'b' * 64)
            path = next(root.glob('mini-prompt-*.json'))
            value = json.loads(path.read_text()); value['rendered_prompt'] = 'Changed.'
            path.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, 'RECEIPT_UNVERIFIED'): native.user_prompt(payload)


class ComposedPromptServiceTests(unittest.TestCase):
    def test_definitely_refused_analysis_draft_reuses_only_the_validated_source_prompt(self):
        from agent.native_browser_hook import _compose_question
        from tests.test_agent_dialogue_service import request
        from worker.prompts import ANALYSIS

        value = request(phase='COMPOSE_ANALYSIS', reply=ANALYSIS)
        for code in ('DIALOGUE_PRICE_PROPOSAL_REFUSED', 'DIALOGUE_OPERATION_UNKNOWN',
                     'DIALOGUE_UNAVAILABLE'):
            with self.subTest(code=code):
                client = Mock(compose=Mock(side_effect=service.DialogueError(code)))
                if code == 'DIALOGUE_PRICE_PROPOSAL_REFUSED':
                    self.assertEqual(_compose_question(client, value), (ANALYSIS, code))
                else:
                    with self.assertRaisesRegex(service.DialogueError, code):
                        _compose_question(client, value)
                client.compose.assert_called_once_with(value)

        private_source = request(phase='COMPOSE_ANALYSIS', reply='Anggaran risiko akun: 5 USDT.')
        client = Mock(compose=Mock(side_effect=service.DialogueError('DIALOGUE_PRICE_PROPOSAL_REFUSED')))
        with self.assertRaises(service.DialogueError):
            _compose_question(client, private_source)
        client.compose.assert_called_once_with(private_source)

    def test_analysis_draft_validation_keeps_sourced_model_text_and_rejects_private_text(self):
        from agent.native_browser_hook import _compose_question
        from tests.test_agent_dialogue_service import request
        from worker.prompts import ANALYSIS

        value = request(phase='COMPOSE_ANALYSIS', reply=ANALYSIS)
        valid = 'Analisis struktur BTCUSDT pada 15M dan 1H. Tentukan SL dari invalidasi.'
        for question, refusal in ((valid, None),
                (valid + ' Jangan jelaskan anggaran risiko akun.', 'NATIVE_COMPOSE_RENDER_UNVERIFIED')):
            with self.subTest(refusal=refusal):
                result = {'schema_version': 1, 'ok': True,
                    **{key: value[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256')},
                    'authority': 'DIALOGUE_CONTROL_ONLY', 'trading_authority': False,
                    'decision': {'action': 'PROMPT', 'symbols': [], 'question': question},
                    'needs_followup': False, 'reason': 'DIALOGUE_DECISION'}
                client = Mock(compose=Mock(return_value=result))
                self.assertEqual(_compose_question(client, value), (ANALYSIS if refusal else valid, refusal))
                client.compose.assert_called_once_with(value)

    def test_screening_does_not_use_analysis_compose_recovery(self):
        from agent.native_browser_hook import _compose_question
        from tests.test_agent_dialogue_service import request

        value = request(phase='COMPOSE_SCREENING', reply='Pilih coin untuk analisis.')
        client = Mock(compose=Mock(side_effect=service.DialogueError('DIALOGUE_PRICE_PROPOSAL_REFUSED')))
        with self.assertRaisesRegex(service.DialogueError, 'DIALOGUE_PRICE_PROPOSAL_REFUSED'):
            _compose_question(client, value)
        client.compose.assert_called_once_with(value)

    def test_compose_analysis_is_model_work_memoized_across_restart_and_new_transport_deadline(self):
        from agent.llm import OpenAIDialogue
        from agent.memory import Memory
        from tests.test_agent_dialogue_service import request
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); key = root / 'key'; key.write_text('offline-key-012345678901234567890')
            key.chmod(0o600); memory = Memory(root / 'agent.sqlite3'); calls = []
            drafted = 'Mohon analisis struktur BTCUSDT pada chart Futures 1H dan 15M.'
            def transport(payload):
                calls.append(payload)
                return {'status': 'completed', 'output': [{'type': 'message', 'content': [
                    {'type': 'output_text', 'text': json.dumps({'action': 'PROMPT', 'symbols': [],
                     'question': drafted})}]}]}
            model = OpenAIDialogue(key, memory, transport=transport)
            engine = service.DialogueEngine(memory, key, model=model)
            value = request(phase='ANALYSIS', reply='Analisis BTCUSDT dari chart Futures 1H dan 15M.')
            value['phase'] = 'COMPOSE_ANALYSIS'
            first = engine.process(value)
            self.assertEqual(first['decision']['action'], 'PROMPT')
            self.assertEqual(first['decision']['question'], drafted)
            self.assertNotEqual(first['decision']['question'], value['reply'])
            self.assertFalse(first['needs_followup'])
            self.assertIn('COMPOSE', calls[0]['instructions'])
            supplied=json.loads(calls[0]['input'][-1]['content'].rsplit('\n',1)[1])
            self.assertEqual(supplied,value['market_context'])
            self.assertEqual(supplied['symbol'],'BTCUSDT')
            self.assertEqual({timeframe:len(rows) for timeframe,rows in supplied['candles'].items()},
                {'1h':200,'15m':200})
            value['deadline_epoch'] += 2
            self.assertEqual(engine.process(value), first)
            memory.close(); memory = Memory(root / 'agent.sqlite3')
            engine = service.DialogueEngine(memory, key,
                model=OpenAIDialogue(key, memory, transport=transport))
            value['deadline_epoch'] += 2
            self.assertEqual(engine.process(value), first)
            self.assertEqual(len(calls), 1)
            self.assertEqual(memory.db.execute('SELECT requests FROM budgets').fetchone()[0],1)
            off = copy.deepcopy(value); off['gate']['robot_on'] = False
            with self.assertRaisesRegex(service.DialogueError, 'ROBOT_OFF'): engine.process(off)
            self.assertEqual(len(calls), 1); memory.close()

    def test_owner_literal_screening_is_memoized_without_model_budget_or_authentication(self):
        from agent.llm import OpenAIDialogue
        from agent.memory import Memory
        from tests.test_agent_dialogue_service import request
        from worker.prompts import SCREENING
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);key=root/'key';key.write_text('offline-key-012345678901234567890')
            key.chmod(0o600);memory=Memory(root/'agent.sqlite3')
            transport=Mock(side_effect=AssertionError('owner literal must not call a model'))
            model=OpenAIDialogue(key,memory,transport=transport)
            engine=service.DialogueEngine(memory,key,model=model)
            value=request(phase='SCREENING',reply=SCREENING);value['phase']='COMPOSE_SCREENING'
            first=engine.process(value)
            self.assertEqual(first['decision'],{'action':'PROMPT','symbols':[],'question':SCREENING})
            self.assertFalse(first['needs_followup']);self.assertFalse(model.evidence()['verified'])
            self.assertIsNone(model._completed_at)
            records=[json.loads(row[0]) for row in memory.db.execute(
                "SELECT value FROM metadata WHERE key LIKE 'dialogue-owner-literal:%'")]
            self.assertEqual(len(records),1)
            self.assertEqual(records[0]['authority'],'OWNER_LITERAL_COMPOSITION')
            self.assertEqual(records[0]['source_prompt_sha256'],hashlib.sha256(SCREENING.encode()).hexdigest())
            self.assertEqual(records[0]['model_calls'],0)
            self.assertEqual(memory.db.execute('SELECT COUNT(*) FROM budgets').fetchone()[0],0)
            value['deadline_epoch']+=2
            self.assertEqual(engine.process(value),first)
            before=list(memory.db.iterdump());memory.close();memory=Memory(root/'agent.sqlite3')
            engine=service.DialogueEngine(memory,key,model=OpenAIDialogue(key,memory,transport=transport))
            value['deadline_epoch']+=2
            self.assertEqual(engine.process(value),first)
            self.assertEqual(list(memory.db.iterdump()),before)
            off=copy.deepcopy(value);off['gate']['robot_on']=False
            with self.assertRaisesRegex(service.DialogueError,'ROBOT_OFF'):engine.process(off)
            transport.assert_not_called();self.assertEqual(memory.counts()['operations'],{'DONE':1})
            memory.close()

    def test_native_hook_uses_completed_mini_prompt_and_restores_same_render_for_receipts(self):
        from tests.test_native_browser_hook import Bridge, native, request, client
        from agent.native_browser_hook import DelegatedDOMBridge
        class Room:
            conversation_id = 'neurobro:existing-room'
            def __init__(self, root): self.store = SimpleNamespace(root=root)
            @contextmanager
            def operation(self, payload): yield self
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); root.chmod(0o700)
            module = native()
            module.user_prompt = lambda p: p['prompt'] + '\n\nOUTPUT_JSON_SCHEMA:\n{}\n' + p['marker']
            class ComposedBridge(Bridge):
                def _turns(self):
                    return [{**row,'role':{'native_user_role':'user','native_assistant_role':'assistant'}[row['role']]}
                        for row in super()._turns()]
                def ask(self, payload, *args, **kwargs):
                    copied = copy.deepcopy(payload); copied['prompt'] = module.user_prompt(payload)
                    return super().ask(copied, *args, **kwargs)
            bridge = ComposedBridge(initial='COIN: BTCUSDT', final='COIN: BTCUSDT')
            reasoner = client('SCREENING')
            def compose(value):
                return {'schema_version': 1, 'ok': True,
                    **{key: value[key] for key in ('request_id','conversation_id','phase','reply_sha256')},
                    'authority': 'DIALOGUE_CONTROL_ONLY', 'trading_authority': False,
                    'decision': {'action':'PROMPT','symbols':[], 'question':value['reply']},
                    'needs_followup': False, 'reason':'DIALOGUE_DECISION'}
            reasoner.compose = Mock(side_effect=compose)
            hook = DelegatedDOMBridge(bridge, reasoner, native=module,
                monotonic=bridge.clock, wall_clock=time.time, daily_room=Room(root), compose_enabled=True)
            value = request(); before = copy.deepcopy(value)
            result = hook.ask(value, lambda: True, deadline=80)
            self.assertEqual(result['output'], {'symbols':['BTCUSDT']})
            sent = bridge.messages[0]['text']
            self.assertTrue(sent.startswith(value['prompt']))
            self.assertNotIn('OUTPUT_JSON_SCHEMA', sent)
            self.assertEqual(module.user_prompt(value), sent)
            self.assertEqual(module.user_prompt(value), sent)
            reasoner.compose.assert_called_once()
            self.assertEqual(value, before)
            self.assertEqual(bridge.clicks, 1)


class CurrentMaterialConversationTests(unittest.TestCase):
    def test_incomplete_final_setup_gets_one_short_json_request_with_fresh_same_coin_material(self):
        fixture = self.fixture()
        fixture.bridge.initial = 'COIN: BTCUSDT\nARAH: SHORT\nENTRY: 100\nSL: 101'
        fixture.bridge.final = ('{"COIN":"BTCUSDT","ARAH":"SHORT",'
            '"ENTRY":100,"TP":97,"SL":101}')
        fixture.module.exact_json.side_effect = lambda text, marker: None
        def reason(value):
            return {'schema_version': 1, 'ok': True,
                **{key: value[key] for key in ('request_id','conversation_id','phase','reply_sha256')},
                'authority':'DIALOGUE_CONTROL_ONLY','trading_authority':False,
                'decision':{'action':'COMPLETE','symbols':['BTCUSDT'],'question':''},
                'needs_followup':False,'reason':'DIALOGUE_DECISION'}
        fixture.hook.client = Mock(request=Mock(side_effect=reason))
        result = fixture.ask()
        sent = fixture.bridge.messages[2]['text']
        self.assertIn('JSON singkat', sent)
        self.assertIn('COIN, ARAH, ENTRY, TP, SL', sent)
        self.assertNotIn('risk_usdt', sent)
        self.assertNotIn('ukuran posisi', sent)
        self.assertEqual(result['assistant_text'], fixture.bridge.final)
        self.assertEqual((result['output']['side'], result['output']['entry_price'],
            result['output']['stop_loss'], result['output']['take_profit']), ('SHORT', 100, 101, 97))
        self.assertEqual(fixture.bridge.clicks, 2)
        fixture.refresh.assert_called_once()

    def fixture(self):
        from tests.test_native_browser_hook import NativeFreshFollowupTests
        fixture = NativeFreshFollowupTests(
            'test_fresh_400_data_and_two_attachments_are_sent_once_with_native_final_identity')
        fixture.harness()
        return fixture

    def test_closed_candle_rollover_refreshes_same_chat_before_model_or_acceptance(self):
        from datetime import datetime, timezone
        from tests.test_agent_closed_candles_200 import native_context_200
        fixture = self.fixture()
        original = fixture.bridge.after_click
        def after_click(bridge):
            original(bridge)
            if bridge.clicks == 1:
                fixture.now += 900 - fixture.now % 900 + 1  # Controlled closed-bar rollover only.
                fixture.fresh['context'] = native_context_200(fixture.now)
                for row in fixture.fresh['chart_evidence']:
                    row['captured_at'] = datetime.fromtimestamp(fixture.now, timezone.utc).isoformat()
        fixture.bridge.after_click = after_click
        result = fixture.ask()
        self.assertEqual(fixture.bridge.clicks, 2)
        self.assertTrue(fixture.bridge.messages[2]['text'].startswith('Aku kirim chart 1H/15M dan CSV terbaru untuk coin yang sama.'))
        self.assertEqual(fixture.reasoner.request.call_count, 1)
        fixture.refresh.assert_called_once()
        self.assertEqual(result['assistant_text'], fixture.bridge.final)
        self.assertEqual(result['output']['side'], 'HOLD')

    def test_natural_complete_summary_can_receive_relevant_clarification_with_fresh_charts(self):
        fixture = self.fixture()
        fixture.bridge.initial = 'COIN: BTCUSDT\nARAH: LONG\nENTRY: 100\nTP: 102\nSL: 99'
        fixture.bridge.final = 'COIN: BTCUSDT\nARAH: HOLD\nMomentum pasar belum jelas.'
        fixture.module.exact_json.side_effect = lambda text, marker: None
        def reason(value):
            clarify = value['reply'] == fixture.bridge.initial
            return {'schema_version':1,'ok':True,
                **{key:value[key] for key in ('request_id','conversation_id','phase','reply_sha256')},
                'authority':'DIALOGUE_CONTROL_ONLY','trading_authority':False,
                'decision':{'action':'CLARIFY' if clarify else 'HOLD','symbols':['BTCUSDT'],
                    'question':'Pada 15M ENTRY 100, apakah wick membatalkan struktur ini?' if clarify else ''},
                'needs_followup':clarify,'reason':'DIALOGUE_DECISION'}
        fixture.hook.client = Mock(request=Mock(side_effect=reason))
        result = fixture.ask()
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual(fixture.bridge.clicks, 2)
        fixture.refresh.assert_called_once()
        self.assertNotIn('OUTPUT_JSON_SCHEMA', fixture.bridge.messages[2]['text'])

    def test_actual_clear_rune_market_hold_ends_without_rewriting_mini_clarify_receipt(self):
        saved = json.loads((Path(__file__).parent / 'fixtures/neurobro_market_hold_20261105.json').read_text())
        original = copy.deepcopy(saved)
        fixture = self.fixture()
        fixture.bridge.initial = saved['reply']
        fixture.value['context']['symbol'] = 'RUNEUSDT'
        fixture.value['context']['risk_manager_facts'] = {'symbol': 'RUNEUSDT', 'risk_usdt': '5'}
        for frame in fixture.value['context']['timeframes'].values(): frame['symbol'] = 'RUNEUSDT'
        for row in fixture.initial: row['symbol'] = 'RUNEUSDT'
        responses = []
        def reason(value):
            result = {'schema_version': 1, 'ok': True,
                **{key: value[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256')},
                'authority': 'DIALOGUE_CONTROL_ONLY', 'trading_authority': False,
                'decision': copy.deepcopy(saved['mini_decision']), 'needs_followup': True,
                'reason': 'DIALOGUE_DECISION'}
            responses.append(result)
            return result
        fixture.module.exact_json.side_effect = lambda text, marker: None
        fixture.hook.client = Mock(request=Mock(side_effect=reason))
        result = fixture.ask()
        self.assertEqual(result['output']['symbol'], 'RUNEUSDT')
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertTrue(all(value is None for key, value in result['output'].items()
            if key not in ('symbol', 'side')))
        self.assertEqual(result['assistant_text'], saved['reply'])
        self.assertEqual(fixture.bridge.clicks, 1)
        self.assertEqual(len(fixture.bridge.messages), 2)
        fixture.refresh.assert_not_called(); fixture.receipt.assert_not_called()
        fixture.hook.client.request.assert_not_called()
        self.assertEqual(responses, [])
        self.assertEqual(saved, original)

    def test_actual_aave_market_hold_finishes_without_extra_material_or_discussion(self):
        saved = json.loads((Path(__file__).parent /
            'fixtures/neurobro_aave_visual_count_hold_20261106.json').read_text())
        for row in saved['cases']:
            with self.subTest(name=row['name']):
                fixture = self.fixture()
                fixture.bridge.initial = row['reply']
                fixture.value['context']['symbol'] = 'AAVEUSDT'
                for frame in fixture.value['context']['timeframes'].values(): frame['symbol'] = 'AAVEUSDT'
                for image in fixture.initial: image['symbol'] = 'AAVEUSDT'
                before = copy.deepcopy(fixture.value)
                responses = []
                def reason(value):
                    result = {'schema_version': 1, 'ok': True,
                        **{key: value[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256')},
                        'authority': 'DIALOGUE_CONTROL_ONLY', 'trading_authority': False,
                        'decision': copy.deepcopy(row['mini_decision']), 'needs_followup': False,
                        'reason': 'DIALOGUE_DECISION'}
                    responses.append(result)
                    return result
                fixture.module.exact_json.side_effect = lambda text, marker: None
                fixture.hook.client = Mock(request=Mock(side_effect=reason))
                result = fixture.ask()
                self.assertEqual(result['output']['symbol'], 'AAVEUSDT')
                self.assertEqual(result['output']['side'], 'HOLD')
                self.assertTrue(all(value is None for key, value in result['output'].items()
                    if key not in ('symbol', 'side')))
                self.assertEqual(result['assistant_text'], row['reply'])
                self.assertEqual(fixture.value, before)
                self.assertEqual(fixture.bridge.clicks, 1)
                self.assertEqual(len(fixture.bridge.messages), 2)
                fixture.hook.client.request.assert_called_once()
                fixture.refresh.assert_not_called(); fixture.receipt.assert_not_called()
                self.assertEqual(responses[0]['decision'], row['mini_decision'])

    def test_recovered_aave_hold_uses_original_material_without_another_send(self):
        saved = json.loads((Path(__file__).parent /
            'fixtures/neurobro_aave_visual_count_hold_20261106.json').read_text())
        for case in saved['cases']:
            with self.subTest(name=case['name']):
                fixture = self.fixture()
                bridge = fixture.bridge
                fixture.value['context']['symbol'] = 'AAVEUSDT'
                for frame in fixture.value['context']['timeframes'].values():
                    frame['symbol'] = 'AAVEUSDT'
                for chart in fixture.initial:
                    chart['symbol'] = 'AAVEUSDT'
                names = ['initial-15m.png', 'initial-1h.png', '15m.csv', '1h.csv']
                bridge.uploaded_names = names
                bridge.messages = [
                    {'role': 'native_user_role', 'text': fixture.value['prompt'], 'attachments': names},
                    {'role': 'native_assistant_role', 'text': case['reply'], 'complete': True, 'id': 'native-1'},
                ]
                forbidden = Mock(side_effect=AssertionError('Received HOLD cannot upload or send'))
                seed = dict(rows=bridge._turns(), turn_names=[names], prompt=fixture.value['prompt'],
                    followup_intents=[], completed_intents=[], bound_charts=fixture.initial,
                    before_upload=forbidden, before_send=forbidden)
                def review(value):
                    self.assertEqual(value['reply'], case['reply'])
                    return {'schema_version': 1, 'ok': True,
                        **{key: value[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256')},
                        'authority': 'DIALOGUE_CONTROL_ONLY', 'trading_authority': False,
                        'decision': case['mini_decision'], 'needs_followup': False, 'reason': 'DIALOGUE_DECISION'}
                fixture.hook.client = Mock(request=Mock(side_effect=review))
                result = fixture.hook._ask(fixture.value, fixture.gate,
                    chart_evidence=fixture.initial, deadline=80, _received=seed)
                self.assertEqual(result['output']['side'], 'HOLD')
                self.assertEqual(result['assistant_text'], case['reply'])
                self.assertEqual(result['chart_evidence'], fixture.initial)
                self.assertEqual(bridge.clicks, 0)
                fixture.hook.client.request.assert_called_once()
                fixture.refresh.assert_not_called()
                forbidden.assert_not_called()

    def test_legacy_private_sizing_question_is_replaced_only_at_future_web_boundary(self):
        fixture = self.fixture()
        fixture.bridge.initial = 'COIN: BTCUSDT\nARAH: LONG\nENTRY: 100\nSL: 99'
        fixture.bridge.final = 'COIN: BTCUSDT\nARAH: HOLD\nBelum ada setup aktif.'
        fixture.value['context']['risk_manager_facts'] = {'symbol': 'BTCUSDT', 'risk_usdt': '5'}
        unsafe = ('Sebagai rekomendasi saja, berapa ukuran posisi berdasarkan risk_usdt=5? '
            'Quantity eksekusi tetap dihitung Risk Manager; ini hanya bahan diskusi.')
        responses = []
        def reason(value):
            first = value['reply'] == fixture.bridge.initial
            result = {'schema_version': 1, 'ok': True,
                **{key: value[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256')},
                'authority': 'DIALOGUE_CONTROL_ONLY', 'trading_authority': False,
                'decision': {'action': 'CLARIFY' if first else 'HOLD', 'symbols': ['BTCUSDT'],
                    'question': unsafe if first else ''},
                'needs_followup': first, 'reason': 'DIALOGUE_DECISION'}
            responses.append(result)
            return result
        fixture.module.exact_json.side_effect = lambda text, marker: None
        fixture.hook.client = Mock(request=Mock(side_effect=reason))
        result = fixture.ask()
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual(fixture.bridge.clicks, 2)
        self.assertEqual(responses[0]['decision']['question'], unsafe)
        sent = fixture.bridge.messages[2]['text']
        self.assertTrue(sent.startswith('Mohon pertegas keputusan akhir'))
        self.assertNotIn('risk_usdt', sent)
        self.assertNotIn('ukuran posisi', sent)
        self.assertNotIn('Quantity', sent)
        fixture.refresh.assert_called_once()

    def test_unsafe_initial_render_is_refused_before_any_upload_or_send(self):
        fixture = self.fixture()
        fixture.module.user_prompt = lambda payload: payload['prompt'] + '\nAnggaran risiko 5 USDT.'
        with self.assertRaises(fixture.module.NotSubmitted):
            fixture.ask()
        self.assertEqual(fixture.bridge.clicks, 0)
        self.assertEqual(fixture.bridge.uploads, [])
        fixture.refresh.assert_not_called()
        fixture.hook.client.request.assert_not_called()

    def test_complete_short_setup_still_allows_mini_clarification_with_new_charts(self):
        fixture = self.fixture()
        fixture.bridge.initial = 'COIN: BTCUSDT\nARAH: SHORT\nENTRY: 100\nTP: 98\nSL: 101'
        fixture.bridge.final = 'COIN: BTCUSDT\nARAH: HOLD\nBelum ada setup aktif.'
        fixture.module.exact_json.side_effect = lambda text, marker: None
        def reason(value):
            first = value['reply'] == fixture.bridge.initial
            return {'schema_version': 1, 'ok': True,
                **{key: value[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256')},
                'authority': 'DIALOGUE_CONTROL_ONLY', 'trading_authority': False,
                'decision': {'action': 'CLARIFY' if first else 'HOLD', 'symbols': ['BTCUSDT'],
                    'question': 'Apakah wick membatalkan struktur setup ini?' if first else ''},
                'needs_followup': first, 'reason': 'DIALOGUE_DECISION'}
        fixture.hook.client = Mock(request=Mock(side_effect=reason))
        result = fixture.ask()
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual(fixture.bridge.clicks, 2)
        fixture.refresh.assert_called_once()

    def test_technical_ambiguous_and_conditional_replies_still_get_fresh_chart_clarification(self):
        replies = ('COIN: BTCUSDT\nARAH: HOLD\nScreenshot belum terbaca.',
            'COIN: BTCUSDT\nKEPUTUSAN: HOLD\nKEPUTUSAN: LONG\nENTRY: 100\nTP: 102\nSL: 99',
            'COIN: BTCUSDT\nARAH: LONG\nENTRY: 100\nTP: 102\nSL: 99\nJika breakout terkonfirmasi.',
            'COIN: BTCUSDT\nKEPUTUSAN: HOLD jika harga gagal reclaim.')
        for initial in replies:
            with self.subTest(initial=initial):
                fixture = self.fixture(); fixture.bridge.initial = initial
                fixture.bridge.final = 'COIN: BTCUSDT\nARAH: HOLD\nBelum ada setup aktif.'
                fixture.module.exact_json.side_effect = lambda text, marker: None
                def reason(value):
                    first = value['reply'] == initial
                    return {'schema_version': 1, 'ok': True,
                        **{key: value[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256')},
                        'authority': 'DIALOGUE_CONTROL_ONLY', 'trading_authority': False,
                        'decision': {'action': 'CLARIFY' if first else 'HOLD', 'symbols': ['BTCUSDT'],
                            'question': 'Mohon perjelas keputusan dan bahan yang dipakai.' if first else ''},
                        'needs_followup': first, 'reason': 'DIALOGUE_DECISION'}
                fixture.hook.client = Mock(request=Mock(side_effect=reason))
                result = fixture.ask()
                self.assertEqual(result['output']['side'], 'HOLD')
                self.assertEqual(fixture.bridge.clicks, 2)
                fixture.refresh.assert_called_once()


class ActualNativeParserBoundaryTests(unittest.TestCase):
    def run_bridge(self, *, tamper=False):
        from tests.test_native_browser_hook import Bridge, native, request, client, OutcomeUnknown
        from agent.native_browser_hook import DelegatedDOMBridge
        module = native()
        original = Mock(side_effect=ValueError('Natural answer is not marker-bound JSON'))
        module.exact_json = original
        class ParserBoundaryBridge(Bridge):
            def ask(self, payload, *args, **kwargs):
                result = super().ask(payload, *args, **kwargs)
                try:
                    # This is the real f017 return boundary: exact_json runs
                    # before control returns to DelegatedDOMBridge._ask.
                    text = result['assistant_text'] + (' changed' if tamper else '')
                    return dict(result, output=module.exact_json(text, payload['marker']))
                except Exception:
                    raise OutcomeUnknown() from None
        bridge = ParserBoundaryBridge(initial='COIN: BTCUSDT')
        hook = DelegatedDOMBridge(bridge, client('SCREENING'), native=module,
            monotonic=bridge.clock, wall_clock=time.time)
        if tamper:
            with self.assertRaises(OutcomeUnknown): hook.ask(request(), lambda: True, deadline=80)
            self.assertIs(module.exact_json, original)
            return
        result = hook.ask(request(), lambda: True, deadline=80)
        self.assertEqual(result['output'], {'symbols': ['BTCUSDT']})
        self.assertEqual(result['assistant_text'], 'COIN: BTCUSDT')
        self.assertIs(module.exact_json, original)
        self.assertEqual(bridge.clicks, 1)

    def test_accepted_natural_reply_projects_at_actual_native_return_boundary(self):
        self.run_bridge()

    def test_changed_raw_reply_cannot_reuse_accepted_projection(self):
        self.run_bridge(tamper=True)

    def test_cached_actual_f017_ask_method_accepts_natural_reply_without_json_forgery(self):
        from tests.test_native_browser_hook import Bridge, request, client, NotSubmitted, OutcomeUnknown
        from agent.native_browser_hook import DelegatedDOMBridge
        source = Path('/workspace/evidence/native-f017-ask-current.txt')
        if not source.is_file():
            self.skipTest('Exact admitted VPS method is private; portable boundary tests run above')
        module = ModuleType('local_admitted_f017_fixture')
        module.NotSubmitted, module.OutcomeUnknown = NotSubmitted, OutcomeUnknown
        module.hashlib, module.time = hashlib, time
        module.image_artifacts = Mock(return_value=[])
        module.request_kind = lambda *args: 'SCREENING'
        module.user_prompt = lambda payload: payload['prompt']
        module.exact_json = Mock(side_effect=ValueError('No JSON in natural author reply'))
        module.MAX_ANSWER = 65536
        original = module.exact_json
        exec(compile(textwrap.dedent(source.read_text()), '<admitted-f017-ask>', 'exec'), module.__dict__)
        class ActualBridge(Bridge): pass
        ActualBridge.ask = module.ask
        bridge = ActualBridge(initial='COIN: BTCUSDT')
        hook = DelegatedDOMBridge(bridge, client('SCREENING'), native=module,
            monotonic=bridge.clock, wall_clock=time.time)
        result = hook.ask(request(), lambda: True, deadline=80)
        self.assertEqual(result['assistant_text'], 'COIN: BTCUSDT')
        self.assertEqual(result['output'], {'symbols': ['BTCUSDT']})
        self.assertTrue(result['response_id'].startswith('dom-'))
        self.assertIs(module.exact_json, original)


if __name__ == '__main__': unittest.main()
