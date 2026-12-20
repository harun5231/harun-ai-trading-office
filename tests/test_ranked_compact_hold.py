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
