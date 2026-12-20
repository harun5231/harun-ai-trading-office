"""Exercise the current two-chart analysis through the in-memory browser and model."""
import json
import unittest

from agent.native_browser_hook import _open_analysis_question
from agent.native_data_files import FINAL_JSON_REQUEST_ENDING
from agent.neurobro_reply import ReplyIncomplete, parse_reviewed_analysis
from tests import test_terra_dialogue_behavior as dialogue
from tests.test_native_browser_hook import OutcomeUnknown


SETUP = '{"COIN":"BTCUSDT","ARAH":"LONG","ENTRY":"65000","SL":"64700"}'
HOLD = '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"SL":null}'
CONDITION = ('BTCUSDT LONG. Entry baru setelah konfirmasi penutupan candle 15M.\n'
             'SL di bawah swing low.\n' + SETUP)


class OpenAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.harness = dialogue.TerraDialogueTests()
        self.addCleanup(self.harness.doCleanups)
        self.harness.setUp()
        self.case = self.harness.case

    def test_conditional_long_then_explicit_hold_cannot_be_marked_as_setup(self):
        self.case.bridge.initial = CONDITION
        self.case.bridge.final = ('Syarat konfirmasi belum terpenuhi. Belum ada entry aktif.\n' + HOLD)
        self.harness.outputs = [('CLARIFY', 'Bagaimana status penutupan candle 15M yang kamu sebutkan?'),
                                ('HOLD', '')]
        result = self.case.ask()
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual((self.case.bridge.clicks, len(self.harness.calls)), (2, 2))
        self.assertEqual(len(self.case.bridge.uploads), 1)
        first, last = self.harness.calls
        def actions(call):
            return call['text']['format']['schema']['properties']['action']['enum']
        self.assertIn('COMPLETE', actions(first))
        self.assertEqual(actions(last), ['CLARIFY', 'HOLD'])
        self.assertIn(self.case.bridge.final, last['input'][-1]['content'])
        self.assertEqual(json.loads(last['input'][0]['content'].split('\n', 1)[1])[1]['text'], CONDITION)
        self.assertIn('HOLD', last['instructions'])
        self.case.refresh.assert_called_once()  # Fresh data for the one clarification.
        request = self.case.reasoner.request.call_args.args[0]
        self.assertEqual(self.harness.engine.process(request)['decision']['action'], 'HOLD')
        self.assertEqual(len(self.harness.calls), 2)

    def test_hold_restriction_selects_only_the_last_current_coin_card(self):
        from agent.llm import dialogue_schema
        def actions(text):
            schema = dialogue_schema('ANALYSIS', text, context={'symbol':'BTCUSDT'})
            return schema['properties']['action']['enum']
        for hold in (HOLD, 'Penjelasan\n```json\n'+HOLD+'\n```',
                     HOLD.replace('"SL"', '"TP":null,"SL"'), SETUP+'\nKeputusan terakhir\n'+HOLD):
            self.assertEqual(actions(hold), ['CLARIFY', 'HOLD'])
        for other in (HOLD+'\n'+SETUP, HOLD+' masih hipotesis', HOLD.replace('BTC', 'ETH'),
                      HOLD.replace('null', '9', 1), HOLD.replace('"SL"', '"SL":7,"SL"'),
                      HOLD.replace('"SL":null', '"TP":null'), 'HOLD tadi, kini LONG.', SETUP):
            self.assertIn('COMPLETE', actions(other))
        self.assertIn('COMPLETE',dialogue_schema('ANALYSIS',HOLD)['properties']['action']['enum'])

    def test_choice_or_invented_condition_never_reaches_the_chart_message(self):
        self.case.bridge.initial = CONDITION
        self.case.bridge.final = 'Konfirmasi penutupan candle sudah terpenuhi.\n' + SETUP
        self.harness.outputs = [
            ('CLARIFY', 'Apakah perlu retest VWAP atau pilih HOLD?'), ('COMPLETE', '')]
        result = self.case.ask()
        self.assertEqual(result['output']['side'], 'LONG')
        self.assertEqual((self.case.bridge.clicks, len(self.harness.calls)), (2, 2))
        posted = self.case.bridge.messages[2]['text']
        self.assertTrue(posted.startswith('Bagaimana status syarat konfirmasi ENTRY terkait penutupan candle'))
        self.assertTrue(posted.endswith(FINAL_JSON_REQUEST_ENDING))
        self.assertEqual(posted.count('?'), 1)
        self.assertNotRegex(posted, r'(?i)\b(?:apakah|atau|VWAP|retest|HOLD|SHORT|LONG|RR|TP|CSV)\b')
        review = self.harness.calls[-1]
        turns = json.loads(review['input'][0]['content'].split('\n', 1)[1])
        self.assertEqual(turns[1]['text'], CONDITION)
        self.assertEqual(turns[2]['text'], posted)
        self.assertIn(self.case.bridge.final, review['input'][-1]['content'])
        self.assertIn('satu pertanyaan terbuka', review['instructions'])
        self.assertIn('Jangan menambahkan syarat', review['instructions'])

    def test_bare_card_cannot_clear_the_condition_even_on_recovery(self):
        self.case.bridge.initial = CONDITION
        self.case.bridge.final = SETUP
        self.harness.outputs = [('COMPLETE', ''), ('COMPLETE', '')]
        with self.assertRaises(OutcomeUnknown):
            self.case.ask()
        self.assertEqual((self.case.bridge.clicks, len(self.case.bridge.uploads)), (2, 1))
        with self.assertRaisesRegex(ReplyIncomplete, 'NEUROBRO_SETUP_CONDITIONAL'):
            parse_reviewed_analysis(self.case.bridge._turns(), self.case.value)

    def test_final_hold_overrides_a_draft_question_without_rewriting_mini(self):
        self.case.bridge.initial = 'BTCUSDT HOLD. Tunggu konfirmasi candle.\n' + HOLD
        self.harness.outputs = [('CLARIFY', 'Apakah ada alternatif entry?')]
        result = self.case.ask()
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual((self.case.bridge.clicks, len(self.harness.calls)), (1, 1))
        self.case.refresh.assert_not_called()
        req = self.case.reasoner.request.call_args.args[0]
        self.assertEqual(self.harness.engine.process(req)['decision']['action'], 'CLARIFY')
        self.assertEqual(len(self.harness.calls), 1)

    def test_one_question_only_and_no_automatic_confirmation(self):
        for question in ('Apa syarat tambahan? Apakah akhirnya HOLD?', 'Konfirmasi entry sekarang?',
                         'Bagaimana kalau harus retest VWAP?', 'Apakah SL cukup aman?'):
            with self.subTest(question=question), self.assertRaisesRegex(
                    ReplyIncomplete, 'NEUROBRO_CLARIFICATION_NO_PROGRESS'):
                _open_analysis_question(question, SETUP, None, True)

    def test_active_limit_and_pending_market_condition_are_distinct(self):
        for text in ('Entry belum aktif.', 'Tunggu candle 15M tutup di atas resistance.',
                     'Syarat konfirmasi belum terpenuhi.', 'LONG hanya jika ada rejection.'):
            with self.subTest(text=text), self.assertRaisesRegex(ReplyIncomplete, 'NEUROBRO_SETUP_CONDITIONAL'):
                parse_reviewed_analysis([dict(text='BTCUSDT'), dict(text=text + '\n' + SETUP)], self.case.value)
        self.case.bridge.initial = ('Limit berlaku sekarang. Menunggu harga menyentuh ENTRY. '
                                    'Tidak perlu menunggu konfirmasi baru.\n' + SETUP)
        self.harness.outputs = [('COMPLETE', '')]
        result = self.case.ask()
        self.assertEqual(result['output']['limit_entry'], 65000)
        self.assertEqual((self.case.bridge.clicks, len(self.harness.calls)), (1, 1))
        self.case.refresh.assert_not_called()
