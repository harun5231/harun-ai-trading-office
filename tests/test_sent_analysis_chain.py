"""An interrupted native ask may have several complete turns after its last checkpoint."""
import copy
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from agent import native_received_analysis as observer
from agent.native_analysis_material import retain_prepared
from agent.native_chart_followup import ReceiptStore, canonical, material_dispatch_provenance
from agent.native_daily_room import identities
from agent.neurobro_reply import public_analysis_prompt
from tests import test_generic_received_analysis as fixtures
from tests.test_agent_closed_candles_200 import native_context_200
from worker.top50_screening import prompt


class SentAnalysisChainTests(unittest.TestCase):
    def setUp(self):
        self.test = fixtures.GenericReceivedAnalysisTests()
        self.test.setUp()
        self.addCleanup(self.test.doCleanups)
        self.c = self.test.case
        self.test.bind_first_prompt_identity()
        self.c.raw.session_observation = lambda: {'reason': self.c.status}
        self.c.raw.messages = self.c.raw.messages[:6]
        self.before = identities(self.c.raw._turns())
        with self.c.room.store.open() as db:
            db.execute("UPDATE daily_rooms SET state='SENT', anchors=?", (json.dumps(self.before),))
        self.turns = []
        self.intents = []

    def append(self, symbol='ZECUSDT'):
        number = len(self.turns)//2
        now = 1793871126 + 20*number
        ctx = native_context_200(now)
        ctx['symbol'] = symbol
        for item in ctx['timeframes'].values():
            item['symbol'] = symbol
        if not number:
            operation = '2026-11-05:robot-v9:0:analysis-v9:'+symbol
            body = dict(self.test.payload, operation=operation, context=ctx,
                        prompt=prompt(symbol), marker='HARUN_'+observer.text_sha(operation)[:32])
            del body['request_sha256']
            self.payload = dict(body, request_sha256=observer.digest(body))
            self.test.request = dict(action=observer.GENERIC_ACTION, payload=self.payload)
            text = public_analysis_prompt(self.payload)
            cache = dict(schema_version=1, operation=operation, payload_sha256=observer.native_digest(self.payload),
                         model_request_id='a'*64, rendered_prompt=text, rendered_sha256=observer.text_sha(text))
            path = self.c.root/self.c.cache._name(self.payload)
            path.write_bytes(canonical(cache))
            path.chmod(0o600)
        else:
            text = f'Konfirmasi struktur {symbol} {number}. Akhiri dengan JSON final.'
        p = self.payload
        charts = [dict(symbol=symbol, timeframe=tf, source='BINANCE_USDM_FUTURES_WEBSITE_SCREENSHOT',
                       sha256=observer.text_sha(f'{number}-{tf}'), bytes=3000,
                       captured_at=datetime.fromtimestamp(now,timezone.utc).isoformat()) for tf in ('15m','1h')]
        names = [p['marker']+'-'+r['timeframe']+'-'+r['sha256'][:12]+'.png' for r in charts]
        bound = [dict(r, attachment_id='native:'+r['sha256']) for r in charts]
        retain_prepared(self.c.root, dict(p, context=ctx, prompt=p['prompt'] if not number else text),
                        bound, names, [], text, observed_at=now, retain_context=True)
        if not number:
            self.initial = charts
        else:
            intent = dict(schema_version=1, kind='NATIVE_200_CHART_FOLLOWUP', operation=p['operation'],
                request_sha256=p['request_sha256'], marker=p['marker'], followup_sequence=number,
                original_payload_sha256=observer.native_digest(p),
                initial_context_sha256=observer.native_digest(p['context']),
                followup_context_sha256=observer.native_digest(ctx),
                initial_prompt_sha256=observer.text_sha(self.turns[0]['text']),
                initial_reply_sha256=observer.text_sha(self.turns[-1]['text']),
                initial_turns_sha256=observer.native_digest(self.turns),
                followup_prompt_sha256=observer.text_sha(text),
                previous_followup_intent_sha256=observer.native_digest(self.intents[-1]) if self.intents else None,
                conversation_url_sha256=observer.text_sha(self.c.raw.page.url),
                initial_chart_evidence=self.initial, initial_attachment_names=self.turns[0]['attachments'],
                followup_chart_evidence=bound, followup_attachment_names=names,
                observed_at=now, closed_candles_total=400, closed_candles_per_timeframe=200,
                material_send_check=material_dispatch_provenance(ctx,charts,now=now))
            ReceiptStore(self.c.root,monotonic=lambda:1,wall_clock=lambda:now)(stage='INTENT',receipt=intent,deadline=5)
            self.intents.append(intent)
        reply = dict(role='assistant', text=f'Penjelasan {symbol} — {number}', complete=True, id='a-'+str(number))
        self.turns += [dict(role='user', text=text, attachments=names), reply]
        self.c.raw.messages += [dict(role='user', text=text, attachments=['UNCONFIRMED'], display_names=names), reply]

    def journal(self):
        with self.c.room.store.open() as db:
            state, anchors = db.execute("SELECT state,anchors FROM daily_rooms").fetchone()
            return state, json.loads(anchors)

    def intent_file(self, sequence=1):
        prefix = observer.native_digest({k:self.payload[k] for k in ('operation','request_sha256')})
        return self.c.root/'dialogue-200-followup'/(prefix+('' if sequence==1 else '.'+str(sequence))+'.intent.json')

    def assert_sealed(self):
        result = self.test.invoke()
        proof = result['observation']
        self.assertFalse(proof['errors'])
        self.assertEqual(proof['stable_snapshot_reads'],4)
        self.assertEqual(proof['room_recovery']['state'],'SEALED')
        self.assertEqual(proof['room_recovery']['preserved_prefix_count'],len(self.before))
        self.assertEqual(self.journal(),('BOUND',identities(self.c.raw._turns())))
        self.assertEqual(len(proof['file_tiles']),len(self.turns)//2)
        self.assertFalse(result['operation_completed'])
        self.assertNotIn('output',result)
        self.assertEqual((proof['provider_messages'],proof['uploads'],proof['orders_sent'],proof['model_calls']),(0,0,0,0))
        self.assertEqual(self.c.raw.clicks,0)
        again = self.test.invoke()
        self.assertFalse(again['observation']['errors'])
        self.assertNotIn('room_recovery',again['observation'])

    def test_one_clarification_after_last_checkpoint(self):
        self.append()
        self.append()
        self.assert_sealed()

    def test_complete_receipt_binds_final_answer_and_room(self):
        self.append()
        self.append()
        text = self.turns[-1]['text']
        ident = 'dom-'+observer.text_sha(self.c.raw.page.url+'\n'+self.payload['marker']+'\n'+text)
        closed = dict(self.intents[0], intent_sha256=observer.native_digest(self.intents[0]),
                      final_reply_sha256=observer.text_sha(text), response_id=ident)
        path = self.intent_file().with_name(self.intent_file().name.replace('.intent.', '.complete.'))
        path.write_bytes(canonical(dict(closed,response_id=self.turns[-1]['id'])))
        path.chmod(0o600)
        self.test.invoke()
        self.assertEqual(self.journal(),('SENT',self.before))
        path.write_bytes(canonical(closed))
        self.assert_sealed()

    def test_no_seal_when_followup_context_is_missing_or_misbound(self):
        self.append()
        self.append()
        original = self.intents[0]
        self.intent_file().write_bytes(canonical(dict(original,followup_context_sha256='a'*64)))
        self.test.invoke()
        self.assertEqual(self.journal(),('SENT',self.before))
        self.intent_file().write_bytes(canonical(original))
        for path in self.c.root.glob('analysis-prepared-*.json'):
            if not json.loads(path.read_bytes())['original_request_matches_material']:
                path.unlink()
        self.test.invoke()
        self.assertEqual(self.journal(),('SENT',self.before))

    def test_several_pairs_on_another_symbol(self):
        for _ in range(4):
            self.append('BTCUSDT')
        self.assert_sealed()

    def test_foreign_or_incomplete_turn_changed_id_or_missing_chart_stays_sent(self):
        self.append()
        self.append()
        saved = copy.deepcopy(self.c.raw.messages)
        for index, delta in ((7,dict(complete=False)),(7,dict(id='changed')), (7,dict(text='other')),
                             (7,dict(id='a-1')), (9,dict(complete=False)), (9,dict(id='older')),
                             (6,dict(display_names=[])), (8,dict(display_names=[])),
                             (8,dict(text='unrelated')), (3,dict(text='foreign room'))):
            with self.subTest(index=index,delta=delta):
                self.c.raw.messages = copy.deepcopy(saved)
                self.c.raw.messages[index].update(delta)
                result = self.test.invoke()
                self.assertFalse(result['operation_completed'])
                self.assertEqual(self.journal(),('SENT', self.before))

    def test_broken_earlier_intent_or_changed_material_does_not_seal(self):
        for _ in range(3):
            self.append()
        for key in ('previous_followup_intent_sha256','initial_reply_sha256','initial_turns_sha256',
                    'initial_context_sha256','conversation_url_sha256','original_payload_sha256',
                    'followup_prompt_sha256','initial_prompt_sha256'):
            with self.subTest(key=key):
                self.intent_file(2).write_bytes(canonical(dict(self.intents[1], **{key:'0'*64})))
                self.test.invoke()
                self.assertEqual(self.journal(),('SENT', self.before))
        self.intent_file(2).write_bytes(canonical(self.intents[1]))
        self.intent_file().write_bytes(canonical(dict(self.intents[0],observed_at=1)))
        self.test.invoke()
        self.assertEqual(self.journal(),('SENT',self.before))

    def test_intent_race_rolls_back_before_anchors_change(self):
        self.append()
        self.append()
        save = observer._save
        def race(root, capture):
            if capture['stage'] == 'SENT_ROOM_SEAL_PREPARED':
                self.intent_file().write_bytes(canonical(dict(self.intents[0],observed_at=1)))
            return save(root,capture)
        with patch.object(observer,'_save',side_effect=race):
            result = self.test.invoke()
        self.assertEqual(result['observation']['errors'][0]['reason'],'RECEIVED_ANALYSIS_SENT_CHAIN_CHANGED')
        self.assertEqual(self.journal(),('SENT',self.before))

    def reviewed_pair(self):
        from agent.native_analysis_receipt import persist_review, prefix
        from agent.native_market_context import convert_native_market_context
        self.append()
        self.turns[-1]['id'] = '11111111-1111-4111-8111-111111111111'
        p, ctx = self.payload, self.payload['context']
        reply = self.turns[-1]['text']
        reply_sha = observer.text_sha(reply)
        request_id = observer.native_digest(dict(operation=p['operation'], request_sha256=p['request_sha256'],
            phase='ANALYSIS', reply_sha256=reply_sha, transcript_sha256=observer.native_digest(self.turns)))
        common = dict(schema_version=1, phase='ANALYSIS', reply_sha256=reply_sha, request_id=request_id,
                      conversation_id='neurobro:2026-11-05:'+'a'*32)
        request = dict(common, reply=reply, deadline_epoch=ctx['fetched_at']+85, analysis_snapshot=True,
            market_context=convert_native_market_context(ctx,now=ctx['fetched_at']),
            gate=dict(robot_on=True,native_dispatch_verified=True),
            conversation_context=dict(native_operation=p['operation'],native_request_sha256=p['request_sha256'],
                                      turns=copy.deepcopy(self.turns)))
        response = dict(common,ok=True,authority='DIALOGUE_CONTROL_ONLY',trading_authority=False,
            reason='DIALOGUE_DECISION',needs_followup=True,
            decision=dict(action='CLARIFY',symbols=[],question='Konfirmasi struktur ZECUSDT?'))
        persist_review(self.c.root,p,request,response,self.turns,context=ctx,observed_at=ctx['fetched_at']+10)
        self.append()
        self.c.raw.messages[-3] = dict(self.c.raw.messages[-3], id='22222222-2222-4222-8222-222222222222')
        return self.c.root/(prefix(p)+request_id+'.json')

    def test_posted_followup_survives_manual_verification_and_reopens_without_send(self):
        from agent.native_daily_room import DailyRoom
        from agent.native_prompt_composition import PromptCompositionCache

        review = self.reviewed_pair()
        original = review.read_bytes(), self.intent_file().read_bytes()
        for state in ('UNAVAILABLE', 'CHALLENGE_REQUIRED'):
            self.c.status = state
            blocked = self.test.invoke()
            self.assertEqual(blocked['status'], state)
            self.assertFalse(blocked['operation_completed'])
            self.assertFalse(blocked['history_restore_attempted'])
            self.assertEqual(self.journal(), ('SENT', self.before))
        self.c.actor.mode = 'MANUAL'
        with self.assertRaises(ValueError):
            self.test.invoke()
        self.c.actor.mode = 'AUTOMATION'
        self.c.status = 'CONNECTED'
        # A fresh helper must use the retained room, review and follow-up
        # intent. The fixture forbids uploads, Send and opening a new chat.
        self.c.delegated.daily_room = DailyRoom(
            self.c.raw, self.c.native, self.c.root, history=self.c.room.history)
        self.c.delegated.prompt_cache = PromptCompositionCache(self.c.native, self.c.root)
        self.assert_sealed()
        self.assertEqual((review.read_bytes(), self.intent_file().read_bytes()), original)

    def test_uuid_reload_of_older_prefix_and_reviewed_turn_preserves_both_receipts(self):
        from agent.native_daily_room import retain_prefix_snapshot
        for i in range(4):
            self.c.raw.messages.extend([dict(role='user',text='Earlier '+str(i),attachments=[]),
                dict(role='assistant',text='Earlier answer '+str(i),complete=True,id=f'00000000-0000-4000-8000-{i:012d}')])
        old = self.c.raw._turns()
        retain_prefix_snapshot(self.c.root,'2026-11-05','a'*32,old)
        self.before = identities(old)
        with self.c.room.store.open() as db:
            db.execute('UPDATE daily_rooms SET anchors=?',(json.dumps(self.before),))
        self.c.raw.messages[-1]['id'] = '33333333-3333-4333-8333-333333333333'
        review = self.reviewed_pair()
        original = (review.read_bytes(),self.intent_file().read_bytes())
        self.assertEqual((len(self.before),len(self.c.raw.messages)),(14,18))
        self.assert_sealed()
        self.assertEqual((review.read_bytes(),self.intent_file().read_bytes()),original)

    def test_uuid_reload_rejects_foreign_or_missing_review_and_other_changes(self):
        path = self.reviewed_pair()
        original = path.read_bytes()
        for mutate in (lambda v:v.update(context_sha256='0'*64),
                       lambda v:v.update(conversation_id='neurobro:2026-11-05:'+'b'*32),
                       lambda v:v['request']['conversation_context'].update(native_operation='wrong'),
                       lambda v:v['request']['conversation_context']['turns'][0].update(attachments=[]),
                       lambda v:v['request']['market_context'].update(symbol='BTCUSDT'),
                       lambda v:v['request']['gate'].update(robot_on=False),
                       lambda v:v['response'].update(trading_authority=True),
                       lambda v:v.update(transcript_sha256='0'*64)):
            value = json.loads(original)
            mutate(value)
            path.write_bytes(canonical(value))
            self.test.invoke()
            self.assertEqual(self.journal(),('SENT',self.before))
        path.write_bytes(original)
        row = self.c.raw.messages[-3]
        for delta in (dict(text=row['text']+'!'),dict(id='invalid-replacement'),dict(complete=False)):
            self.c.raw.messages[-3] = dict(row,**delta)
            self.test.invoke()
            self.assertEqual(self.journal(),('SENT',self.before))
        self.c.raw.messages[-3] = row
        path.unlink()
        self.test.invoke()
        self.assertEqual(self.journal(),('SENT',self.before))
