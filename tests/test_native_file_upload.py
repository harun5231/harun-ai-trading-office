"""Existing native image receipts plus real menu/file protocol admission."""
import base64
import copy
import hashlib
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from agent.native_file_upload import NativeDataFileDelivery, enabled
from agent.native_data_files import deliver_market_data_files
from agent.native_human_gate_status import HumanGateObservationUnavailable
from tests.test_agent_closed_candles_200 import NOW, native_context_200


class NotSubmitted(Exception): pass


class InterruptedInitialUploadTests(unittest.TestCase):
    def test_retry_reloads_only_its_own_unsent_png_in_the_same_room(self):
        for variant in ('owned', 'owner draft', 'foreign bytes', 'other room', 'other operation', 'challenge'):
            with self.subTest(variant=variant):
                payload = {'operation': 'analysis:VANAUSDT', 'marker': 'request-marker'}
                bridge = Mock()
                bridge._harun_file_turn_reader = None
                bridge.page.url = 'https://app.neurobro.ai/chat/verified'
                bridge.clock.return_value = 0.0
                rail = bridge._dom_contract
                native = SimpleNamespace(NotSubmitted=NotSubmitted, RAIL_INPUT_GROUP=rail)
                gate = Mock()
                delivery = NativeDataFileDelivery(bridge, native, gate, archive_root=object(),
                    initial_upload_payload=payload)
                composer = Mock()
                composer.input_value.return_value = ''
                bridge._visible.return_value = [composer]
                raw = b'original chart bytes'
                chart_sha = hashlib.sha256(raw).hexdigest()
                name = f'request-marker-15m-{chart_sha[:12]}.png'
                failure = HumanGateObservationUnavailable('HUMAN_GATE_UI_OBSERVATION_DEADLINE', {})
                delivery.data_files = Mock(return_value=[{}, {}])
                delivery.original_upload.side_effect = failure
                with self.assertRaises(HumanGateObservationUnavailable) as error:
                    delivery._upload(composer, payload, [(None, raw, {'timeframe':'15m','sha256':chart_sha})])
                self.assertIs(error.exception, failure)
                bridge.page.reload.assert_not_called()

                image, group, previews = Mock(), Mock(), Mock()
                bridge._preview_scope.return_value = previews
                image.count.return_value = group.count.return_value = 1
                image.get_attribute.side_effect = {'alt': name, 'src': 'data:image/png;base64,'
                    + base64.b64encode(b'foreign chart bytes!' if variant == 'foreign bytes' else raw).decode()}.get
                count = Mock()
                count.count.return_value = 1
                count.nth.return_value.locator.return_value = image
                group.locator.return_value = count
                empty = Mock()
                empty.count.return_value = 0
                previews.locator.side_effect = lambda selector: (
                    group if "attachment-group']" in selector and ',' not in selector
                    else empty if 'mb-2' in selector else count)
                if variant == 'owner draft':
                    composer.input_value.return_value = 'an owner draft'
                if variant == 'other room':
                    bridge.page.url = 'https://app.neurobro.ai/chat/different'
                if variant == 'other operation':
                    delivery.initial_upload_payload = {**payload, 'operation': 'analysis:other'}
                if variant == 'challenge':
                    gate.side_effect = RuntimeError('CHALLENGE_REQUIRED')

                if variant in ('owner draft', 'foreign bytes'):
                    with self.assertRaises(NotSubmitted):
                        delivery.recover_interrupted_png_upload(deadline=30)
                elif variant == 'challenge':
                    with self.assertRaisesRegex(RuntimeError, 'CHALLENGE_REQUIRED'):
                        delivery.recover_interrupted_png_upload(deadline=30)
                else:
                    delivery.recover_interrupted_png_upload(deadline=30)
                if variant == 'owned':
                    bridge.page.reload.assert_called_once()
                    self.assertIsNone(bridge._harun_interrupted_png_upload)
                else:
                    bridge.page.reload.assert_not_called()


