"""Timing explanations are distinct from an unreadable chart or CSV."""
import json
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from agent import neurobro_reply as parser
from agent.native_analysis_receipt import read_reviews
from tests import test_native_browser_hook as browser
from worker.neuroapi import SETUP_SCHEMA_V4
from worker.top50_screening import prompt


def payload(coin):
    return dict(operation='2026-12-14:robot-v9:0:analysis-v9:' + coin, context={'symbol': coin},
                prompt=prompt(coin), output_schema=SETUP_SCHEMA_V4)


def hold(coin):
    return '\n\n' + json.dumps(dict(COIN=coin, ARAH='HOLD', ENTRY=None, TP=None, SL=None))


NOTE = ('Kedua screenshot dan CSV terbaca, tetapi waktunya sedikit berbeda: '
        'CSV 15m terakhir adalah candle 11:00–11:15, sedangkan screenshot menampilkan candle berjalan.')
MARKET = ('HOLD - jangan entry dulu. Long belum punya reclaim yang meyakinkan, '
          'sedangkan short sekarang berisiko mengejar harga dekat support.\n\n')
QUOTES = ('Kedua screenshot dan CSV terbaca, tetapi waktunya sedikit berbeda: '
          'CSV 15m terakhir adalah candle 11:00-11:15 UTC, sedangkan screenshot '
          'menampilkan candle 11:15 yang masih berjalan. '
          'Jadi harga CSV terakhir tidak sepenuhnya cocok dengan harga pada screenshot.')
FORMAT = ('HOLD - jangan kejar entry di tengah volatilitas. '
          'Kedua CSV dan chart terbaca; tidak terlihat kesalahan format. '
          'Selisih waktunya wajar: CSV 15m berakhir pada candle tutup 17:30 UTC, '
          'sementara screenshot menampilkan candle 17:30 berjalan.')


CORRECTION = ('Penilaian sebelumnya keliru: candle 1H terakhir memang sudah ada di CSV, '
              'tetapi saya salah membaca waktu akhirnya. Keputusan tetap HOLD.')
INTRABAR = ('Angka screenshot itu perubahan intrabar, bukan ketidakcocokan pada candle tertutup. '
            'Keputusan tetap HOLD - belum ada konfirmasi penutupan candle yang konsisten untuk setup.')


