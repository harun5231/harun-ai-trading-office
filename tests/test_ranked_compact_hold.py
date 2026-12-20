"""A coin-qualified final HOLD may omit all price fields, never just some."""
import unittest

from agent.llm import dialogue_schema
from agent.neurobro_reply import ReplyIncomplete, parse_analysis_reply
from tests import test_terra_dialogue_behavior as dialogue


class CompactHoldTests(unittest.TestCase):
    def test_author_hold_ends_rank_without_clarification(self):
        harness = dialogue.TerraDialogueTests()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        case = harness.case
        card = '{"COIN":"BTCUSDT","ARAH":"HOLD"}'
        case.bridge.initial = 'BTCUSDT HOLD. Tunggu struktur baru.\n```json\n' + card + '\n```'
        harness.outputs = [('CLARIFY', 'Apakah ada alternatif entry?')]
        result = case.ask()
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual((case.bridge.clicks, len(harness.calls)), (1, 1))
        self.assertIn(card, harness.calls[0]['input'][-1]['content'])
        case.refresh.assert_not_called()
        schema = dialogue_schema('ANALYSIS', case.bridge.initial, context={'symbol':'BTCUSDT'})
        self.assertEqual(schema['properties']['action']['enum'], ['CLARIFY', 'HOLD'])

    def test_no_direction_or_partial_card_inference(self):
        hold = '{"COIN":"ETHUSDT","ARAH":"HOLD"}'
        for value in (
                hold.replace('ETHUSDT','BTCUSDT'), hold.replace('HOLD','LONG'),
                hold.replace('HOLD','SHORT'), hold[:-1] + ',"ENTRY":null}',
                hold[:-1] + ',"SL":1}', hold[:-1] + ',"TP":null}',
                hold[:-1] + ',"ARAH":"HOLD"}', 'Chart tidak terbaca.\n'+hold,
                'COIN: ETHUSDT\nARAH: SHORT\n'+hold):
            with self.subTest(value=value), self.assertRaises(ReplyIncomplete):
                parse_analysis_reply(value,'ETHUSDT',readable_hold_caveats=True,entry_sl=True)
        with self.assertRaises(ReplyIncomplete):
            parse_analysis_reply(hold,'ETHUSDT')

    def test_ranked_hold_with_future_setups_uses_full_mini_read_once(self):
        harness = dialogue.TerraDialogueTests()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        case = harness.case
        reply = ('BTCUSDT saat ini HOLD. Belum ada konfirmasi. '
                 'LONG hanya jika resistance ditembus, SHORT jika support gagal.\n'
                 '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"SL":null}')
        case.bridge.initial = reply
        harness.outputs = [('HOLD', '')]
        result = case.ask()
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual((case.bridge.clicks, len(harness.calls)), (1, 1))
        self.assertIn(reply, harness.calls[0]['input'][-1]['content'])
        case.refresh.assert_not_called()

    def test_future_entry_cannot_authorize_a_conditional_hold_or_setup(self):
        card = '{"COIN":"ETHUSDT","ARAH":"HOLD","ENTRY":null,"SL":null}'
        for value in ('HOLD jika harga gagal. LONG jika harga naik.\n' + card,
                      'LONG jika resistance ditembus. Jika gagal:\n' + card,
                      'Jika harga naik, keputusan berikut berlaku:\n' + card,
                      'LONG hanya jika harga naik.\n' + card.replace('HOLD','LONG'),
                      'Chart tidak terbaca. LONG jika harga naik.\n' + card,
                      'ARAH: SHORT\nLONG jika resistance ditembus.\n' + card):
            with self.subTest(value=value), self.assertRaises(ReplyIncomplete):
                parse_analysis_reply(value,'ETHUSDT',readable_hold_caveats=True,entry_sl=True)

    def test_confirmed_hold_survives_review_without_reopening(self):
        from agent.neurobro_reply import confirmed_readable_market_hold
        intro = 'ETHUSDT tetap HOLD. Belum ada konfirmasi. LONG baru jika resistance pecah. '
        tail = 'SHORT baru valid jika support gagal.\n{"COIN":"ETHUSDT","ARAH":"HOLD","ENTRY":null,"SL":null}'
        self.assertTrue(confirmed_readable_market_hold(intro + tail, 'ETHUSDT'))
        for body in (intro.replace('tetap HOLD','sebelumnya HOLD'), intro.replace('HOLD','HOLD jika gagal'),
                     intro + 'Entry LONG sekarang. ', 'Chart tidak terbaca. ' + intro):
            self.assertFalse(confirmed_readable_market_hold(body + tail, 'ETHUSDT'))
        self.assertFalse(confirmed_readable_market_hold(intro + tail, 'BTCUSDT'))
