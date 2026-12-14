"""Offline regression for the redacted EDENUSDT dialogue in 48963124255."""
from copy import deepcopy
import unittest
from unittest.mock import Mock

from agent.native_analysis_receipt import persist_review, read_reviews
from agent.native_market_context import convert_native_market_context
from agent.ranked_market_hold import answered_limit_hold
from tests import test_native_browser_hook as browser, test_top50_release as ranked
from worker import analysis_response_recovery as recovery
from worker.neuroapi import SETUP_SCHEMA_V4
from worker.top50_screening import LEGACY_PROMPT, prompt

PRIOR = 'Neurobro, konfirmasi lagi kemungkinan LIMIT ENTRY 15m untuk EDENUSDT dengan RISK REWARD minimal 1:2.'
REPEAT = 'Tolong nilai kemungkinan LIMIT ENTRY pada EDENUSDT yang memenuhi RISK REWARD minimal 1:2.'
FOOTER = '{"COIN":"EDENUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}'
# Use the requested 15m timeframe for the redacted #m in the offline fixture.
ANSWER = (
    'HOLD - tidak ada limit entry #m yang valid sekarang. Harga Binance Futures sekitar $#.#; '
    'CSV berakhir di $#.#, dengan low candle terakhir $#.# dan swing low sapuan wick di $#.#. '
    'Setelah jatuh dari $#.#, harga masih di bawah area resistance $#.#–$#.# dan belum '
    'menunjukkan sinyal entry dengan invalidasi struktural yang jelas.  '
    'SHORT: tunggu retest $#.#–$#.# disertai penolakan #m; letakkan SL di atas swing high/wick '
    'rejection yang terbentuk, lalu tetapkan TP sekurangnya #R. LONG: tunggu reclaim area '
    '$#.#–$#.# dan retest yang bertahan; invalidasi di bawah swing low retest, bukan tepat '
    'di level support yang rawan tersapu.  ⚖️ Neurobro adalah alat riset, bukan penasihat '
    'keuangan; analisis ini bisa keliru - keputusan trading dan risiko sepenuhnya tanggung jawabmu.  '
    + FOOTER).replace('#m', '15m')


def btc(text):
    # Also exercise a different ranked symbol in the existing native fixtures.
    return text.replace('EDENUSDT', 'BTCUSDT')


