"""Controlled website-ABI fixtures; live UI evidence is recorded separately."""
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import binascii
import struct
import zlib
from tests.test_native_chart_capture import png_pixels
from agent.binance_website_chart import (SOURCE, CONTRACT, VIEWPORT, PERIODS,
    WebsiteChartUnavailable, observation, coverage, hover_open_time, url_for, volume_only)
from agent.native_chart_capture import PHASES, WEBSITE_SIDECAR, install_website_capture
from agent.native_chart_followup import (verify_website_capture, material_dispatch_provenance,
    FollowupUnavailable)
from agent.native_market_context import convert_native_market_context, NativeContextUnavailable
from tests.test_agent_closed_candles_200 import NOW, native_context_200


def observed(snapshot, tf, *, left=False, opened_override=None):
    period = PERIODS[tf]
    opened = (snapshot['candles'][tf][0]['open_time']-3*period if left
              else snapshot['running_candles'][tf]['open_time'])
    if opened_override is not None:opened=opened_override
    from datetime import datetime, timezone
    label = datetime.fromtimestamp(opened/1000, timezone.utc).strftime('%Y/%m/%d %H:%M')
    return {'url':url_for(snapshot['symbol']),
        'title':f"101 | {snapshot['symbol']} USDⓈ-Margined Perpetual Chart | Binance Futures",
        'timezone':'UTC','chart_count':1,'canvas_count':1,
        'timeframes':{frame:{'count':1,'active':frame==tf}for frame in ('15m','1h')},
        'original_chart_visible':True,'visible_price':'101','price_visible':True,
        'indicators':[{'id':'@VOL','visible':True}],
        'volume_average_series':[],
        'header_rows':[label+'\nOpen\n100\nClose\n101'],
        'capture_clip':dict(x=0,y=0,width=1920,height=1080),
        'canvas':{'x':0,'y':200,'width':1250,'height':500,'sampled_color_count':20}}