class Items:
    def __init__(self, values): self.values = values
    def count(self): return len(self.values)
    def nth(self, index): return self.values[index]


class Image:
    def __init__(self, fixture): self.f = fixture
    def is_visible(self): return True
    def evaluate(self, _):
        return {'complete':self.f.images_loaded,
                'width':200 if self.f.images_loaded else 0,
                'height':100 if self.f.images_loaded else 0}


class SubmittedImage:
    def __init__(self, fixture, index):self.f,self.index=fixture,index
    def is_visible(self):return self.f.submitted_images[self.index].get('visible',True)
    def get_attribute(self,name):
        assert name=='alt';return self.f.submitted_images[self.index]['alt']
    def evaluate(self,_):
        return {key:self.f.submitted_images[self.index][key] for key in ('complete','width','height')}
    def scroll_into_view_if_needed(self,**_):
        self.f.scrolls.append(self.index)
        if self.f.decode_on_scroll:
            self.f.submitted_images[self.index].update(complete=True,width=1024,height=640)


class Label:
    def __init__(self, fixture, action): self.f, self.action = fixture, action
    def is_visible(self): return True
    def click(self, **_):
        self.f.actions.append(self.action)
        if self.action == 'plus': self.f.menu = True
        else: self.f.menu = False


class Area:
    def __init__(self, fixture, *, user=False): self.f, self.user = fixture, user
    def locator(self, selector):
        if selector == 'button:has(svg.lucide-plus)': return Items([Label(self.f, 'plus')])
        if selector == 'xpath=..': return self
        if selector == 'img':
            if self.user and self.f.submitted_images is not None:
                return Items([SubmittedImage(self.f,i) for i in range(len(self.f.submitted_images))])
            return Items([Image(self.f), Image(self.f)] if self.f.keep_images else [])
        raise AssertionError(selector)
    def get_attribute(self, name):
        assert name=='role'
        return 'presentation'
    def evaluate(self, script, arg):
        # Represents the actual independent attachment area: filenames quoted
        # in the message body do not create file tiles here.
        self.f.witnesses.append(copy.deepcopy(arg))
        present=self.f.file_tiles and self.f.show_file_tiles
        return [{'name':name, 'ready':present and not self.f.files_busy and self.f.current >= .3,
                 'matches':1 if present else 0} for name in arg['names']]


class Fixture:
    def __init__(self):
        self.current=0.; self.menu=False; self.actions=[]; self.witnesses=[]
        self.file_tiles=False; self.keep_images=True; self.uploaded_names=[]
        self.show_file_tiles=True; self.files_busy=False; self.images_loaded=True
        self.input_text=''; self.send_allowed=True; self.send_present=True
        self.sent=0; self.files=None; self.listeners={}; self.rows=[]
        self.submitted_images=None;self.scrolls=[];self.decode_on_scroll=True;self.status_value='CONNECTED'
        self.timeout=30; self.page=self
        self._dom_contract=SimpleNamespace(area='area',send='send')
        self.composer=SimpleNamespace(locator=lambda _:Area(self),input_value=lambda:self.input_text)
        self._upload=self.native_upload; self._turns=self.native_turns
        self._answer=self.native_answer
    def native_upload(self, *args):
        self.actions.append('native-png-upload')
        self.uploaded_names=['15m.png','1h.png']
        return [{'attachment_id':'png-a'},{'attachment_id':'png-b'}]
    def native_turns(self):
        result=copy.deepcopy(self.rows)
        for row in result:
            if row['role']=='user':
                valid=self.uploaded_names==['15m.png','1h.png']
                if self.submitted_images is not None:
                    valid=valid and len(self.submitted_images)==2 and all(
                        image['complete'] is True and image['width']>0 and image['height']>0
                        and image['alt']==self.uploaded_names[i] and image.get('visible',True)
                        for i,image in enumerate(self.submitted_images))
                row['attachments']=list(self.uploaded_names) if valid else ['UNCONFIRMED']
        return result
    def native_answer(self, prompt, attachment_names=()):
        rows=self._turns()
        if (len(rows)!=2 or rows[0]['text']!=prompt
                or rows[0]['attachments']!=list(attachment_names)
                or rows[1].get('complete')is not True): return None
        return rows[1]['text']
    def status(self):return self.status_value
    def clock(self): return self.current
    def _until(self, seconds): return self.current+seconds
    def _timeout(self, _): return 5000
    def _visible(self, selector):
        if selector=='send':
            return [SimpleNamespace(is_enabled=lambda:self.send_allowed and bool(self.input_text))] if self.send_present else []
        if selector=='messages': return [Area(self,user=True) for _ in self.rows]
        raise AssertionError(selector)
    def get_by_text(self, label, **kwargs):
        assert label=='File' and kwargs=={'exact':True}
        return Items([Label(self,'File')] if self.menu else [])
    def expect_file_chooser(self, **_):
        fixture=self
        class Choice:
            def __enter__(self): return self
            def __exit__(self,*_): pass
            @property
            def value(self): return self
            def set_files(self, files, **_):
                fixture.files=files; fixture.file_tiles=True; fixture.actions.append('choose-csv')
        return Choice()
    def on(self, event, fn): self.listeners.setdefault(event,[]).append(fn)
    def remove_listener(self,event,fn):
        self.listeners[event].remove(fn)
        if not self.listeners[event]:self.listeners.pop(event)
    def wait_for_timeout(self,milliseconds): self.current+=milliseconds/1000