class AnsweredLimitTests(unittest.TestCase):
    def test_only_a_present_market_hold_resolves_the_repeated_question(self):
        turns = [dict(role='user', text=prompt('EDENUSDT')),
                 dict(role='assistant', complete=True, text='HOLD karena RR pada harga sekarang.'),
                 dict(role='user', text=PRIOR), dict(role='assistant', complete=True, text=ANSWER)]
        self.assertTrue(answered_limit_hold(turns, 'EDENUSDT', REPEAT))
        self.assertFalse(answered_limit_hold(turns[:1]+turns[-1:], 'EDENUSDT', REPEAT))
        self.assertFalse(answered_limit_hold(turns, 'EDENUSDT', 'Apakah kedua CSV terbaca?'))
        for answer in (btc(ANSWER), ANSWER.replace(FOOTER, '{'),
                       ANSWER.replace('null', '"1"', 1),
                       ANSWER.replace(FOOTER, 'CSV 15M belum terbaca. ' + FOOTER),
                       ANSWER.replace(FOOTER, 'Saya sarankan LONG sekarang. ' + FOOTER),
                       'HOLD karena RR pada harga saat ini belum cukup. ' + FOOTER):
            with self.subTest(answer=answer):
                self.assertFalse(answered_limit_hold(
                    turns[:-1]+[dict(turns[-1], text=answer)], 'EDENUSDT', REPEAT))

    def test_browser_allows_first_limit_question_then_stops_before_next_upload(self):
        case = browser.NativeFreshFollowupTests()
        case.harness()
        case.value.update(operation=ranked.OP, prompt=LEGACY_PROMPT.replace('[COIN]', 'BTCUSDT'),
                          output_schema=SETUP_SCHEMA_V4)
        case.bridge.initial = 'HOLD karena RR pada harga saat ini belum sesuai. BTCUSDT'
        case.bridge.final = btc(ANSWER)
        original = case.bridge._turns
        roles = {'native_user_role': 'user', 'native_assistant_role': 'assistant'}
        case.bridge._turns = lambda: [dict(row, role=roles[row['role']]) for row in original()]

        def clarify(request):
            result = browser.client().request(request)
            result['decision']['question'] = btc(REPEAT if request['reply'] == case.bridge.final else PRIOR)
            return result

        case.reasoner.request.side_effect = clarify
        result = case.ask()
        self.assertEqual(result['output']['side'], 'HOLD')
        self.assertEqual(result['assistant_text'], case.bridge.final)
        self.assertEqual((case.bridge.clicks, case.reasoner.request.call_count), (2, 2))
        case.refresh.assert_called_once()
        self.assertEqual(len(case.bridge.uploads), 1)

    def capture(self, *, reloaded=False, change=None, trade=False):
        case = ranked.RankedCoordinatorTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.bind_failed_rank()
        f = case.fixture
        reply = ('{"COIN":"BTCUSDT","ARAH":"LONG","ENTRY":"100","SL":"99","TP":"102"}'
                 if trade else btc(ANSWER))
        envelope = f.fixture(reply=reply, approval=False)
        proof = envelope['observation']
        proof['room_witness']['journal_url_matches'] = True
        rows = proof['rows']
        rows[2]['text'] = btc(PRIOR)
        entry = proof['receipt_files']['native.intent.json']
        entry['value']['followup_prompt_sha256'] = proof['file_tiles'][1]['prompt_sha256'] = recovery.sha(rows[2]['text'])
        entry.update(sha256=recovery.digest(entry['value']), bytes=len(recovery.wire(entry['value'], ascii=True)))
        retained = deepcopy(rows)
        if reloaded:
            # 48964946940: the room reload supplies fresh assistant IDs and the
            # original four attachment names must be recovered from each tile.
            for i, row in enumerate(rows):
                if i % 2:
                    row['id'] = 'reload-' + str(i)
                else:
                    del row['attachments']
        if change:
            change(retained)
        reply_sha = recovery.sha(reply)
        request_id = recovery.digest(dict(operation=ranked.OP, request_sha256=f.request_hash,
            reply_sha256=reply_sha, phase='ANALYSIS', transcript_sha256=recovery.digest(retained)))
        room = 'neurobro:' + ranked.DAY + ':' + proof['room']['room_id']
        request = dict(schema_version=1, request_id=request_id, phase='ANALYSIS', reply_sha256=reply_sha,
                       conversation_id=room, reply=reply, analysis_snapshot=True, deadline_epoch=ranked.NOW+50,
                       gate=dict(robot_on=True, native_dispatch_verified=True),
                       market_context=convert_native_market_context(f.context, now=f.context['fetched_at']),
                       conversation_context=dict(native_operation=ranked.OP,
                           native_request_sha256=f.request_hash, turns=retained))
        response = browser.client('COMPLETE' if trade else 'CLARIFY').request(request)
        if not trade:
            response['decision']['question'] = btc(REPEAT)
        persist_review(f.root.name, f.payload, request, response, retained, context=f.context, observed_at=ranked.NOW-20)
        proof['review_receipts'] = read_reviews(f.root.name, f.payload)
        return case, envelope

    def test_room_reload_cannot_change_context_or_rebind_a_trade(self):
        for field, change in (
                ('prior text', lambda r: r[1].update(text='Different reply')),
                ('attachment', lambda r: r[2]['attachments'].__setitem__(3, 'other.csv')),
                ('retained duplicate ID', lambda r: r[3].update(id=r[1]['id'])),
                ('live duplicate ID', None), ('wrong room', None), ('LONG', None)):
            with self.subTest(field=field):
                case, envelope = self.capture(reloaded=True, change=change, trade=field == 'LONG')
                f = case.fixture
                proof = envelope['observation']
                if field == 'live duplicate ID':
                    proof['rows'][3]['id'] = proof['rows'][1]['id']
                if field == 'wrong room':
                    proof['room_witness']['journal_url_matches'] = False
                with self.assertRaisesRegex(recovery.Review, 'ANALYSIS_MINI_APPROVAL_NOT_RETAINED'):
                    recovery.validate_observation(f.provider, f.seal(envelope), f.payload, f.created, now=ranked.NOW)

    def test_recovery_keeps_actual_clarify_receipt_and_consumes_hold_once(self):
        self.check_hold(reloaded=False)

    def test_reloaded_room_recovers_the_original_clarify_without_new_calls(self):
        self.check_hold(reloaded=True)

    def check_hold(self, *, reloaded):
        case, envelope = self.capture(reloaded=reloaded)
        f = case.fixture
        proof = envelope['observation']
        self.assertEqual(recovery.recover_received_analysis(f.provider, f.seal(envelope), now=ranked.NOW),
                         'RESUME_CACHED')
        module, co = f.coordinator()
        case.install(module, co)
        co.neuro.ask = co.neuro.observe_received_analysis = co.neuro.continue_received_analysis = f.forbid
        self.assertEqual(case.tick(module, co)['bot_status'], 'HOLD')
        co.analyze = Mock(return_value={'bot_status':'ANALYZING'})
        self.assertEqual(case.tick(module, co)['wait_reason'], 'TOP50_RANK_COMPLETE')
        self.assertEqual(case.tick(module, co)['bot_status'], 'ANALYZING')
        self.assertEqual(co.analyze.call_args.args[2], 'HYPEUSDT')
        self.assertEqual(case.snapshot()['outcomes'], {'1':'HOLD'})
        self.assertEqual(read_reviews(f.root.name, f.payload), proof['review_receipts'])
        self.assertEqual(proof['review_receipts'][0]['value']['response']['decision']['action'], 'CLARIFY')
        self.assertEqual(case.db.execute('SELECT count(*) FROM order_intents WHERE candidate_id=?',
                                         (ranked.OP,)).fetchone()[0], 0)
