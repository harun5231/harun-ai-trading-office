"""Any screening round is read/reviewed in place without replaying WEB Send."""
import copy
import json
import time
import unittest
from unittest.mock import Mock

from agent import native_received_screening as screening
from agent import native_received_analysis as observer
from agent.native_browser_hook import DelegatedDOMBridge
from agent.native_daily_room import identities
from agent.native_screening_recovery import recover,clarification
from agent.dialogue_service import DialogueError
from agent.native_analysis_receipt import arm_screening_reviews,digest,persist_review,read_reviews
from agent.native_data_files import final_json_prompt
from tests import test_native_received_analysis as legacy
from worker.account_state import screening_contract
from worker.prompts import REPLACEMENT_SCREENING


class ReceivedScreeningRoundsTests(unittest.TestCase):
    def setUp(self):
        self.case=legacy.ReceivedAnalysisObservationTests('test_current_ten_rows_four_file_tiles_and_status_are_saved_without_completion')
        self.case.setUp();self.addCleanup(self.case.doCleanups)
        self.configure_round(1)

    def configure_round(self, count):
        c=self.case;_,schema=screening_contract(count)
        operation=f'2026-11-05:robot-v9:0:screening:9:{count}'
        body=dict(operation=operation,marker='HARUN_'+observer.text_sha(operation)[:32],provider='NEUROBRO_WEB',
            contract_version='neurobro-browser-decision-v2',prompt=REPLACEMENT_SCREENING.format(count=count),output_schema=schema,
            context=dict(requested_count=count,excluded_symbols=['AVAXUSDT','INJUSDT'],
                replacement_instruction='Choose different Binance USD-M USDT perpetual coins that are not in excluded_symbols.'))
        self.payload={**body,'request_sha256':observer.digest(body)}
        rendered=c.cache.store(self.payload,body['prompt'],'a'*64)
        arm_screening_reviews(c.root, self.payload, rendered)
        c.raw.messages=c.raw.messages[:6]+[dict(role='user',text=rendered,attachments=[],display_names=[]),
            dict(role='assistant',text='COIN: SOLUSDT\nLikuiditas dan momentum sedang baik.',complete=True,id='screen9-reply')]
        self.anchor();self.before=list(copy.deepcopy(c.raw.messages))
        self.request=dict(action=screening.OBSERVE,payload=self.payload)

    def anchor(self):
        with self.case.room.store.open()as db:
            db.execute('UPDATE daily_rooms SET anchors=?',(json.dumps(identities(self.case.raw._turns())),))

    def invoke(self):
        with self.case.actor.claim:return recover(self.case.actor,self.case.delegated,self.request)

    def test_round9_reads_actual_owned_reply_in_same_bound_room_without_model_or_web_send(self):
        result=self.invoke();proof=result['observation']
        self.assertEqual(result['kind'],screening.KIND);self.assertFalse(result['operation_completed'])
        self.assertEqual(proof['row_offset'],6);self.assertEqual(len(proof['rows']),2)
        self.assertEqual(proof['rows'][-1]['id'],'screen9-reply')
        self.assertEqual(proof['room_witness']['initial_screening_user_rows'],[0])
        self.assertTrue(proof['operation_scope']['verified']);self.assertTrue(proof['operation_scope']['reply_complete'])
        self.assertEqual(proof['file_tiles'],[]);self.assertEqual(proof['review_receipts'],[])
        self.assertEqual(self.case.raw.messages,self.before)

    def test_unproved_extra_user_turn_does_not_become_owned_screening_context(self):
        c=self.case;c.raw.messages.extend([dict(role='user',text='Unbound manual question',attachments=[]),
            dict(role='assistant',text='COIN: ETHUSDT',complete=True,id='foreign-turn')]);self.anchor()
        result=self.invoke()
        self.assertFalse(result['observation']['operation_scope']['verified'])
        self.assertFalse(result['operation_completed'])

    def test_existing_exact_coin_clarification_is_scoped_without_new_send(self):
        c=self.case;c.raw.messages.extend([dict(role='user',text=clarification(1),attachments=[]),
            dict(role='assistant',text='COIN: SOLUSDT',complete=True,id='screen9-summary')]);self.anchor()
        result=self.invoke();proof=result['observation']
        self.assertEqual(len(proof['rows']),4);self.assertTrue(proof['operation_scope']['verified'])
        self.assertEqual(proof['room_witness']['followup_user_rows'],[2])

    def retain_followup_review(self, action, *, symbols=(), question='', conversation=None):
        turns = self.case.raw._turns()[6:]
        with self.case.room.store.open() as db:
            day, room_id = db.execute('SELECT day,room_id FROM daily_rooms').fetchone()
        reply = turns[-1]['text']
        identity = dict(operation=self.payload['operation'], request_sha256=self.payload['request_sha256'],
            reply_sha256=observer.text_sha(reply), phase='SCREENING', transcript_sha256=digest(turns))
        request = dict(schema_version=1, request_id=digest(identity),
            conversation_id=conversation or f'neurobro:{day}:{room_id}',
            phase='SCREENING', reply=reply, reply_sha256=identity['reply_sha256'], market_context=None,
            gate=dict(robot_on=True, native_dispatch_verified=True), deadline_epoch=time.time()+60,
            conversation_context=dict(native_operation=identity['operation'],
                native_request_sha256=identity['request_sha256'], turns=copy.deepcopy(turns)))
        response = dict(schema_version=1, ok=True, **{key:request[key] for key in
            ('request_id', 'conversation_id', 'phase', 'reply_sha256')}, authority='DIALOGUE_CONTROL_ONLY',
            trading_authority=False, decision=dict(action=action, symbols=list(symbols), question=question),
            needs_followup=action=='CLARIFY', reason='DIALOGUE_DECISION')
        model = dict(operation_id='delegated-model:'+request['request_id'], kind='DELEGATED_MODEL_DIALOGUE',
            request_hash=digest(request), state='DONE', result=json.dumps(response), updated_at=time.time())
        persist_review(self.case.root, self.payload, request, response, turns,
            context=self.payload['context'], observed_at=time.time(), model_operation=model)

    def append_public_followup(self, question, answer, reply_id):
        self.case.raw.messages.extend([dict(role='user', text=final_json_prompt(self.payload, question), attachments=[]),
            dict(role='assistant', text=answer, id=reply_id, complete=True)])

    def test_exact_rendered_clarify_uses_sealed_prefix_after_completed_assistant_id_rotates(self):
        question = 'Coin mana yang dipilih?'
        self.retain_followup_review('CLARIFY', question=question)
        self.append_public_followup(question, 'COIN: SOLUSDT', 'screen9-summary')
        self.case.raw.messages[7]['id'] = 'screen9-reply-rotated'
        self.anchor()
        proof = self.invoke()['observation']
        self.assertTrue(proof['operation_scope']['verified'])
        self.assertEqual(proof['room_witness']['followup_user_rows'], [2])
        self.assertEqual(proof['rows'][2]['text'], final_json_prompt(self.payload, question))

    def test_count_then_excluded_symbol_restatements_are_scoped_to_two_actual_reviews(self):
        self.configure_round(2)
        self.retain_followup_review('SCREENING', symbols=('SOLUSDT',))
        count_question = ('Kapasitas saat ini meminta dua coin. Pertahankan pilihan yang sudah jelas '
            'dan lengkapi jumlah coin yang belum terpenuhi, lalu nyatakan pilihan final. '
            'Belum perlu memberikan level setup sebelum chart coin tersebut dikirim.')
        self.append_public_followup(count_question, 'Pilih SOLUSDT dan INJUSDT.', 'screen9-count')
        self.retain_followup_review('SCREENING', symbols=('SOLUSDT', 'INJUSDT'))
        excluded_question = ('Koin INJUSDT sudah dikecualikan dari siklus ini. '
            'Pilih pengganti, pertahankan kandidat yang masih sah, lalu nyatakan pilihan final '
            'untuk dua coin. Jangan berikan level setup sebelum chart coin tersebut dikirim.')
        self.append_public_followup(excluded_question, 'Pilih SOLUSDT dan ETHUSDT.', 'screen9-final')
        self.anchor()
        proof = self.invoke()['observation']
        self.assertEqual(len(proof['rows']), 6)
        self.assertTrue(proof['operation_scope']['verified'])
        self.assertEqual(proof['room_witness']['followup_user_rows'], [2, 4])
        self.append_public_followup('Pertanyaan lain', 'COIN: OPUSDT', 'screen9-manual')
        self.anchor()
        self.assertFalse(self.invoke()['observation']['operation_scope']['verified'])

    def test_public_footer_does_not_admit_a_changed_question_or_a_changed_review_prefix(self):
        question = 'Coin mana yang dipilih?'
        self.retain_followup_review('CLARIFY', question=question)
        self.append_public_followup('Pilih coin yang belum dibahas.', 'COIN: SOLUSDT', 'screen9-manual')
        self.anchor()
        self.assertFalse(self.invoke()['observation']['operation_scope']['verified'])
        self.case.raw.messages[8]['text'] = final_json_prompt(self.payload, question)
        self.case.raw.messages[7]['text'] = 'COIN: XRPUSDT'
        self.anchor()
        self.assertFalse(self.invoke()['observation']['operation_scope']['verified'])

    def test_public_footer_refuses_review_from_another_room_even_when_prefix_is_identical(self):
        question = 'Coin mana yang dipilih?'
        self.retain_followup_review('CLARIFY', question=question, conversation='neurobro:2026-11-05:'+'f'*32)
        self.append_public_followup(question, 'COIN: SOLUSDT', 'screen9-foreign-room')
        self.anchor()
        self.assertFalse(self.invoke()['observation']['operation_scope']['verified'])

    def test_self_consistent_rewritten_request_identity_cannot_bind_rendered_question(self):
        question = 'Coin mana yang dipilih?'
        self.retain_followup_review('CLARIFY', question=question)
        self.append_public_followup(question, 'COIN: SOLUSDT', 'screen9-invalid-identity')
        rows = self.case.raw._turns()[6:]
        with self.case.room.store.open() as db:
            day, room_id = db.execute('SELECT day,room_id FROM daily_rooms').fetchone()
        room = dict(day=day, room_id=room_id)
        witness = dict(initial_screening_user_rows=[0], same_loaded_room_verified=True)
        reviews = read_reviews(self.case.root, self.payload)
        self.assertTrue(screening.operation_scope(rows, witness, reviews, self.payload, room=room)['verified'])
        value = reviews[0]['value']
        value['request_id'] = value['request']['request_id'] = value['response']['request_id'] = 'f'*64
        value['model_operation'].update(operation_id='delegated-model:'+'f'*64,
            result=json.dumps(value['response']))
        self.assertFalse(screening.operation_scope(rows, witness, reviews, self.payload, room=room)['verified'])

    def install_review(self,*,clarify=False):
        c=self.case
        def native_answer(prompt,names=()):
            rows=c.raw._turns()
            return rows[-1]['text']if len(rows)==2 and rows[0]['text']==prompt and rows[-1].get('complete')is True else None
        c.raw._answer=native_answer
        class Client:
            supports_screening_receipt_lookup=True
            def __init__(client):client.calls=0;client.done=None
            def completed_screening(client,request):return copy.deepcopy(client.done)
            def request(client,request):
                client.calls+=1
                response=dict(schema_version=1,ok=True,**{k:request[k]for k in('request_id','conversation_id','phase','reply_sha256')},
                    authority='DIALOGUE_CONTROL_ONLY',trading_authority=False,
                    decision=dict(action='CLARIFY'if clarify else'SCREENING',symbols=[]if clarify else['SOLUSDT'],
                        question='Coin mana yang dipilih?'if clarify else''),needs_followup=clarify,reason='DIALOGUE_DECISION')
                row=dict(operation_id='delegated-model:'+request['request_id'],kind='DELEGATED_MODEL_DIALOGUE',
                    request_hash=digest(request),state='DONE',result=json.dumps(response),updated_at=time.time())
                client.done=dict(result=response,operation=row);return response
        client=Client();hook=DelegatedDOMBridge(c.raw,client,native=c.native,daily_room=c.room,
            monotonic=c.raw.clock,wall_clock=time.time,compose_enabled=True)
        c.delegated=hook;c.actor._bridge=hook
        return client

    def review(self,result):
        request=dict(action=screening.REVIEW,payload=self.payload,
            source_capture_name=result['capture_name'],source_capture_sha256=result['capture_sha256'],
            source_capture_bytes=result['capture_bytes'],source_observation_sha256=result['observation_sha256'])
        with self.case.actor.claim:return recover(self.case.actor,self.case.delegated,request)

    def test_existing_review_path_calls_mini_once_and_caches_real_done_without_web_send(self):
        client=self.install_review();observed=self.invoke();result=self.review(observed)
        self.assertEqual(result['kind'],screening.REVIEW_KIND)
        self.assertEqual(result['native_result']['output'],dict(symbols=['SOLUSDT']))
        self.assertEqual(client.calls,1);self.assertEqual(self.case.raw.messages,self.before)
        saved=read_reviews(self.case.root,self.payload)
        self.assertEqual(saved[0]['value']['model_operation']['state'],'DONE')
        # A second review reads the actual DONE row, never pays Mini twice.
        self.review(self.invoke());self.assertEqual(client.calls,1)

    def test_review_clarification_is_typed_incomplete_and_cannot_fill_or_send(self):
        client=self.install_review(clarify=True);result=self.review(self.invoke())
        self.assertEqual(result['kind'],screening.INCOMPLETE);self.assertFalse(result['operation_completed'])
        self.assertEqual(client.calls,1);self.assertEqual(self.case.raw.messages,self.before)
        self.assertTrue(read_reviews(self.case.root,self.payload)[0]['value']['response']['needs_followup'])

    def test_legacy_missing_exact_mini_receipt_does_not_admit_an_uncertain_model_call(self):
        origins = list(self.case.root.glob('screening-review-origin-*.json'))
        self.assertEqual(len(origins), 1)
        origins[0].unlink()  # Legacy observation from before the dispatch witness existed.
        client = self.install_review()
        with self.assertRaisesRegex(DialogueError, 'DIALOGUE_OPERATION_UNKNOWN'):
            self.review(self.invoke())
        self.assertEqual(client.calls, 0)
        self.assertEqual(self.case.raw.messages, self.before)
        self.assertEqual(read_reviews(self.case.root, self.payload), [])


if __name__=='__main__':unittest.main()