class WebsiteChartContractTests(unittest.TestCase):
    def setUp(self):
        self.native = native_context_200()
        self.snapshot = convert_native_market_context(self.native, now=NOW)

    def test_visible_hover_range_covers_200_closed_and_excludes_running_bar(self):
        for tf in ('15m','1h'):
            row=coverage(self.snapshot,tf,observed(self.snapshot,tf,left=True),observed(self.snapshot,tf))
            self.assertEqual(row['required_closed_count'],200)
            self.assertGreater(row['covered_closed_count'],200)
            self.assertTrue(row['running_candle_visible'])
            self.assertFalse(row['running_candle_in_closed_count'])
            self.assertEqual(row['required_first_open_time_ms'],self.snapshot['candles'][tf][0]['open_time'])

    def test_spot_foreign_symbol_wrong_frame_blank_chart_and_non_utc_refused(self):
        mutations=[lambda v:v.update(url='https://www.binance.com/en/trade/BTC_USDT'),
            lambda v:v.update(title='101 | ETHUSDT USDⓈ-Margined Perpetual Chart | Binance Futures'),
            lambda v:v['timeframes']['15m'].update(active=False),
            lambda v:v['canvas'].update(sampled_color_count=1),
            lambda v:v.update(timezone='Asia/Jakarta')]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                value=observed(self.snapshot,'15m');mutate(value)
                with self.assertRaises(WebsiteChartUnavailable):observation(value,'BTCUSDT','15m')

    def test_partial_visible_history_is_not_called_200_closed(self):
        left=observed(self.snapshot,'15m',left=True)
        left['header_rows']=observed(self.snapshot,'15m')['header_rows']
        with self.assertRaisesRegex(WebsiteChartUnavailable,'200_CLOSED_RANGE'):
            coverage(self.snapshot,'15m',left,observed(self.snapshot,'15m'))

    def test_only_visible_volume_allowed_not_price_overlays_or_hidden_volume(self):
        value=observed(self.snapshot,'15m')
        self.assertEqual(volume_only(value)['policy'],'CANDLES_AND_VOLUME_ONLY')
        for rows in ([],[{'id':'@VOL','visible':False}],
                     [{'id':'@MA','visible':True},*value['indicators']],
                     [{'id':'@RSI','visible':True},*value['indicators']]):
            with self.subTest(rows=rows),self.assertRaisesRegex(WebsiteChartUnavailable,'VOLUME_ONLY'):
                volume_only({**value,'indicators':rows})
        with self.assertRaisesRegex(WebsiteChartUnavailable,'VOLUME_ONLY'):
            volume_only({**value,'volume_average_series':['VOL[2]Series']})

    def test_dense_range_does_not_claim_bodies_and_wicks_readable(self):
        left=observed(self.snapshot,'15m',left=True,
            opened_override=self.snapshot['candles']['15m'][0]['open_time']-200*PERIODS['15m'])
        with self.assertRaisesRegex(WebsiteChartUnavailable,'READABILITY'):
            coverage(self.snapshot,'15m',left,observed(self.snapshot,'15m'))

    def test_same_scope_dispatch_freshness_checked_at_send_not_file_creation(self):
        rows=[dict(source=SOURCE,symbol='BTCUSDT',timeframe=tf,captured_at=self.snapshot['observed_at_utc'],
            sha256='a'*64,bytes=2000)for tf in ('15m','1h')]
        facts=material_dispatch_provenance(self.native,rows,now=NOW+2)
        self.assertEqual(facts['closed_candles_total'],400)
        self.assertEqual(facts['send_checked_at'],NOW+2)
        self.assertEqual(material_dispatch_provenance(self.native,rows,now=NOW+181)['closed_candles_total'],400)
        with self.assertRaises(NativeContextUnavailable):
            material_dispatch_provenance(self.native,rows,now=(NOW//900+1)*900)
        rows[0]['symbol']='ETHUSDT'
        with self.assertRaises(FollowupUnavailable):material_dispatch_provenance(self.native,rows,now=NOW+2)

    def test_dispatch_receipts_are_timeframe_order_agnostic_and_detect_changed_hash(self):
        from agent.native_chart_followup import validate_material_send_check
        images=[dict(source=SOURCE,symbol='BTCUSDT',timeframe=tf,captured_at=self.snapshot['observed_at_utc'],
            sha256=('a'if tf=='15m'else'b')*64,bytes=2000)for tf in ('1h','15m')]
        facts=material_dispatch_provenance(self.native,images,now=NOW+1)
        receipt={'observed_at':self.snapshot['observed_at'],'followup_chart_evidence':images,'material_send_check':facts}
        self.assertIs(validate_material_send_check(receipt,now=NOW+1,check_freshness=True),facts)
        receipt['followup_chart_evidence'][0]['sha256']='c'*64
        with self.assertRaises(FollowupUnavailable):validate_material_send_check(receipt,now=NOW+1,check_freshness=True)

    def test_intent_freshness_does_not_expire_completed_receipt_after_slow_reply(self):
        from agent.native_chart_followup import ReceiptStore, sha
        images=[dict(source=SOURCE,symbol='BTCUSDT',timeframe=tf,captured_at=self.snapshot['observed_at_utc'],
            sha256='a'*64,bytes=2000)for tf in ('15m','1h')]
        intent={'operation':'analysis:fixture','request_sha256':'b'*64,'observed_at':self.snapshot['observed_at'],
            'followup_chart_evidence':images,
            'material_send_check':material_dispatch_provenance(self.native,images,now=NOW+1)}
        with tempfile.TemporaryDirectory()as directory:
            clock=[NOW+1];store=ReceiptStore(directory,monotonic=lambda:10,wall_clock=lambda:clock[0])
            self.assertTrue(store(stage='INTENT',receipt=intent,deadline=100))
            clock[0]=NOW+600
            complete={**intent,'intent_sha256':sha(intent),'response_id':'dom-fixture','final_reply_sha256':'c'*64}
            self.assertTrue(store(stage='COMPLETE',receipt=complete,deadline=100))
            self.assertEqual(len(list((Path(directory)/'dialogue-200-followup').glob('*.json'))),2)
            stale={**intent,'operation':'analysis:next'}
            with self.assertRaises(FollowupUnavailable):store(stage='INTENT',receipt=stale,deadline=100)


class WebsiteCaptureFixtureTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.root=Path(self.directory.name)/'private'
        self.root.mkdir(mode=0o700);self.native_context=native_context_200()
        self.snapshot=convert_native_market_context(self.native_context,now=NOW)
        self.context=SimpleNamespace(pages=[]);self.calls=[];self.frame='15m';self.hover_x=1200
        self.empty_indicator_reads=0;self.configure_ok=True
        self.capture_clock = 10
        self.document_delay = 0
        self.configuration_delay = 0
        self.configuration_budgets = []
        def chunk(kind,data):return struct.pack('>I',len(data))+kind+data+struct.pack('>I',binascii.crc32(kind+data)&0xffffffff)
        scan=(b'\0'+bytes((12,20,30))*1920)*1080
        self.png=(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',1920,1080,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(scan))+chunk(b'IEND',b''))
        decode=png_pixels
        def original(browser_context,context_dict,marker,request_sha256,archive_root='/tmp/old',*,deadline=None,progress=None,checkpoint=None):
            raise AssertionError('old capture must not run')
        def archive(root,marker,request,symbol,pictures):
            attempt=Path(root)/marker;attempt.mkdir(mode=0o700);paths=[];evidence=[]
            for tf,raw,stamp in pictures:
                path=attempt/(tf+'.png');path.write_bytes(raw);path.chmod(0o600);paths.append(str(path))
                evidence.append(dict(source=SOURCE,symbol=symbol,timeframe=tf,captured_at=stamp,
                    sha256=hashlib.sha256(raw).hexdigest(),bytes=len(raw)))
            return {'paths':paths,'evidence':evidence}
        class Error(ValueError):
            def __init__(self,message,phase=None):super().__init__(message);self.phase=phase
        self.namespace={'SOURCE':SOURCE,'capture':original,'archive_images':archive,'validate_context':lambda c:c['symbol'],
            'png_pixels':decode,'close_resource':lambda p:self.context.pages.remove(p),'ChartUnavailable':Error,
            'MAX_PNG':2097152,'CAPTURE_PHASES':set(PHASES),'PROGRESS_PHASES':set(PHASES)}
        def rpc(resource,method,deadline,*args):
            self.calls.append(method)
            if method=='new_page':
                page=SimpleNamespace(context=self.context);self.context.pages.append(page);return page
            if method=='goto':
                if self.capture_clock + self.document_delay >= deadline:
                    raise TimeoutError('public document did not reach DOMContentLoaded in time')
                self.capture_clock += self.document_delay
                return {'status':200,'url':url_for(args[0])}
            if method=='observe':
                opened=None
                if self.hover_x<25:
                    opened=self.snapshot['candles'][self.frame][0]['open_time']+((int(self.hover_x)-5)//5-3)*PERIODS[self.frame]
                value=observed(self.snapshot,self.frame,opened_override=opened)
                if self.empty_indicator_reads:
                    self.empty_indicator_reads-=1;value['indicators']=[]
                return value
            if method=='select_timeframe':self.frame=args[0];return True
            if method=='configure_volume_only':
                self.configuration_budgets.append(deadline - self.capture_clock)
                if self.capture_clock + self.configuration_delay >= deadline:
                    raise TimeoutError('public volume settings did not finish in time')
                self.capture_clock += self.configuration_delay
                return self.configure_ok
            if method=='hover':self.hover_x=args[0];return None
            if method=='screenshot':return self.png
            return None
        self.capture_now = NOW+1
        self.capture=install_website_capture(self.namespace,expected_source=SOURCE,expected_capture=original,
            images_key='paths',phase_map={p:p for p in PHASES},rpc=rpc,
            monotonic=lambda:self.capture_clock,wall_clock=lambda:self.capture_now)

    def tearDown(self):self.directory.cleanup()

    def test_real_page_path_does_not_call_data_renderer_and_receipts_bind_context(self):
        with patch('agent.native_chart_capture.render_chart_png',side_effect=AssertionError('rendered image forbidden')):
            output=self.capture(self.context,self.native_context,'HARUN_TEST','a'*64,archive_root=self.root)
        self.assertIn('goto',self.calls);self.assertNotIn('set_content',self.calls)
        self.assertEqual(self.calls.count('configure_volume_only'),2)
        self.assertFalse(self.context.pages)
        manifest=json.loads((Path(output['paths'][0]).parent/WEBSITE_SIDECAR).read_text())
        self.assertEqual(manifest['source'],SOURCE);self.assertTrue(manifest['network_navigation_performed'])
        self.assertTrue(all(r['exchange_website_screenshot'] for r in manifest['charts'].values()))
        self.assertTrue(all(not r['browser_screenshot_of_data_render'] for r in manifest['charts'].values()))
        self.assertTrue(all(r['indicator_policy']['policy']=='CANDLES_AND_VOLUME_ONLY'
                            and r['visible_range']['observed_candle_spacing_css_px']>=5
                            for r in manifest['charts'].values()))
        verified=verify_website_capture(SimpleNamespace(**self.namespace),output,self.native_context,
            {'marker':'HARUN_TEST','request_sha256':'a'*64},archive_root=self.root,now=NOW+2,gate=lambda:True)
        self.assertEqual(verified,output)
        manifest['charts']['15m']['exchange_website_screenshot']=False
        (Path(output['paths'][0]).parent/WEBSITE_SIDECAR).write_text(json.dumps(manifest))
        with self.assertRaises(FollowupUnavailable):
            verify_website_capture(SimpleNamespace(**self.namespace),output,self.native_context,
                {'marker':'HARUN_TEST','request_sha256':'a'*64},archive_root=self.root,now=NOW+2,gate=lambda:True)

    def test_submicrosecond_clock_uses_one_canonical_receipt_instant(self):
        self.capture_now = NOW+1.1234567
        output=self.capture(self.context,self.native_context,'HARUN_TEST','a'*64,archive_root=self.root)
        manifest=json.loads((Path(output['paths'][0]).parent/WEBSITE_SIDECAR).read_text())
        from datetime import datetime
        for receipt in output['evidence']:
            self.assertEqual(manifest['charts'][receipt['timeframe']]['capture_observed_at'],
                             datetime.fromisoformat(receipt['captured_at']).timestamp())
        self.assertEqual(verify_website_capture(SimpleNamespace(**self.namespace),output,self.native_context,
            {'marker':'HARUN_TEST','request_sha256':'a'*64},archive_root=self.root,now=NOW+2,gate=lambda:True),output)

    def test_existing_context_page_is_never_closed_or_reused(self):
        owner=SimpleNamespace();self.context.pages.append(owner)
        with self.assertRaises(ValueError):
            self.capture(self.context,self.native_context,'HARUN_TEST','a'*64,archive_root=self.root)
        self.assertEqual(self.context.pages,[owner]);self.assertNotIn('new_page',self.calls)

    def test_chart_hydration_waits_for_volume_before_configuration(self):
        self.empty_indicator_reads=2
        result=self.capture(self.context,self.native_context,'HYDRATION_TEST','a'*64,archive_root=self.root)
        self.assertEqual(len(result['paths']),2)
        self.assertEqual(self.calls.count('new_page'),1)
        self.assertEqual(self.calls.count('configure_volume_only'),2)
        self.assertIn('dismiss_tour',self.calls)

    def test_slow_document_uses_navigation_budget_without_extending_capture_deadline(self):
        self.document_delay = 12
        with self.assertRaises(self.namespace['ChartUnavailable']):
            self.capture(self.context, self.native_context, 'SHORT_DEADLINE', 'a' * 64,
                         archive_root=self.root, deadline=26)
        self.assertNotIn('screenshot', self.calls)
        self.assertEqual(self.context.pages, [])
        result = self.capture(self.context, self.native_context, 'SLOW_DOCUMENT', 'b' * 64,
                              archive_root=self.root, deadline=80)
        self.assertEqual([row['timeframe'] for row in result['evidence']], ['15m', '1h'])
        self.assertEqual(self.capture_clock, 22)
        self.assertEqual(self.context.pages, [])

    def test_failed_official_indicator_configuration_never_archives_a_chart(self):
        self.configure_ok=False
        with self.assertRaises(ValueError):
            self.capture(self.context,self.native_context,'CONFIG_FAIL','a'*64,archive_root=self.root)
        self.assertNotIn('screenshot',self.calls)
        self.assertFalse(self.context.pages)

    def test_volume_configuration_budget_respects_capture_cleanup_and_per_action_cap(self):
        for delay, deadline, budget in ((12, 26, 11), (20, 80, 20)):
            with self.subTest(delay=delay, deadline=deadline):
                self.configuration_delay = delay
                with self.assertRaises(self.namespace['ChartUnavailable']):
                    self.capture(self.context, self.native_context, 'SHORT_VOLUME', 'a' * 64,
                                 archive_root=self.root, deadline=deadline)
                self.assertEqual(self.configuration_budgets[-1], budget)
                self.assertNotIn('screenshot', self.calls)
                self.assertEqual(self.context.pages, [])
        self.configuration_delay = 12
        result = self.capture(self.context, self.native_context, 'SLOW_VOLUME', 'b' * 64,
                              archive_root=self.root, deadline=80)
        self.assertEqual(self.configuration_budgets[-2:], [20, 20])
        self.assertEqual([row['timeframe'] for row in result['evidence']], ['15m', '1h'])
        self.assertEqual(self.capture_clock, 34)
        self.assertEqual(self.context.pages, [])


if __name__=='__main__':unittest.main()