class CaptureTimeTests(unittest.TestCase):
    def test_readable_files_and_absence_of_format_errors(self):
        for text in (FORMAT, FORMAT.replace('CSV dan chart', 'chart dan CSV'),
                     FORMAT.replace('CSV dan chart', 'CSV dan screenshot'),
                     FORMAT.replace('tidak terlihat kesalahan format', 'tidak terlihat adanya masalah format')):
            reply = text + hold('POWERUSDT')
            self.assertTrue(parser.analysis_input_unreadable(reply))
            self.assertEqual(parser.parse_reply_for_payload(reply, payload('POWERUSDT'))['side'], 'HOLD')
        for text in (FORMAT.replace('terbaca;', 'tidak terbaca;'), FORMAT + ' Namun chart salah.',
                     FORMAT + ' Namun CSV 1H tidak cocok dengan chart.',
                     FORMAT + ' CSV 15m belum diterima.', FORMAT + ' Kecuali chart 1H.',
                     FORMAT.replace('kesalahan format', 'data harga pada chart'),
                     FORMAT.replace('kesalahan format.', 'kesalahan format, tetapi CSV tidak lengkap.')):
            with self.assertRaisesRegex(parser.ReplyIncomplete, 'NEUROBRO_INPUT_UNREADABLE'):
                parser.parse_reply_for_payload(text + hold('POWERUSDT'), payload('POWERUSDT'))

    def test_readable_timing_note_only_for_ranked_hold(self):
        for coin in ('ATUSDT', '1000PEPEUSDT'):
            for note in (NOTE, QUOTES, NOTE.replace('Kedua screenshot', 'Chart').replace('tetapi', 'namun'),
                         NOTE.replace('sedikit berbeda', 'berbeda sedikit')):
                with self.subTest(coin=coin, note=note):
                    reply = MARKET + note + hold(coin)
                    self.assertTrue(parser.analysis_input_unreadable(reply))
                    self.assertFalse(parser.analysis_input_unreadable(reply, readable_hold_caveats=True))
                    decision = parser.parse_reply_for_payload(reply, payload(coin))
                    self.assertEqual((decision['symbol'], decision['side']), (coin, 'HOLD'))
                    self.assertIsNone(decision['limit_entry'])

    def test_never_clear_a_real_data_complaint(self):
        for problem in ('Bagian utama sudah terbaca, tetapi lampiran tidak sepenuhnya konsisten.',
                        'CSV tidak cocok dengan chart.', 'CSV 1H tidak terbaca.', 'Screenshot 15m salah.', 'Perlu file lain. CSV belum diterima.',
                        'Kecuali CSV 1H.', 'Chart dan CSV tidak konsisten.', 'Lampiran belum dapat divalidasi.',
                        'Kedua screenshot dan CSV terbaca, tetapi simbolnya sedikit berbeda.',
                        'Screenshot dan CSV terbaca, tetapi waktunya berbeda satu hari.',
                        'Kedua screenshot dan CSV terbaca, tetapi waktunya sedikit berbeda karena data salah.'):
            with self.subTest(problem=problem):
                reply = MARKET + NOTE + '\n' + problem + hold('ATUSDT')
                with self.assertRaisesRegex(parser.ReplyIncomplete, 'NEUROBRO_INPUT_UNREADABLE'):
                    parser.parse_reply_for_payload(reply, payload('ATUSDT'))

    def test_price_discrepancy_must_belong_to_the_running_candle(self):
        for note in (QUOTES.replace('masih berjalan', 'sudah ditutup'),
                     QUOTES.replace('harga CSV terakhir', 'simbol CSV terakhir'),
                     QUOTES + ' Tetapi OHLC CSV tidak sesuai dengan chart.',
                     QUOTES + ' CSV 1H belum terbaca.',
                     QUOTES.replace('pada screenshot.', 'pada screenshot karena simbol salah.')):
            with self.subTest(note=note):
                with self.assertRaisesRegex(parser.ReplyIncomplete, 'NEUROBRO_INPUT_UNREADABLE'):
                    parser.parse_reply_for_payload(MARKET + note + hold('ATUSDT'), payload('ATUSDT'))

    def test_no_trade_reinterpretation_or_conflicting_symbol(self):
        for side, tp, sl in [('LONG', 12, 9), ('SHORT', 8, 11)]:
            reply = NOTE + '\n' + json.dumps(dict(COIN='ATUSDT', ARAH=side, ENTRY=10, TP=tp, SL=sl))
            with self.assertRaisesRegex(parser.ReplyIncomplete, 'NEUROBRO_INPUT_UNREADABLE'):
                parser.parse_reply_for_payload(reply, payload('ATUSDT'))
        for text in (NOTE, NOTE + hold('BTCUSDT'), NOTE + '\nKEPUTUSAN: LONG' + hold('ATUSDT')):
            with self.assertRaises(parser.ReplyIncomplete):
                parser.parse_reply_for_payload(text, payload('ATUSDT'))

    def test_attribution_does_not_waive_other_complaints(self):
        for note in (CORRECTION, INTRABAR, CORRECTION + ' ' + INTRABAR,
                     CORRECTION.replace('saya salah', 'kami salah'),
                     INTRABAR.replace('perubahan intrabar', 'pergerakan candle berjalan')):
            with self.subTest(note=note):
                reply = note + hold('RIVERUSDT')
                self.assertEqual(parser.parse_reply_for_payload(reply, payload('RIVERUSDT'))['side'], 'HOLD')
                self.assertTrue(parser.analysis_input_unreadable(reply))
                self.assertFalse(parser.analysis_input_unreadable(reply, readable_hold_caveats=True))
                for complaint in ('Chart 15m salah.', 'CSV 1H tidak cocok dengan chart.',
                                  'CSV belum terbaca.', 'CSV salah.', 'Screenshot berbeda simbol.',
                                  'Lampiran belum lengkap.', 'Kecuali CSV 1H.'):
                    with self.subTest(complaint=complaint):
                        with self.assertRaisesRegex(parser.ReplyIncomplete, 'NEUROBRO_INPUT_UNREADABLE'):
                            parser.parse_reply_for_payload(note + ' ' + complaint + hold('RIVERUSDT'), payload('RIVERUSDT'))
                for side, tp, sl in [('LONG', 12, 9), ('SHORT', 8, 11)]:
                    signal = dict(COIN='RIVERUSDT', ARAH=side, ENTRY=10, TP=tp, SL=sl)
                    with self.assertRaisesRegex(parser.ReplyIncomplete, 'NEUROBRO_INPUT_UNREADABLE'):
                        parser.parse_reply_for_payload(note + json.dumps(signal), payload('RIVERUSDT'))
        for note in (CORRECTION.replace('saya salah membaca', 'CSV salah mencatat'),
                     CORRECTION.replace('saya salah membaca', 'waktunya salah, periksa'),
                     INTRABAR.replace('bukan ketidakcocokan', 'bukan data yang benar'),
                     INTRABAR.replace('bukan ketidakcocokan', 'bukan hanya ketidakcocokan'),
                     INTRABAR.replace('intrabar,', 'intrabar salah,'),
                     INTRABAR.replace('tertutup.', 'tertutup, tetapi CSV 1H salah.')):
            with self.subTest(note=note):
                self.assertTrue(parser.analysis_input_unreadable(note+hold('RIVERUSDT'), readable_hold_caveats=True))

    def test_no_entry_disclaimer_is_not_a_csv_defect(self):
        for intro in ('Chart dan CSV terbaca, level ini untuk konfirmasi, bukan entry saat ini.',
                      'Kedua screenshot dan CSV terbaca; zona ini untuk setup, bukan sinyal saat ini.'):
            reply = intro + ' Keputusan tetap HOLD.' + hold('LINKUSDT')
            self.assertTrue(parser.analysis_input_unreadable(reply))
            self.assertEqual(parser.parse_reply_for_payload(reply, payload('LINKUSDT'))['side'], 'HOLD')
            self.check_reviewed_hold(intro + ' Keputusan tetap HOLD.')

    def test_readable_note_still_blocks_bad_materials_or_trade(self):
        text = 'Chart dan CSV terbaca, level ini untuk konfirmasi, bukan entry saat ini.'
        for note in (text.replace('terbaca', 'dikirim'), text.replace('entry saat ini', 'candle tertutup'),
                     text.replace('entry saat ini', 'data LINKUSDT'), text + ' CSV 15m bukan candle tertutup.',
                     text + ' CSV 1h belum diterima.', text + ' Chart tidak sesuai.',
                     text + ' Screenshot 15m salah.', text + ' Lampiran tidak lengkap.',
                     text + ' Kecuali CSV 15m.', text + ' CSV tidak bisa dibaca.'):
            with self.subTest(note=note):
                with self.assertRaisesRegex(parser.ReplyIncomplete, 'NEUROBRO_INPUT_UNREADABLE'):
                    parser.parse_reply_for_payload(note + hold('LINKUSDT'), payload('LINKUSDT'))
        for suffix in ('', hold('BTCUSDT'), hold('LINKUSDT').replace('"SL": null', '"SL": "1"'),
                       json.dumps(dict(COIN='LINKUSDT', ARAH='LONG', ENTRY=10, TP=12, SL=9)),
                       json.dumps(dict(COIN='LINKUSDT', ARAH='SHORT', ENTRY=10, TP=8, SL=11))):
            with self.subTest(suffix=suffix):
                with self.assertRaises(parser.ReplyIncomplete):
                    parser.parse_reply_for_payload(text + '\n' + suffix, payload('LINKUSDT'))

    def test_real_hook_stops_after_reviewed_hold(self):
        for explanation in (MARKET + QUOTES, FORMAT, CORRECTION, INTRABAR):
            with self.subTest(explanation=explanation):
                self.check_reviewed_hold(explanation)

    def check_reviewed_hold(self, explanation):
        case = browser.NativeFreshFollowupTests()
        case.harness()
        case.value.update(operation=payload('BTCUSDT')['operation'], prompt=prompt('BTCUSDT'),
                          output_schema=SETUP_SCHEMA_V4)
        case.bridge.initial = explanation + hold('BTCUSDT')
        turns = case.bridge._turns
        roles = {'native_user_role': 'user', 'native_assistant_role': 'assistant'}
        case.bridge._turns = lambda: [dict(row, role=roles[row['role']]) for row in turns()]

        def review(request):
            self.assertEqual(request['reply'], case.bridge.initial)
            result = {key: request[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256')}
            return dict(result, schema_version=1, ok=True, authority='DIALOGUE_CONTROL_ONLY',
                        trading_authority=False, needs_followup=False, reason='DIALOGUE_DECISION',
                        decision=dict(action='HOLD', symbols=[], question=''))

        case.reasoner.request.side_effect = review
        with TemporaryDirectory() as base:
            root = Path(base)
            case.hook.daily_room = SimpleNamespace(conversation_id='neurobro:2026-12-14:' + 'b'*32,
                store=SimpleNamespace(root=root), operation=lambda _: nullcontext())
            result = case.ask()
            self.assertEqual(result['output']['side'], 'HOLD')
            self.assertEqual(result['assistant_text'], case.bridge.initial)
            self.assertEqual(len(read_reviews(root, case.value)), 1)
            case.reasoner.request.assert_called_once()
            case.refresh.assert_not_called()
            self.assertEqual(case.bridge.clicks, 1)
            self.assertEqual(case.bridge.uploads, [])
