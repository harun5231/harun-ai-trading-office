"""Offline native dialog finality; no model, provider, or exchange requests."""
from unittest import TestCase

from tests import test_native_browser_hook as native


class NativeDialogueFinalityTests(TestCase):
    def harness(self):
        case = native.NativeFreshFollowupTests()
        self.addCleanup(case.doCleanups)
        case.harness()
        return case

    def test_final_hold_with_future_condition_is_not_debated(self):
        case = self.harness()
        answer = ('COIN: BTCUSDT\nARAH: HOLD\nStruktur belum mendukung entry. '
                  'Jika likuiditas tersapu nanti, evaluasi pada setup baru.')
        case.bridge.initial = answer
        result = case.ask()
        self.assertEqual(result['assistant_text'], answer)
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual(case.bridge.clicks, 1)
        case.refresh.assert_not_called()
        case.reasoner.request.assert_not_called()

    def test_author_final_hold_is_not_changed_by_mini_complete(self):
        case = self.harness()
        answer = 'COIN: BTCUSDT\nARAH: HOLD\nMomentum melemah, tidak ada entry yang layak.'
        case.bridge.initial = answer
        case.reasoner = native.client('COMPLETE')
        case.hook.client = case.reasoner
        result = case.ask()
        self.assertEqual(result['assistant_text'], answer)
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual(case.bridge.clicks, 1)
        case.refresh.assert_not_called()

    def test_final_hold_at_candle_boundary_does_not_request_a_new_setup(self):
        from tests.test_agent_closed_candles_200 import native_context_200
        case = self.harness()
        boundary = (case.now // 900 + 1) * 900
        case.now = boundary - .1
        case.value['context'] = native_context_200(case.now)
        original = case.bridge.after_click
        def complete_after_boundary(bridge):
            original(bridge)
            case.now = boundary + .1
        case.bridge.after_click = complete_after_boundary
        answer = 'COIN: BTCUSDT\nARAH: HOLD\nStruktur saat ini belum layak.'
        case.bridge.initial = answer
        result = case.ask()
        self.assertEqual(result['assistant_text'], answer)
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual(case.bridge.clicks, 1)
        case.refresh.assert_not_called()

    def test_captured_fil_perpetual_hold_finishes_before_freshness_refresh_or_mini(self):
        import json
        from pathlib import Path
        from tests.test_agent_closed_candles_200 import native_context_200
        case=self.harness();saved=json.loads((Path(__file__).parent/'fixtures/neurobro_fil_captured_hold_20261110.json').read_text())
        answer=saved['verbatim_summary_fragment'];case.bridge.initial=answer
        boundary=(case.now//900+1)*900;case.now=boundary-.1
        case.value['context']=native_context_200(case.now)
        case.value['context']['symbol']='FILUSDT'
        for frame in case.value['context']['timeframes'].values():frame['symbol']='FILUSDT'
        for row in case.initial:row['symbol']='FILUSDT'
        original=case.bridge.after_click
        def cross_boundary(bridge):
            original(bridge);case.now=boundary+.1
        case.bridge.after_click=cross_boundary
        result=case.ask()
        self.assertEqual(result['assistant_text'],answer);self.assertEqual(result['output']['side'],'HOLD')
        self.assertEqual(result['output']['symbol'],'FILUSDT');self.assertEqual(case.bridge.clicks,1)
        case.refresh.assert_not_called();case.reasoner.request.assert_not_called()

    def test_unresolved_wick_clarification_never_accepts_parsed_setup(self):
        case = self.harness()
        answer = ('COIN: BTCUSDT\nARAH: SHORT\nENTRY: 65000\nTP: 64000\nSL: 65010')
        case.bridge.initial = case.bridge.final = answer
        original = case.reasoner.request.side_effect
        def review(request):
            response = original(request)
            response['decision']['question'] = ('SL 65010 berada di bawah swing 65100 pada chart. '
                'Apa dasar invalidasinya dan bagaimana menghindari sapuan wick?')
            return response
        case.reasoner.request.side_effect = review
        with self.assertRaises(native.OutcomeUnknown):
            case.ask()
        self.assertEqual(case.bridge.clicks, 2)
        self.assertEqual(case.reasoner.request.call_count, 2)
        # The fresh material provider is consulted before comparing source
        # hashes. Its unchanged answer is rejected before a second upload or
        # Send; a genuinely changed chart can support another useful review.
        self.assertEqual(case.refresh.call_count, 2)
        self.assertEqual(len(case.bridge.uploads), 1)
        self.assertEqual(case.bridge.messages[-1]['text'], answer)

    def test_screening_json_in_analysis_cannot_reuse_a_stale_native_setup_card(self):
        from types import SimpleNamespace
        from agent.binance_website_chart import SOURCE
        from agent.native_data_files import FINAL_JSON_REQUEST_ENDING
        case = self.harness()
        # A completed old native card is not the present author's decision.
        # Use the production cache-enabled branch and its real material guard.
        case.hook.prompt_cache = SimpleNamespace(read=lambda _: True)
        case.refresh.expected_source = SOURCE
        for evidence in (case.initial, case.fresh['chart_evidence']):
            for row in evidence:row['source'] = SOURCE
        case.bridge.initial = '{"SYMBOLS":["BTCUSDT"]}'
        case.bridge.final = ('Struktur saat ini belum layak, keputusan akhir HOLD.\n'
            '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}')
        stale = {'symbol': 'BTCUSDT', 'side': 'LONG', 'entry_price': 65000,
            'stop_loss': 64900, 'take_profit': 65200, 'risk_reward': 2}
        case.module.exact_json.side_effect = None
        case.module.exact_json.return_value = stale
        case.reasoner = native.client('COMPLETE'); case.hook.client = case.reasoner
        result = case.ask()
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual(result['assistant_text'], case.bridge.final)
        self.assertEqual(case.bridge.messages[1]['text'], case.bridge.initial)
        self.assertEqual(case.bridge.clicks, 2); case.refresh.assert_called_once()
        case.reasoner.request.assert_called_once()
        question = case.bridge.messages[2]['text']
        self.assertIn('COIN, ARAH, ENTRY, TP, SL', question)
        self.assertTrue(question.endswith(FINAL_JSON_REQUEST_ENDING))
        self.assertEqual(stale['side'], 'LONG')  # Original evidence remains untouched.

    def test_unresolved_parsed_setup_is_not_reviewed_again_after_restart(self):
        from tests.test_native_dialogue_no_progress import NativeDialogueNoProgressTests
        fixture = NativeDialogueNoProgressTests()
        self.addCleanup(fixture.doCleanups)
        case, root = fixture.harness()
        answer = ('COIN: BTCUSDT\nARAH: SHORT\nENTRY: 65000\nTP: 64000\nSL: 65010')
        case.bridge.initial = case.bridge.final = answer
        original = case.reasoner.request.side_effect
        def review(request):
            response = original(request)
            response['decision']['question'] = 'Apa dasar invalidasi SL 65010 terhadap swing dan wick?'
            return response
        case.reasoner.request.side_effect = review
        with self.assertRaises(native.OutcomeUnknown):
            case.ask()
        calls = case.reasoner.request.call_count
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, 'NEUROBRO_CLARIFICATION_NO_PROGRESS'):
                fixture.resume(case)
            self.assertEqual(case.reasoner.request.call_count, calls)



class Top50ReviewTests(TestCase):
    """Real closure with a mocked Mini and DOM; no network or orders."""
    def harness(self, first, question=None, *, cross_boundary=False, final=None):
        from pathlib import Path
        import copy
        from tests.test_agent_closed_candles_200 import native_context_200
        case = native.NativeFreshFollowupTests()
        self.addCleanup(case.doCleanups)
        case.harness()
        case.value['operation'] = '2026-12-08:robot-v9:0:analysis-v9:BTCUSDT'
        # Exact owner prompt, not a test-only flag enabling the new path.
        case.value['prompt'] = (Path(__file__).resolve().parents[1] / 'worker/top50_analysis_prompt.txt'
            ).read_text().strip().replace('[COIN]', 'BTCUSDT')
        from agent.native_data_files import _owner_top50
        self.assertTrue(_owner_top50(case.value))
        old_turns = case.bridge._turns
        def turns():
            rows = old_turns()
            for index, row in enumerate(rows):
                row['role'] = 'assistant' if index % 2 else 'user'
            return rows
        case.bridge._turns = turns
        # This basic harness's native first-message reader expects native roles;
        # the delegated hook reads canonical roles through the same turn source.
        case.bridge.initial = first
        case.bridge.final = final or 'COIN: BTCUSDT\nARAH: HOLD\nTunggu penutupan candle baru.'
        requests = []
        def mini(request):
            requests.append(copy.deepcopy(request))
            clarify = bool(question and request['reply'] == first)
            return dict(schema_version=1,ok=True,authority='DIALOGUE_CONTROL_ONLY',trading_authority=False,
                **{key:request[key] for key in ('request_id','conversation_id','phase','reply_sha256')},
                needs_followup=clarify,reason='DIALOGUE_DECISION',
                decision=dict(action='CLARIFY' if clarify else 'HOLD',symbols=[],question=question if clarify else ''))
        case.reasoner.request.side_effect = mini
        if cross_boundary:
            boundary = (case.now // 900 + 1) * 900
            case.now = boundary - .1
            case.value['context'] = native_context_200(case.now)
            on_click = case.bridge.after_click
            def initial_click(bridge):
                on_click(bridge)
                case.now = boundary + .1
            case.bridge.after_click = initial_click
        return case, requests

    def test_final_hold_is_read_by_mini_without_a_new_message_even_across_candle(self):
        reply = 'COIN: BTCUSDT\nARAH: HOLD\nStruktur baru dan penutupan candle masih diperlukan.'
        case, requests = self.harness(reply, cross_boundary=True)
        self.assertEqual(case.ask()['output']['side'], 'HOLD')
        self.assertEqual(case.bridge.clicks, 1)
        case.refresh.assert_not_called()
        self.assertEqual([item['reply'] for item in requests], [reply])
        self.assertEqual(requests[0]['market_context']['observed_at'], case.value['context']['fetched_at'])
        self.assertTrue(requests[0]['analysis_snapshot'])

    def test_unanswered_rr_and_data_request_follow_same_coin_and_preserve_previous_turn(self):
        for reason, question in (
            ('RR di harga sekarang belum cukup.', 'Adakah level limit yang sudah layak dengan RR 1:2?'),
            ('CSV belum terbaca.', 'Aku kirim ulang CSV. Apakah bagian yang kurang sekarang terbaca?'),
        ):
            with self.subTest(reason=reason):
                reply = 'COIN: BTCUSDT\n' + reason + '\nARAH: HOLD'
                case, requests = self.harness(reply, question)
                self.assertEqual(case.ask()['output']['side'], 'HOLD')
                self.assertEqual(case.bridge.clicks, 2)
                self.assertEqual(len(requests), 2)
                self.assertEqual(requests[1]['conversation_context']['turns'][1]['text'], reply)
                sent = requests[1]['conversation_context']['turns'][2]['text']
                if 'CSV' in question:
                    self.assertTrue(sent.startswith('Gunakan hanya chart 1H dan 15M'))
                    self.assertNotIn('CSV', sent.upper())
                else:
                    self.assertTrue(sent.startswith(question))
                self.assertEqual(requests[1]['market_context']['symbol'], 'BTCUSDT')
                case.refresh.assert_called_once()

    def test_exact_already_sent_question_is_not_sent_again(self):
        reply = 'COIN: BTCUSDT\nARAH: HOLD\nRR di harga sekarang belum cukup.'
        case, _ = self.harness(reply, 'Apakah masih ada level limit yang layak?', final=reply)
        with self.assertRaises(native.OutcomeUnknown):
            case.ask()
        self.assertEqual(case.bridge.clicks, 2)
        case.refresh.assert_called_once()
