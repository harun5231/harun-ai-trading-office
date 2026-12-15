"""Offline replay of a readable Top 50 market HOLD; never contacts Neurobro."""
from contextlib import nullcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agent import native_browser_hook as hook, neurobro_reply as a
from tests import test_native_browser_hook as native
from worker.neuroapi import SETUP_SCHEMA_V4
from worker.top50_screening import prompt

coin = 'BLESSUSDT'
pl = dict(operation='2026-12-08:robot-v9:0:analysis-v9:'+coin,
          context={'symbol':coin}, prompt=prompt(coin), output_schema=SETUP_SCHEMA_V4)
foot = json.dumps(dict(COIN=coin, ARAH='HOLD', ENTRY=None, TP=None, SL=None))
v='''Lampiran terbaca dan konsisten pada candle yang bisa dibandingkan. Keputusan saya: HOLD $BLESSUSDT - penurunan tajam setelah wick puncak belum memberi konfirmasi entry 15M dengan SL teknikal dan RR minimal 1:2.

CSV 15M terakhir yang tertutup: 19:30–19:44:59 UTC, close $0,018907. Pada acuan 19:47 UTC, candle 15M berikutnya dan candle 1H yang mulai pukul 19:00 masih berjalan; kuotasi screenshot sekitar $0,018901 bukan close candle yang sudah final.

OHLC candle 1H pukul 18:00 cocok dengan agregasi empat candle 15M pada jam yang sama. Data 15M tertutup pukul 19:00–19:44 juga selaras dengan rentang candle 1H berjalan sejauh itu. Jadi selisih harga tampilan langsung dan close CSV tidak dengan sendirinya menandakan data salah.

Harga sempat menyentuh $0,024962, lalu jatuh ke low $0,017608 dengan volume besar. Candle yang belum selesai dan volatilitas ekstrem membuat entry sekarang rentan tersapu wick; saya tidak menetapkan level ENTRY, TP, atau SL tanpa setup yang memenuhi rasio risiko/imbalan.'''
q=v+"\n\n"+foot

