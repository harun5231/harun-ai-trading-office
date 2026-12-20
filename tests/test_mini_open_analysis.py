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
