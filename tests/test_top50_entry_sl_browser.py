"""The exact ranked template governs new setup parsing and browser clarifications."""
from copy import deepcopy
import json
import unittest

from agent.native_data_files import (CONTEXT_SEPARATOR, FINAL_JSON_REQUEST_ENDING, SCHEMA_SEPARATOR,
    _owner_top50, deliver_market_data_files, final_json_prompt, render_short_prompt)
from agent.neurobro_reply import ReplyIncomplete, entry_sl_analysis, parse_reply_for_payload
from tests import test_native_browser_hook as browser
from tests.test_agent_closed_candles_200 import NOW, native_context_200
from tests.test_top50_release import OP
from worker.neuroapi import SETUP_SCHEMA_V4
from worker.top50_screening import ENTRY_SL_PROMPT, LEGACY_PROMPT


def prompt(symbol):
    # Already-sealed entry/SL requests retain their original public framing.
    return ENTRY_SL_PROMPT.replace('[COIN]', symbol)


class EntrySLBrowserTests(unittest.TestCase):
    def setUp(self):
        self.payload = dict(operation=OP, marker='HARUN_' + 'a' * 32, output_schema=SETUP_SCHEMA_V4,
            prompt=prompt('BTCUSDT'), context=native_context_200(NOW))
        self.answer = dict(COIN='BTCUSDT', ARAH='LONG', ENTRY='65000.25', SL='64700')

    def test_initial_and_clarification_on_compact_csv_formatter(self):
        body = deepcopy(self.payload)
        for followup in (False, True):
            if followup:
                body['prompt'] = 'Di mana invalidasi struktur setelah sapuan wick?'
            initial = deepcopy(body)
            files = deliver_market_data_files(body['context'], now=NOW)
            formatted = body['prompt'] + CONTEXT_SEPARATOR + 'null' + SCHEMA_SEPARATOR + body['marker']
            compact = render_short_prompt(body, formatted, files, now=NOW)
            public = final_json_prompt(body, compact, entry_sl_followup=followup)
            self.assertEqual(body, initial)
            self.assertNotRegex(public, r'(?i)\b(?:TP|RR|RISK REWARD|Risk Manager)\b|1:2')
            self.assertEqual(public.count(body['marker']), 1)
            self.assertEqual(public.count('200 candle tertutup'), 0 if followup else 1)
            self.assertEqual(public.count('Lampiran: chart asli 1H/15M'), 1)
            self.assertIn('"ENTRY":"harga","SL":"harga"', public)
            self.assertIn('"ENTRY":null,"SL":null', public)
            self.assertTrue(public.endswith(FINAL_JSON_REQUEST_ENDING))
            self.assertEqual(final_json_prompt(body, public, entry_sl_followup=followup), public)
            if followup:
                self.assertTrue(public.startswith(body['prompt']))
            else:
                self.assertEqual(public, 'Acuan percakapan: ' + body['marker'] + '\n\n' + body['prompt'])

    def test_only_the_bound_new_request_may_omit_target(self):
        self.assertTrue(entry_sl_analysis(self.payload))
        old = dict(self.payload, prompt=LEGACY_PROMPT.replace('[COIN]', 'BTCUSDT'))
        self.assertTrue(_owner_top50(old))
        self.assertIn('RISK REWARD 1:2', final_json_prompt(old, old['marker']))
        for body in (old, dict(self.payload, operation=OP + 'x'),
                     dict(self.payload, prompt=self.payload['prompt'] + ' '),
                     dict(self.payload, context={'symbol': 'ETHUSDT'})):
            self.assertFalse(entry_sl_analysis(body))
            with self.assertRaises(ReplyIncomplete):
                parse_reply_for_payload(json.dumps(self.answer), body)

    def test_long_short_and_hold_have_no_invented_levels(self):
        for side, stop in [('LONG', '64700'), ('SHORT', '65700')]:
            reply = json.dumps(dict(self.answer, ARAH=side, SL=stop))
            result = parse_reply_for_payload(reply, self.payload)
            self.assertEqual(result, dict(symbol='BTCUSDT', side=side, limit_entry=65000.25,
                stop_loss=int(stop), take_profit=None, risk_reward=None))
        hold = json.dumps(dict(self.answer, ARAH='HOLD', ENTRY=None, SL=None))
        result = parse_reply_for_payload('Tunggu konfirmasi candle 15m.\n' + hold, self.payload)
        self.assertEqual(result, dict(symbol='BTCUSDT', side='HOLD', limit_entry=None,
            stop_loss=None, take_profit=None, risk_reward=None))
        for text in ('CSV 15M belum terbaca.\n' + hold, 'Jika candle tutup maka LONG:\n' + json.dumps(self.answer),
                     'ENTRY: 65050\n' + json.dumps(self.answer), json.dumps(self.answer) + '\n' + hold):
            with self.subTest(text=text), self.assertRaises(ReplyIncomplete):
                parse_reply_for_payload(text, self.payload)

    def test_wrong_stop_and_ambiguous_or_missing_fields_fail_closed(self):
        for changes in (dict(SL='65100'), dict(SL='65000.25'), dict(SL='0'), dict(SL=None),
                        dict(ARAH='SHORT'), dict(COIN='ETHUSDT'), dict(ENTRY='65000–65100'),
                        dict(ENTRY=True), dict(ENTRY='65000.00000000000000001'),
                        dict(ARAH='HOLD', ENTRY=None), dict(QTY=1)):
            with self.subTest(changes=changes), self.assertRaises(ReplyIncomplete):
                parse_reply_for_payload(json.dumps(dict(self.answer, **changes)), self.payload)

    def ask(self, initial, final, question):
        case = browser.NativeFreshFollowupTests()
        self.addCleanup(case.doCleanups)
        case.harness()
        case.value.update(operation=OP, prompt=prompt('BTCUSDT'), output_schema=SETUP_SCHEMA_V4)
        before = deepcopy(case.value)
        turns = case.bridge._turns
        roles = {'native_user_role': 'user', 'native_assistant_role': 'assistant'}
        case.bridge._turns = lambda: [dict(row, role=roles[row['role']]) for row in turns()]
        case.bridge.initial, case.bridge.final = initial, final

        def review(request):
            action = 'CLARIFY' if request['reply'] == initial and question else 'COMPLETE'
            result = browser.client(action).request(request)
            if action == 'CLARIFY':
                result['decision']['question'] = question
            return result

        case.reasoner.request.side_effect = review
        result = case.ask()
        self.assertEqual(case.value, before)
        self.assertEqual(result['assistant_text'], final)
        self.assertEqual(result['output'], parse_reply_for_payload(final, self.payload))
        return case

    def test_complete_trade_is_reviewed_once_without_a_target_request(self):
        reply = 'SL di bawah swing low dan sapuan likuiditas.\n' + json.dumps(self.answer)
        case = self.ask(reply, reply, '')
        self.assertEqual((case.bridge.clicks, case.reasoner.request.call_count), (1, 1))
        case.refresh.assert_not_called()

    def test_missing_summary_and_clarification_use_new_footer(self):
        for question in ('', 'Mohon lengkapi TP agar RR 1:2.', 'Apakah SL sudah di luar sapuan wick?'):
            with self.subTest(question=question):
                case = self.ask('Belum ada SL struktural pada BTCUSDT.', json.dumps(self.answer), question)
                self.assertEqual((case.bridge.clicks, case.reasoner.request.call_count), (2, 2))
                text = case.bridge.messages[2]['text']
                self.assertTrue(text.endswith(FINAL_JSON_REQUEST_ENDING))
                self.assertEqual(text.count(FINAL_JSON_REQUEST_ENDING), 1)
                self.assertIn('"ENTRY":"harga","SL":"harga"', text)
                self.assertNotRegex(text, r'(?i)\b(?:TP|RR|RISK REWARD|Risk Manager)\b|1:2')
                if 'wick' in question:
                    self.assertTrue(text.startswith(question))
