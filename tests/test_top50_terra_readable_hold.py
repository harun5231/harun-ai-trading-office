"""Offline language-boundary cases from a two-turn ranked market HOLD."""
import json
import unittest

from agent import neurobro_reply as parser
from worker.neuroapi import SETUP_SCHEMA_V4
from worker.top50_screening import prompt


def payload(symbol='ATUSDT'):
    return dict(operation='2026-12-12:robot-v9:0:analysis-v9:' + symbol, context={'symbol':symbol},
                prompt=prompt(symbol), output_schema=SETUP_SCHEMA_V4)


def footer(symbol='ATUSDT'):
    return '\n\n' + json.dumps(dict(COIN=symbol, ARAH='HOLD', ENTRY=None, TP=None, SL=None))


CONFIRM = 'Tunggu candle 15M mengonfirmasi arah lalu retest; level dari CSV saja belum cukup untuk menentukan entry saat ini.'
READABLE = 'Tidak ada bagian lampiran yang tampak tidak terbaca.'
TIMING = ('Perbedaan waktu candle bukan ketidakkonsistenan. CSV 15M berakhir pada candle tertutup, '
          'sedangkan chart menampilkan candle baru yang masih berjalan. '
          'Harga pada dua screenshot juga berbeda sedikit karena diambil pada momen berbeda.')
MARKET = 'Keputusan tetap HOLD - lonjakan dan wick AT masih terlalu tajam untuk entry scalp yang terkonfirmasi.'
EXPLANATION = ' '.join((READABLE, TIMING, MARKET))


class TerraReadableHoldTests(unittest.TestCase):
    def test_csv_entry_confirmation_and_answered_readability_question(self):
        for explanation in (CONFIRM, EXPLANATION, EXPLANATION.replace('tampak ', '')):
            with self.subTest(explanation=explanation):
                reply = explanation + footer()
                self.assertFalse(parser.analysis_input_unreadable(reply, readable_hold_caveats=True))
                decision = parser.parse_reply_for_payload(reply, payload())
                self.assertEqual(decision['side'], 'HOLD')
                self.assertEqual(decision['symbol'], 'ATUSDT')
                self.assertIsNone(decision['limit_entry'])
                self.assertTrue(parser.author_market_hold(reply, 'ATUSDT', readable_hold_caveats=True))
                self.assertTrue(parser.analysis_input_unreadable(reply))
        self.assertTrue(parser.confirmed_readable_market_hold(EXPLANATION + footer(), 'ATUSDT'))

    def test_real_defects_and_exceptions_are_still_technical(self):
        for complaint in ('Namun CSV 1H belum diterima.', 'Screenshot 15M tidak terbaca.',
                          'Kecuali CSV 15M.', 'Chart salah, data tidak konsisten.',
                          'Harga pada dua screenshot berbeda karena simbol salah.',
                          'Lampiran masih belum lengkap.', 'CSV saja belum cukup untuk validasi file.',
                          'Tidak ada bagian lampiran yang tampak tidak terbaca kecuali CSV 1H.'):
            with self.subTest(complaint=complaint):
                reply = EXPLANATION + '\n' + complaint + footer()
                self.assertTrue(parser.analysis_input_unreadable(reply, readable_hold_caveats=True))
                self.assertFalse(parser.confirmed_readable_market_hold(reply, 'ATUSDT'))
                with self.assertRaisesRegex(parser.ReplyIncomplete, 'NEUROBRO_INPUT_UNREADABLE'):
                    parser.parse_reply_for_payload(reply, payload())

    def test_no_extension_to_order_or_ambiguous_summary(self):
        trade = json.dumps(dict(COIN='ATUSDT', ARAH='LONG', ENTRY='1', TP='2', SL='0.5'))
        for suffix in ('', '\n' + trade, footer().replace('"SL": null', '"SL": "1"')):
            reply = EXPLANATION + suffix
            self.assertTrue(parser.analysis_input_unreadable(reply, readable_hold_caveats=True))
            with self.assertRaises(parser.ReplyIncomplete):
                parser.parse_reply_for_payload(reply, payload())
        self.assertFalse(parser.confirmed_readable_market_hold(EXPLANATION+footer('BTCUSDT'), 'ATUSDT'))
        self.assertFalse(parser.confirmed_readable_market_hold(EXPLANATION+' Ambil LONG sekarang.'+footer(), 'ATUSDT'))
        self.assertFalse(parser.confirmed_readable_market_hold(READABLE+' HOLD karena RR saat ini.'+footer(), 'ATUSDT'))