class ResolvedAttachmentHoldTests(unittest.TestCase):
    def test_clarification_matches_native_suffix_without_absorbing_a_new_question(self):
        from agent.native_analysis_receipt import _posted_ranked_clarification
        from agent.native_data_files import CONTEXT_SEPARATOR

        question = 'Bisa pertegas titik invalidasi?'
        symbol = 'BTCUSDT'
        footer = ('BTCUSDT — Binance Futures USDT Perpetual. '
                  'Lampiran: chart asli 1H/15M dan CSV masing-masing 200 candle tertutup. '
                  'Jika bahan belum terbaca, sebutkan bagian yang perlu diperbaiki.')
        suffix = '\n\n' + footer + '\n\n' + 'Akhiri jawaban dengan JSON.'
        self.assertTrue(_posted_ranked_clarification(question, question, symbol))
        self.assertTrue(_posted_ranked_clarification(question + suffix, question, symbol))
        new_suffix = suffix.replace(' dan CSV masing-masing 200 candle tertutup', '')
        self.assertTrue(_posted_ranked_clarification(question + new_suffix, question, symbol))
        self.assertFalse(_posted_ranked_clarification(question + new_suffix, question, 'ETHUSDT'))
        self.assertTrue(_posted_ranked_clarification(question + CONTEXT_SEPARATOR + '{}', question, symbol))
        longer = question + '\n\n' + 'Jelaskan juga alasan level ENTRY.' + suffix
        self.assertFalse(_posted_ranked_clarification(longer, question, symbol))

    def test_received_clarification_reuses_review_after_chart_interval_changes(self):
        from agent.dialogue_service import dialogue_operation_memo
        from agent.native_analysis_receipt import digest, read_reviews

        class ChartRefreshReached(Exception):
            pass

        case = native.NativeFreshFollowupTests()
        case.harness()
        day = '2026-12-10'
        case.value.update(operation=day + ':robot-v9:0:analysis-v9:BTCUSDT',
                          prompt=prompt('BTCUSDT'), output_schema=SETUP_SCHEMA_V4)
        case.bridge.initial = 'BTCUSDT masih perlu konfirmasi struktur sebelum keputusan final.'
        previous = case.bridge._turns
        roles = {'native_user_role': 'user', 'native_assistant_role': 'assistant'}
        case.bridge._turns = lambda: [dict(row, role=roles[row['role']]) for row in previous()]

        def clarify(request):
            result = {key: request[key] for key in ('request_id', 'conversation_id', 'phase', 'reply_sha256')}
            return dict(result, schema_version=1, ok=True, authority='DIALOGUE_CONTROL_ONLY',
                        trading_authority=False, needs_followup=True, reason='DIALOGUE_DECISION',
                        decision=dict(action='CLARIFY', symbols=[], question=a._ATTACHMENT_FALLBACK_QUESTION))

        model = Mock(side_effect=clarify)
        memo = {}

        def mini(request):
            key = digest(dialogue_operation_memo(request))
            if key not in memo:
                memo[key] = model(request)
            return memo[key]

        case.reasoner.request.side_effect = mini
        case.refresh.side_effect = ChartRefreshReached
        with TemporaryDirectory() as base:
            root = Path(base)
            case.hook.daily_room = SimpleNamespace(conversation_id='neurobro:' + day + ':' + 'b' * 32,
                                                    store=SimpleNamespace(root=root),
                                                    operation=lambda _: nullcontext())
            with self.assertRaises(native.OutcomeUnknown):
                case.ask()
            self.assertEqual(len(read_reviews(root, case.value)), 1)
            self.assertEqual(case.refresh.call_count, 1)
            rows = case.bridge._turns()
            seed = dict(rows=rows, prompt=rows[0]['text'], turn_names=[rows[0]['attachments']],
                        followup_intents=[], bound_charts=case.initial)
            case.now += 3600
            case.module.user_prompt = Mock(wraps=case.module.user_prompt)
            case.bridge.operation_deadline = 80
            case.bridge._operation_contract = case.bridge._dom_contract
            with self.assertRaises(ChartRefreshReached):
                case.hook._ask(case.value, case.gate, deadline=80, chart_evidence=case.initial, _received=seed)
            case.module.user_prompt.assert_not_called()
            model.assert_called_once()
            self.assertEqual(case.reasoner.request.call_count, 2)
            self.assertEqual(case.refresh.call_count, 2)
            self.assertEqual(case.bridge.clicks, 1)
            self.assertEqual(len(read_reviews(root, case.value)), 1)

    def test_real_replay_browser_and_restored_review_no_second_send(self):
        case=native.NativeFreshFollowupTests()
        case.harness()
        case.value['context']=json.loads(json.dumps(case.value['context']).replace('BTCUSDT',coin))
        case.value.update(operation=pl['operation'],prompt=pl['prompt'])
        for chart in case.initial:chart['symbol']=coin
        case.bridge.initial=q
        previous=case.bridge._turns
        case.bridge._turns=lambda:[dict(row,role={'native_user_role':'user','native_assistant_role':'assistant'}[row['role']])for row in previous()]
        def outcome(req):
            return {**{key:req[key] for key in ('request_id','conversation_id','phase','reply_sha256')},
             'schema_version':1,'ok':True,'authority':'DIALOGUE_CONTROL_ONLY','trading_authority':False,
             'decision':{'action':'CLARIFY','symbols':[],'question':a._ATTACHMENT_FALLBACK_QUESTION},
             'needs_followup':True,'reason':'DIALOGUE_DECISION'}
        case.reasoner.request=Mock(side_effect=outcome)
        case.hook.client=case.reasoner
        from agent import native_analysis_receipt as receipts
        roles_room=pl['operation'][:10]
        room_id='a'*32
        case.hook.daily_room=SimpleNamespace(conversation_id='neurobro:'+roles_room+':'+room_id,
            store=SimpleNamespace(root=Path('/fixture-no-files')),operation=lambda _payload:nullcontext())
        memory=[]
        def retain(root,payload,request,response,turns,*,context,observed_at,model_operation=None):
            raw= dict(schema_version=1,kind=receipts.KIND,operation=payload['operation'],
                request_sha256=payload['request_sha256'],payload_sha256=receipts.digest(payload),
                request_id=request['request_id'],reply_sha256=request['reply_sha256'],
                context_sha256=receipts.digest(context),conversation_id=request['conversation_id'],phase='ANALYSIS',
                request=request,response=response,transcript_sha256=receipts.digest(turns),observed_at=observed_at)
            raw_size=len(json.dumps(raw,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode())
            memory.append(dict(value=raw,sha256=receipts.digest(raw),bytes=raw_size))
            return raw
        with patch.object(receipts,'persist_review',side_effect=retain),patch.object(receipts,'read_reviews',side_effect=lambda *_:memory):
            out=case.ask()
            assert out['output']['side']=='HOLD' and out['assistant_text']==q
            assert case.bridge.clicks==1 and case.bridge.uploads==[] and case.reasoner.request.call_count==1
            assert not case.refresh.called
            evidence=case.bridge._turns()
            seed=dict(rows=evidence,prompt=evidence[0]['text'],
                turn_names=[evidence[0]['attachments']],followup_intents=[],bound_charts=case.initial)
            case.bridge.operation_deadline=80
            case.bridge._operation_contract=case.bridge._dom_contract
            for _ in range(2):
                result=case.hook._ask(case.value,case.gate,deadline=80,chart_evidence=case.initial,_received=seed)
                assert result['assistant_text']==q and result['output']['side']=='HOLD'
            assert case.bridge.clicks==1 and case.bridge.uploads==[] and case.reasoner.request.call_count==1
            assert len(memory)==1 and memory[0]['value']['response']['decision']['action']=='CLARIFY'
        # Cryptographic worker approval requires exact same native scope and actual Mini receipt.
        from worker import analysis_response_recovery as recovery
        proof=dict(rows=evidence,room=dict(day=roles_room,room_id=room_id),review_receipts=memory,finished_at=case.now)
        ctx=receipts.digest(case.value['context'])
        assert recovery._approval(proof,case.value,ctx,out['output'],require_mini=True) is True
        assert recovery._approval({**proof,'review_receipts':[]},case.value,ctx,out['output'],require_mini=True) is False
        assert recovery._approval(proof,{**case.value,'request_sha256':'b'*64},ctx,out['output'],require_mini=True) is False
        assert recovery._approval(proof,case.value,'b'*64,out['output'],require_mini=True) is False
        assert recovery._approval(proof,case.value,ctx,{**out['output'],'side':'LONG'},require_mini=True) is False

    def test_market_hold_is_distinct_from_actual_missing_files_or_price_only(self):
        self.assertEqual(a.parse_reply_for_payload(q, pl)['side'], 'HOLD')
        self.assertTrue(a.confirmed_readable_market_hold(q, coin))
        source_utc='Karena tidak ada data lampiran yang tervalidasi tepat pada acuan 00:00 UTC, saya memilih HOLD dan tidak mengarang ENTRY, TP, atau SL. Untuk analisis pada waktu lain, kirim screenshot bertimestamp UTC dan CSV yang berakhir pada candle tertutup di waktu snapshot yang sama.'
        volume='Chart dan kedua CSV terbaca. Ada satu ketidakcocokan nyata: volume empat candle 15M berbeda. Untuk mencocokkan harga live, waktu snapshot kedua chart perlu disamakan karena screenshot dapat diambil pada momen berbeda.\n\nSaya pilih HOLD - lonjakan volatilitas dan candle berjalan belum memberi setup terkonfirmasi dengan SL teknikal dan RR minimal 1:2. Periksa selisih volume dan samakan waktu ekspor CSV dengan snapshot sebelum analisis ulang.'
        assert a.confirmed_readable_market_hold(volume+'\n'+foot,coin)
        assert not a.confirmed_readable_market_hold(source_utc+'\n'+foot,coin)
        assert not a.confirmed_readable_market_hold('Lampiran terbaca dan konsisten. HOLD karena harga masuk kurang baik, RR pada harga ini belum mencapai 1:2.\n'+foot,coin)
        assert not a.confirmed_readable_market_hold(v+'\nCSV 15M belum dapat dibaca.\n'+foot,coin)
        assert not a.confirmed_readable_market_hold(v+'\nKecuali CSV 15M.\n'+foot,coin)
        assert not a.confirmed_readable_market_hold(v+'\nSaya sarankan LONG sekarang.\n'+foot,coin)
        assert not a.confirmed_readable_market_hold(v+'\n'+foot.replace('"ENTRY": null','"ENTRY": "1"'),coin)
        assert not a.confirmed_readable_market_hold(v+'\n'+foot.replace(coin,'BTCUSDT'),coin)
        try:
            a.parse_reply_for_payload(q,{**pl,'prompt':'different, legacy prompt'})
        except a.ReplyIncomplete:
            pass
        else:
            raise AssertionError('Legacy prompt should not acquire new exceptions')

    def test_same_bless_market_reply_recovered_once_and_advances_coordinator(self):
        from tests import test_top50_release as ranked
        from worker.analysis_response_recovery import recover_received_analysis, sha
        from worker.top50_screening import MODE

        case = ranked.RankedCoordinatorTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        fixture = case.fixture
        original_op = ranked.OP
        op = ranked.CYCLE + ':analysis-v9:' + coin
        fixture.context = json.loads(json.dumps(fixture.context).replace('BTCUSDT', coin))
        fixture.data = json.loads(json.dumps(fixture.data).replace('BTCUSDT', coin))
        fixture.body, serialized, fixture.request_hash = fixture.source.request_body(
            op, prompt(coin), SETUP_SCHEMA_V4, fixture.context)
        fixture.payload = {**fixture.body, 'request_sha256': fixture.request_hash}
        case.db.execute('UPDATE api_requests SET operation=?,body_hash=? WHERE operation=?',
                        (op, fixture.request_hash, original_op))
        case.db.execute('UPDATE robot_jobs SET operation=?,symbol=? WHERE operation=?',
                        (op, coin, original_op))
        case.db.execute('UPDATE research_browser_requests SET operation=?,request_sha256=?,marker=?,request_body=? WHERE operation=?',
                        (op, fixture.request_hash, fixture.body['marker'], serialized, original_op))
        case.db.execute('UPDATE robot_candidates SET id=?,symbol=? WHERE id=?', (op, coin, original_op))
        case.db.execute('UPDATE robot_cycles SET data=?', (json.dumps(fixture.data),))
        case.catalog = {coin: dict(case.catalog['BTCUSDT'], symbol=coin),
                        **{s: row for s, row in case.catalog.items() if s != 'BTCUSDT'}}
        case.rows[0]['symbol'] = coin
        ledger = ranked.freeze_snapshot(ranked.AT, {'symbols': list(case.catalog.values())},
                                         case.rows, checked_at=ranked.AT)
        binding = dict(operation=op, cycle=ranked.CYCLE, symbol=coin, rank=1,
                       day=ranked.DAY, sha=ledger['sha'])
        data = {**fixture.data, 'top50_rank': binding, 'top50_day':
                dict(mode=MODE, snapshot=ledger, next_idx=0, bindings={'1':binding}, outcomes={})}
        case.db.execute('UPDATE robot_cycles SET data=?', (json.dumps(data),))
        with patch.object(ranked.native, 'OP', op):
            evidence = fixture.fixture(reply=q, symbol=coin, mini_decision=dict(
                action='CLARIFY', symbols=[], question=a._ATTACHMENT_FALLBACK_QUESTION))
            self.assertEqual(recover_received_analysis(fixture.provider, evidence, now=ranked.NOW), 'RESUME_CACHED')
            verified = fixture.row('research_browser_responses')
            self.assertEqual(verified['assistant_sha256'], sha(q))
            module, first = fixture.coordinator()
            case.install(module, first)
            first.neuro.ask = fixture.forbid
            first.neuro.observe_received_analysis = fixture.forbid
            self.assertEqual(case.tick(module, first)['bot_status'], 'HOLD')
            self.assertEqual(fixture.row('research_browser_responses'), verified)
            self.assertEqual(case.snapshot()['next_idx'], 0)

            module2, restarted = fixture.coordinator()
            case.install(module2, restarted)
            restarted.analyze = Mock(return_value={'bot_status':'ANALYZING'})
            restarted.neuro.ask = fixture.forbid
            restarted.neuro.observe_received_analysis = fixture.forbid
            self.assertEqual(case.tick(module2, restarted)['wait_reason'], 'TOP50_RANK_COMPLETE')
            self.assertEqual(case.tick(module2, restarted)['bot_status'], 'ANALYZING')
            self.assertEqual(restarted.analyze.call_args.args[2], 'HYPEUSDT')
            self.assertEqual(case.snapshot()['next_idx'], 1)
            self.assertEqual(case.snapshot()['outcomes'], {'1':'HOLD'})
            self.assertEqual(case.db.execute(
                'SELECT count(*) FROM order_intents WHERE candidate_id=?', (op,)).fetchone()[0], 0)
            self.assertEqual(case.db.execute(
                'SELECT count(*) FROM research_browser_responses WHERE operation=?', (op,)).fetchone()[0], 1)