class DataFileUploadTests(unittest.TestCase):
    def setup(self):
        f=Fixture();native=SimpleNamespace(NotSubmitted=NotSubmitted,MESSAGE='messages',USER_BODY='native-user-body')
        self.gate=Mock()
        delivery=NativeDataFileDelivery(f,native,self.gate,wall_clock=lambda:NOW).install()
        payload={'context':native_context_200(),'operation':'native-analysis','request_sha256':'a'*64}
        return f,delivery,payload

    def test_screening_context_does_not_enable_market_data_upload(self):
        def formatter(payload): return str(payload)
        formatter.__harun_data_files_v1__ = True
        native = SimpleNamespace(user_prompt=formatter)
        replacement = {'output_schema': {'required': ['symbols']}, 'context': {
            'requested_count': 2, 'excluded_symbols': ['HYPEUSDT', 'TRXUSDT']}}
        self.assertFalse(enabled(native, replacement))
        self.assertFalse(enabled(native, {**replacement, 'context': None}))
        self.assertTrue(enabled(native, {'output_schema': {'required': ['symbol', 'side']},
            'context': native_context_200()}))
        self.assertFalse(enabled(SimpleNamespace(user_prompt=lambda _: ''),
            {'context': native_context_200()}))

    def test_menu_upload_preserves_two_native_png_receipts_and_uploads_exact_csv_bytes(self):
        f,d,payload=self.setup();before=copy.deepcopy(payload)
        result=f._upload(f.composer,payload,[])
        self.assertEqual(payload,before)
        self.assertEqual(result,[{'attachment_id':'png-a'},{'attachment_id':'png-b'}])
        self.assertEqual(f.actions,['native-png-upload','plus','File','choose-csv'])
        expected=deliver_market_data_files(payload['context'],now=NOW)
        self.assertEqual(f.files,[{k:r[k] for k in ('name','mimeType','buffer')} for r in expected])
        self.assertEqual(f.uploaded_names,['15m.png','1h.png']+[r['name'] for r in expected])
        self.assertGreaterEqual(f.current,.5)
        self.assertTrue(d.observations[0]['preview_verified'])
        self.assertEqual(f.sent,0);self.assertEqual(set(f.listeners),{'response','requestfailed'})
        d.close();self.assertEqual(f._upload,f.native_upload);self.assertEqual(f.listeners,{})
        self.assertEqual(f._turns,d.reader.read)

    def test_prompt_filenames_cannot_attest_missing_csv_attachment_tiles(self):
        f,d,payload=self.setup();f._upload(f.composer,payload,[])
        names=list(f.uploaded_names)
        f.rows=[{'role':'user','text':'Files: '+','.join(names)},
                {'role':'assistant','text':'actual answer','complete':True}]
        self.assertEqual(f._turns()[0]['attachments'],names)
        f.file_tiles=False
        self.assertEqual(f._turns()[0]['attachments'],['UNCONFIRMED'])
        self.assertEqual(f.uploaded_names,names)
        self.assertTrue(all(v['bodySelector']=='native-user-body' for v in f.witnesses if v['bodySelector']))
        f.file_tiles=True;d.close()
        self.assertEqual(f._turns()[0]['attachments'],names)  # Native receipt after ask.

    def test_assistant_arriving_between_snapshots_is_resampled_without_another_send(self):
        f,d,payload=self.setup();f._upload(f.composer,payload,[])
        names=list(f.uploaded_names)
        f.rows=[{'role':'user','text':'actual prompt'}]
        original=d.reader.original_turns;calls=[]
        def arriving():
            result=original();calls.append(len(result))
            if len(calls)==1:
                f.rows.append({'role':'assistant','text':'actual answer','complete':True})
            return result
        d.reader.original_turns=arriving
        self.assertEqual(f._answer('actual prompt',names),'actual answer')
        self.assertEqual(calls,[1,2])
        self.assertEqual(f.uploaded_names,names)
        self.assertEqual(f.sent,0)

    def test_resampling_never_confirms_missing_csv_witnesses(self):
        f,d,payload=self.setup();f._upload(f.composer,payload,[])
        names=list(f.uploaded_names);f.file_tiles=False
        f.rows=[{'role':'user','text':'actual prompt'}]
        original=d.reader.original_turns;calls=[]
        def arriving():
            result=original();calls.append(len(result))
            if len(calls)==1:
                f.rows.append({'role':'assistant','text':'actual answer','complete':True})
            return result
        d.reader.original_turns=arriving
        self.assertIsNone(f._answer('actual prompt',names))
        self.assertEqual(f._turns()[0]['attachments'],['UNCONFIRMED'])
        self.assertEqual(f.sent,0)

    def test_csv_upload_cannot_silently_replace_the_native_images(self):
        f,d,payload=self.setup();f.keep_images=False
        with self.assertRaises(NotSubmitted): f._upload(f.composer,payload,[])
        self.assertFalse(d.observations[0]['preview_verified']);self.assertEqual(f.sent,0)
        self.assertEqual(set(f.listeners),{'response','requestfailed'})
        d.close();self.assertEqual(f.listeners,{})

    def test_empty_composer_can_finish_ready_attachments_before_send_is_enabled(self):
        f,d,payload=self.setup()
        self.assertFalse(f._visible('send')[0].is_enabled())
        f._upload(f.composer,payload,[])
        preview=d.observations[0]['last_preview']
        self.assertTrue(d.observations[0]['preview_verified'])
        self.assertTrue(preview['composer_empty']);self.assertFalse(preview['send_enabled'])
        self.assertEqual(preview['image_count'],2)
        self.assertEqual(preview['images'],[{'complete':True,'width':200,'height':100}]*2)
        self.assertTrue(all(row['ready'] and row['matches']==1 for row in preview['file_witness']))
        self.assertEqual(f.input_text,'');self.assertEqual(f.sent,0)
        f.input_text='actual prompt'
        self.assertTrue(f._visible('send')[0].is_enabled());d.close()

    def test_missing_or_busy_csv_still_refuses_and_retains_last_preview(self):
        for state in ('missing','busy'):
            with self.subTest(state=state):
                f,d,payload=self.setup()
                f.show_file_tiles=state!='missing';f.files_busy=state=='busy'
                with self.assertRaises(NotSubmitted):f._upload(f.composer,payload,[])
                record=d.observations[0];self.assertFalse(record['preview_verified'])
                rows=record['last_preview']['file_witness']
                self.assertTrue(all(not row['ready']for row in rows))
                self.assertEqual([row['matches']for row in rows],[0,0]if state=='missing'else[1,1])
                self.assertEqual(f.sent,0);d.close()

    def test_unloaded_images_or_missing_send_control_still_refuses(self):
        for state in ('unloaded','missing-send'):
            with self.subTest(state=state):
                f,d,payload=self.setup()
                f.images_loaded=state!='unloaded';f.send_present=state!='missing-send'
                with self.assertRaises(NotSubmitted):f._upload(f.composer,payload,[])
                record=d.observations[0];self.assertFalse(record['preview_verified'])
                preview=record['last_preview']
                if state=='unloaded':self.assertEqual(preview['images'][0]['width'],0)
                else:self.assertEqual(preview['send_button_count'],0)
                self.assertEqual(f.sent,0);d.close()

    def test_stopped_dispatch_cannot_open_attachment_menu(self):
        f,d,payload=self.setup()
        def stop(): raise NotSubmitted('STOPPED')
        d.gate=stop
        with self.assertRaisesRegex(NotSubmitted,'STOPPED'):f._upload(f.composer,payload,[])
        self.assertEqual(f.actions,[]);self.assertIsNone(f.files);d.close()

    def test_current_rail_uses_presentation_parent_for_file_and_image_previews(self):
        f,d,payload=self.setup();f._dom_contract.name='RAIL_INPUT_GROUP'
        f._upload(f.composer,payload,[])
        self.assertTrue(d.observations[0]['preview_verified']);d.close()

    def test_same_origin_failure_is_retained_without_headers_or_query_tokens(self):
        f,d,payload=self.setup()
        response=SimpleNamespace(url='https://app.neurobro.ai/api/chat?token=private',status=413,
            request=SimpleNamespace(method='POST'),json=lambda:{'error':{'message':'too long','code':'LENGTH'},'token':'private'})
        d._observe_error_response(response)
        self.assertEqual(d.network_errors,[{'kind':'HTTP_RESPONSE','status':413,'method':'POST',
            'path':'/api/chat','error':{'error':{'message':'too long','code':'LENGTH'}}}])
        self.assertNotIn('private',str(d.network_errors));d.close()


if __name__=='__main__':unittest.main()


class SubmittedImageLoadingTests(unittest.TestCase):
    setup = DataFileUploadTests.setup

    def pending(self):
        f,d,payload=self.setup();f._upload(f.composer,payload,[])
        names=list(f.uploaded_names)
        f.rows=[{'role':'user','text':'actual prompt'},
            {'role':'assistant','text':'genuine Neurobro HOLD','complete':True,'id':'native-reply'}]
        f.submitted_images=[{'alt':name,'complete':False,'width':0,'height':0}for name in names[:2]]
        return f,d,names

    def test_exact_pending_images_scroll_then_native_parser_proves_real_decode(self):
        f,d,names=self.pending()
        f.uploaded_names=names[:2]
        self.assertEqual(d.reader.original_turns()[0]['attachments'],['UNCONFIRMED'])
        f.uploaded_names=names
        self.assertEqual(f.scrolls,[])
        self.assertEqual(f._answer('actual prompt',names),'genuine Neurobro HOLD')
        self.assertEqual(f.scrolls,[0,1])
        self.assertEqual(f._turns()[0]['attachments'],names)
        self.assertTrue(all(row['complete'] and row['width']==1024 and row['height']==640
            for row in f.submitted_images))
        self.assertEqual(f.sent,0)
        f._turns();self.assertEqual(f.scrolls,[0,1])

    def test_foreign_duplicate_failed_or_wrong_count_images_do_not_scroll_or_attest(self):
        for state in ('foreign','duplicate','failed','missing','extra','hidden'):
            with self.subTest(state=state):
                f,d,names=self.pending()
                if state=='foreign':f.submitted_images[0]['alt']='foreign.png'
                elif state=='duplicate':f.submitted_images[1]['alt']=names[0]
                elif state=='failed':f.submitted_images[0]['complete']=True
                elif state=='missing':f.submitted_images.pop()
                elif state=='extra':f.submitted_images.append(copy.deepcopy(f.submitted_images[0]))
                else:f.submitted_images[0]['visible']=False
                self.assertEqual(f._turns()[0]['attachments'],['UNCONFIRMED'])
                self.assertEqual(f.scrolls,[]);self.assertEqual(f.sent,0)

    def test_missing_file_witness_or_inactive_or_expired_gate_cannot_scroll(self):
        for state in ('files','closed','unavailable','deadline'):
            with self.subTest(state=state):
                f,d,names=self.pending()
                if state=='files':f.file_tiles=False
                elif state=='closed':d.close()
                elif state=='unavailable':f.status_value='UNAVAILABLE'
                else:f._until=lambda _:f.current
                self.assertEqual(f._turns()[0]['attachments'],['UNCONFIRMED'])
                self.assertEqual(f.scrolls,[]);self.assertEqual(f.sent,0)
                if state=='closed':self.assertIsNone(d.reader.load_gate)

    def test_current_dispatch_and_manual_session_gate_remains_authority(self):
        f,d,names=self.pending()
        def manual():raise NotSubmitted('MANUAL_ACTIVE')
        d.gate=manual
        with self.assertRaisesRegex(NotSubmitted,'MANUAL_ACTIVE'):f._turns()
        self.assertEqual(f.scrolls,[]);self.assertEqual(f.sent,0)

    def test_unresolved_lazy_image_is_scrolled_once_and_stays_unconfirmed(self):
        f,d,names=self.pending();f.decode_on_scroll=False
        self.assertEqual(f._turns()[0]['attachments'],['UNCONFIRMED'])
        self.assertEqual(f._turns()[0]['attachments'],['UNCONFIRMED'])
        self.assertEqual(f.scrolls,[0,1]);self.assertEqual(f.sent,0)
        d.close()
        def stale():raise AssertionError('closed delivery gate called')
        d.gate=stale
        self.assertEqual(f._turns()[0]['attachments'],['UNCONFIRMED'])
        self.assertEqual(f.scrolls,[0,1])

    def test_scrolling_current_packet_preserves_daily_room_prefix(self):
        from agent.native_daily_room import DailyRoom,identities
        import tempfile
        f=Fixture();f._fresh_conversation=lambda:f.composer
        old=[{'role':'user','text':'Earlier screening'},
            {'role':'assistant','text':'Earlier coin choice','complete':True,'id':'earlier-native'}]
        f.rows=copy.deepcopy(old)
        native=SimpleNamespace(NotSubmitted=NotSubmitted,MESSAGE='messages',USER_BODY='native-user-body')
        with tempfile.TemporaryDirectory()as directory:
            room=DailyRoom(f,native,directory)
            room.offset=2;room.prefix=identities(old)
            delivery=NativeDataFileDelivery(f,native,Mock(),wall_clock=lambda:NOW).install()
            payload={'context':native_context_200(),'operation':'native-analysis','request_sha256':'a'*64}
            f._upload(f.composer,payload,[]);names=list(f.uploaded_names)
            f.rows.extend([{'role':'user','text':'current chart analysis'},
                {'role':'assistant','text':'HOLD','complete':True,'id':'current-native'}])
            f.submitted_images=[{'alt':name,'complete':False,'width':0,'height':0}for name in names[:2]]
            result=f._turns()
            self.assertEqual(len(result),2);self.assertEqual(result[0]['attachments'],names)
            self.assertEqual(f.rows[:2],old);self.assertEqual(room.prefix,identities(old))
            self.assertEqual(f.scrolls,[0,1]);self.assertEqual(f.sent,0)
            delivery.close()
